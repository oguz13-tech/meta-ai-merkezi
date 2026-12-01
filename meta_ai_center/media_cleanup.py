"""Durable media cleanup for individually verified results."""
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image

from .archive import file_hash, inspect
from .store import encode

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_cleanup_jobs(
    account_id TEXT NOT NULL REFERENCES accounts(id),
    run_id TEXT NOT NULL REFERENCES runs(id),
    source_key TEXT NOT NULL, archive_key TEXT NOT NULL, sha256 TEXT NOT NULL DEFAULT '',
    batch_id TEXT NOT NULL DEFAULT '', item_id TEXT NOT NULL DEFAULT '',
    protected INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '', created REAL NOT NULL, deleted_at REAL,
    PRIMARY KEY(run_id,source_key)
);
CREATE INDEX IF NOT EXISTS media_cleanup_account_due
    ON media_cleanup_jobs(account_id,paused,next_try) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS media_cleanup_batch ON media_cleanup_jobs(batch_id,item_id);
CREATE INDEX IF NOT EXISTS media_cleanup_identity ON media_cleanup_jobs(account_id,source_key);
CREATE TABLE IF NOT EXISTS media_cleanup_authorizations(
    command_id TEXT NOT NULL REFERENCES commands(id),
    run_id TEXT NOT NULL,source_key TEXT NOT NULL,created REAL NOT NULL,
    PRIMARY KEY(command_id,source_key),
    FOREIGN KEY(run_id,source_key) REFERENCES media_cleanup_jobs(run_id,source_key)
);
"""
COUNTS = """COUNT(NULLIF(sha256,'')) AS media_downloaded,
            COUNT(deleted_at) AS media_deleted,
            COALESCE(SUM(deleted_at IS NULL),0) AS media_pending"""


def gallery_identity(key):
    if not isinstance(key,str) or not 0 < len(key) <= 6000 or re.search(r'[\s\\#]',key):
        return False
    try:
        url = urlsplit('https://' + key)
        host = url.hostname or ''
        if url.netloc != host or not url.path.startswith('/') or url.path == '/':
            return False
        if host == 'cdn.fbsbx.com':
            return url.path.startswith('/v/')
        if not any(host == p or host.endswith('.'+p) for p in ('meta.ai','fbcdn.net','cdninstagram.com')):
            return False
        return not (host.endswith('meta.ai') and re.match(r'/images/(?:cot_logo(?:_static)?|avatars?|spinners?|loading_indicators?)/',url.path,re.I))
    except ValueError:
        return False


class MediaCleanup:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        with self.store.lock:
            existing = self.store.one("SELECT count(*) AS n FROM sqlite_schema WHERE type='table' "
                                      "AND name IN ('media_cleanup_jobs','media_cleanup_authorizations')")
            if existing['n'] != 2:
                self.store.backup_before_schema()
                self.store.db.executescript(SCHEMA)

    @staticmethod
    def pending(db, account):
        return bool(db.execute("SELECT 1 FROM media_cleanup_jobs WHERE account_id=? AND deleted_at IS NULL LIMIT 1",
                               (account,)).fetchone())

    def register(self, db, run, recipe, source_key, archive_key, sha):
        account, run_id = run['account_id'], run['id']
        if sha and not db.execute("""SELECT 1 FROM media WHERE account_id=? AND run_id=?
                                    AND source_key=? AND sha256=?""", (account,run_id,archive_key,sha)).fetchone():
            sha = ''
        previous = db.execute("""SELECT 1 FROM media_cleanup_jobs WHERE account_id=? AND source_key=? AND run_id!=?
            UNION ALL SELECT 1 FROM media WHERE account_id=? AND source_key=? AND run_id IS NOT ? LIMIT 1""",
            (account,source_key,run_id,account,source_key,run_id)).fetchone()
        protected = True
        if source_key in recipe.get('protected_media_keys',()) or sha and sha == recipe['reference_id']:
            detail = 'Bu kaynak, yüklenen referansla eşleşiyor. Medya silme güvenle doğrulanamadı.'
        elif previous:
            detail = 'Medya kimliği başka bir arşiv kaydına da ait. Bu işe özel silme doğrulanamadı.'
        elif not gallery_identity(source_key):
            detail = 'Sohbet sonucunun Medya kimliği doğrulanamadı.'
        else:
            protected = False
            detail = 'Yerel arşiv kopyası doğrulanmayı bekliyor.' if not sha else 'Temizlik bekliyor.'
        db.execute("""INSERT INTO media_cleanup_jobs(account_id,run_id,source_key,archive_key,sha256,batch_id,item_id,
                protected,paused,detail,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id,source_key) DO UPDATE SET sha256=excluded.sha256,protected=excluded.protected,
                detail=excluded.detail,next_try=0
            WHERE media_cleanup_jobs.deleted_at IS NULL AND media_cleanup_jobs.sha256='' AND excluded.sha256!=''""",
            (account,run_id,source_key,archive_key,sha,recipe.get('batch_id',''),recipe.get('item_id',''),
             int(protected),int(run['state']=='paused' and not self.engine.stopping),detail,time.time()))

    def register_series(self, db, run, recipe, keys, verified):
        for key in keys:
            row = db.execute("SELECT sha256 FROM media WHERE account_id=? AND run_id=? AND source_key=?",
                             (run['account_id'],run['id'],key)).fetchone() if key in verified else None
            self.register(db,run,recipe,key,key,row['sha256'] if row else '')

    @staticmethod
    def wake_accounts(db, now):
        return [r[0] for r in db.execute("""SELECT j.account_id FROM media_cleanup_jobs j
            JOIN accounts a ON a.id=j.account_id WHERE j.deleted_at IS NULL AND j.paused=0 AND j.protected=0
            AND j.sha256!='' AND a.state IN ('ready','quota') AND j.next_try<=?
            GROUP BY j.account_id ORDER BY MIN(j.created),j.account_id""",(now,))]

    def dispatch(self, db, account, now):
        owner = db.execute("""SELECT j.run_id FROM media_cleanup_jobs j JOIN accounts a ON a.id=j.account_id
            WHERE j.account_id=? AND j.deleted_at IS NULL AND j.protected=0 AND j.paused=0
            AND j.sha256!='' AND j.next_try<=? AND a.state IN ('ready','quota') ORDER BY j.created LIMIT 1""",
            (account,now)).fetchone()
        if not owner:
            return None
        run_id=owner['run_id']
        keys = [row[0] for row in db.execute("""SELECT source_key FROM media_cleanup_jobs
            WHERE account_id=? AND run_id=? AND deleted_at IS NULL AND protected=0 AND paused=0
            AND sha256!='' AND next_try<=? ORDER BY created LIMIT 24""",(account,run_id,now))]
        return self.engine._command(db,account,run_id,'cleanup_media',
                                    {'run_id':run_id,'scoped_cleanup':True,'source_keys':keys})

    def command_job(self, db, account, command_id, key, active=False):
        if not isinstance(command_id,str) or not isinstance(key,str):
            raise ValueError('Medya temizlik kimliği geçersiz.')
        cmd = db.execute("SELECT * FROM commands WHERE id=? AND account_id=? AND kind='cleanup_media'",
                         (command_id,account)).fetchone()
        if not cmd or (active and cmd['state']!='dispatched'):
            raise ValueError('Medya temizlik komutu bu hesaba ait değil.')
        payload=json.loads(cmd['payload'])
        if payload.get('scoped_cleanup') is not True or key not in payload.get('source_keys',()):
            raise ValueError('Bu görsel etkin temizlik listesine ait değil.')
        job=db.execute("SELECT * FROM media_cleanup_jobs WHERE run_id=? AND account_id=? AND source_key=?",
                       (cmd['run_id'],account,key)).fetchone()
        if not job:
            raise ValueError('Görselin kalıcı temizlik kaydı bulunamadı.')
        return job

    def authorize(self, account, command_id, key):
        with self.store.transaction() as db:
            job=self.command_job(db,account,command_id,key,active=True)
            if job['deleted_at'] is not None:
                return {'authorized':False,'deleted':True}
            if self.engine.stopping or self.engine.panel_wait or job['paused'] or job['protected'] or not job['sha256']:
                return {'authorized':False}
            sha,run_id=job['sha256'],job['run_id']
            media=db.execute("SELECT sha256 FROM media WHERE account_id=? AND run_id=? AND source_key=?",
                             (account,run_id,job['archive_key'])).fetchone()
            valid=False
            if media and media['sha256']==sha and self.engine.archive:
                try:
                    receipt=self.engine.archive.cleanup_copies(account,run_id,[job['archive_key']]).get(job['archive_key'])
                    if receipt:
                        path=Path(receipt['path'])
                        width,height,_=inspect(path)
                        valid=(width,height)==(receipt['width'],receipt['height']) and file_hash(path)==sha
                except (OSError,ValueError,Image.DecompressionBombError):
                    pass
            if not valid:
                db.execute("""UPDATE media_cleanup_jobs SET detail=? WHERE run_id=? AND source_key=?""",
                           ('Yerel arşiv kopyası eksik, bozuk veya yanlış. Medya silme bekliyor.',run_id,key))
                return {'authorized':False}
            db.execute("INSERT OR IGNORE INTO media_cleanup_authorizations VALUES(?,?,?,?)",
                       (command_id,run_id,key,time.time()))
            return {'authorized':True}

    def receipt(self, account, command_id, key):
        with self.store.transaction() as db:
            job=self.command_job(db,account,command_id,key)
            if not db.execute("SELECT 1 FROM media_cleanup_authorizations WHERE command_id=? AND run_id=? AND source_key=?",
                              (command_id,job['run_id'],key)).fetchone():
                raise ValueError('Bu kaynak için doğrulanmış silme izni bulunamadı.')
            db.execute("""UPDATE media_cleanup_jobs SET deleted_at=?,detail=''
                          WHERE run_id=? AND source_key=? AND deleted_at IS NULL""",
                       (time.time(),job['run_id'],key))
            return {'accepted':True}

    @staticmethod
    def finish(db, cmd, result, now):
        keys=json.loads(cmd['payload'])['source_keys']
        detail=str(result.get('detail') or 'Medya’dan silme henüz doğrulanmadı.')[:500]
        rows=db.execute("""SELECT source_key FROM media_cleanup_jobs WHERE run_id=? AND deleted_at IS NULL
                           AND source_key IN (SELECT value FROM json_each(?))""",
                        (cmd['run_id'],encode(keys))).fetchall()
        for row in rows:
            db.execute("""UPDATE media_cleanup_jobs SET
                next_try=?+MIN(300,5*(1<<MIN(attempts,6))),attempts=attempts+1,
                detail=CASE WHEN detail LIKE 'Yerel arşiv kopyası eksik,%' THEN detail ELSE ? END
                WHERE run_id=? AND source_key=?""", (now,detail,cmd['run_id'],row[0]))
        outcome='error' if rows else 'ok'
        db.execute("UPDATE commands SET state='finished',result=?,updated=? WHERE id=?",
                   (encode({**result,'outcome':outcome}),now,cmd['id']))
        return {'accepted':True}

    def recover(self, db, now, timeout):
        for cmd in db.execute("""SELECT * FROM commands WHERE kind='cleanup_media' AND state='dispatched'
                AND updated<? AND json_extract(payload,'$.scoped_cleanup')=1""",(now-timeout,)).fetchall():
            self.finish(db,cmd,{'detail':'Temizlik bağlantısı kesildi, kayıtlı kaynak yeniden denenecek.'},now)

    def retry(self, run_id=None, batch_id=None):
        if not run_id and not batch_id:
            raise ValueError('Temizlik kaydı için üretim işi veya Excel listesi seçin.')
        column,value=('run_id',run_id) if run_id else ('batch_id',batch_id)
        with self.store.transaction() as db:
            updated=db.execute(f"""UPDATE media_cleanup_jobs SET paused=0,next_try=0
                    WHERE {column}=? AND deleted_at IS NULL AND protected=0 AND sha256!=''""",(value,)).rowcount
        return {'queued':updated}
