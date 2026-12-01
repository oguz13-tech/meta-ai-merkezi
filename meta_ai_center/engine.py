from __future__ import annotations

import json
import math
import re
import time
import unicodedata

from .store import Store, encode, uid
from . import pilot_quota_resume, series
from .archive import verify_product_result
from .storage_space import StorageSpaceUnavailable
from .product_pipeline import AdaptiveLimit

MAX_PRODUCT_ATTEMPTS = 3
READ_ONLY_PHASES = ('edit_observe','edit_save','series_archive','cleanup_media','single_observe','single_save','final_archive')


EDIT_CHAT = re.compile(r'https://(?:www\.)?meta\.ai/(?:prompt|chat)/[A-Za-z0-9_-]+/?')


def check_files(*args, **kwargs):
    # Mode 1 does not need OpenCV, NumPy or the product mask model.
    try:
        from .product_quality import check_files as check_product_files
    except (ImportError, OSError) as exc:
        raise ValueError('Mod 2 kalite bileşeni yüklenemedi. Python bağımlılıklarını yeniden kurun.') from exc
    return check_product_files(*args, **kwargs)


def confirmed_quota_reply(result):
    """Recognize a confirmed, image-free assistant reply from an older extension."""
    if (result.get('outcome') not in ('uncertain', 'error', 'quota')
            or result.get('message_confirmed') is not True or result.get('before_send')
            or not result.get('target_message_id') or result.get('output_key')
            or not EDIT_CHAT.fullmatch(str(result.get('chat_url', '')))):
        return False
    if result.get('observed_text_only') is True or result.get('outcome') == 'quota':
        message = result.get('reply_text') or (result.get('detail') if result.get('provider_refusal') is True else None)
    elif result.get('provider_refusal') is True and result.get('response_complete') is True:
        message = result.get('detail')
    else:
        return False
    if not isinstance(message, str) or not message.strip():
        return False
    norm = unicodedata.normalize('NFKD', message[:800].lower()).replace('ı', 'i')
    norm = ''.join(ch for ch in norm if not unicodedata.combining(ch))
    return bool(re.search(
        r'(?:gorsel|resim|fotograf|uret(?:im|me))[^.!?\n]{0,60}'
        r'(?:kota(?:m|n|si|miz|niz)?|limit(?:im|in|i)?|sinir(?:im|in|i)?)(?:a|na)?\s+'
        r'(?:(?:su an(?:da)?|simdilik|tamamen|bugun|icin)\s+){0,3}'
        r'(?:dolu\b(?!\s+degil)|dol(?:du|mus)|tuken(?:di|mis)|ulas(?:ti|il)|asildi)'
        r'|(?:reached|exhausted|hit|used up)[^.!?\n]{0,65}(?:image|generation)[^.!?\n]{0,35}(?:limit|quota)'
        r'|(?:image|generation)[^.!?\n]{0,50}(?:quota|limit)\s+(?:(?:is|has been|was|currently)\s+)*(?:exhausted|reached|full)',
        norm))


class Engine:
    """Kalıcı komut günlüğü. Aynı mesajı zaman aşımı nedeniyle tekrar göndermez."""

    def __init__(self, store: Store):
        self.store = store
        self.archive = None
        self.stopping = False
        self.panel_wait = False
        self.draining = True
        self.product_edits_available = True
        self.profile_limit = AdaptiveLimit(8, 45)
        self.media_cleanup = None

    @staticmethod
    def same_flow(left, right):
        # Limits may change without changing the conversation's reference or instructions.
        return left.get('flow_id') == right.get('flow_id') and all(
            left.get(key) == right.get(key) for key in ('reference_id', 'prompts'))

    @staticmethod
    def ensure_pilot_account_available(db, account_id, batch_id=None):
        # A pilot claims an account while preparing references, before it has any runs.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_batches' AND type='table'").fetchone():
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_batch_accounts' AND type='table'").fetchone():
                preparing = db.execute("""SELECT 1 FROM pilot_batch_accounts a JOIN pilot_batches b ON b.id=a.batch_id
                    WHERE a.account_id=? AND b.status='preparing' AND b.id IS NOT ? LIMIT 1""",
                    (account_id,batch_id)).fetchone()
            else:
                preparing = db.execute("""SELECT 1 FROM pilot_batches WHERE account_id=? AND status='preparing'
                                          AND id IS NOT ? LIMIT 1""", (account_id,batch_id)).fetchone()
            if preparing:
                raise ValueError('Hesap başka bir ürün denemesi için fotoğraf hazırlıyor.')
        # For classic callers, only a pilot can conflict here. Classic flow sharing retains its own rules.
        owner = "(CASE WHEN json_extract(recipe,'$.mode')='background_edit' THEN json_extract(recipe,'$.batch_id') END)"
        if batch_id is None:
            conflict = db.execute(f"SELECT 1 FROM runs WHERE account_id=? AND state IN ('running','queued') AND {owner} IS NOT NULL LIMIT 1",(account_id,)).fetchone()
        else:
            # Index range lookups keep one batch from scanning its own growing queue for every insert.
            conflict = any(db.execute(f"SELECT 1 FROM runs WHERE account_id=? AND state IN ('running','queued') AND {owner} {operator} LIMIT 1",
                                      (account_id,) + parameters).fetchone() for operator,parameters in
                           (("IS NULL",()),("< ?",(batch_id,)),("> ?",(batch_id,))))
            if not conflict:
                conflict = any(db.execute(f"SELECT 1 FROM runs WHERE account_id=? AND state='paused' AND {owner} {operator} ? LIMIT 1",
                                          (account_id,batch_id)).fetchone() for operator in ("<",">"))
        if conflict:
            raise ValueError('Bu hesapta başka bir iş açık. Pilot için boş bir hesap seçin.')
        # A paused run still owns any command it has submitted or is about to submit.
        for row in db.execute("""SELECT r.recipe FROM commands c LEFT JOIN runs r ON r.id=c.run_id
                                 WHERE c.account_id=? AND c.state IN ('pending','dispatched')""", (account_id,)):
            recipe = json.loads(row['recipe']) if row['recipe'] else {}
            owner = recipe.get('batch_id') if recipe.get('mode') == 'background_edit' else None
            if owner != batch_id:
                raise ValueError('Bu hesapta başka bir çalışmaya ait tamamlanmamış komut var.')

    def enqueue_background(self, db, account_id, reference_id, prompt, item_id, batch_id):
        """Register one product inside the catalog transaction, without touching the legacy draft."""
        if self.stopping or not prompt.strip() or not item_id or not batch_id:
            raise ValueError('Pilot ürün, talimat veya çalışma bilgisi geçersiz.')
        if not self.store.setting('reference_' + reference_id):
            raise ValueError('Ürün fotoğrafı kaydedilmedi.')
        account = db.execute('SELECT state,token_hash FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account or account['state'] != 'ready' or not account['token_hash']:
            raise ValueError('Pilot için oturumu doğrulanmış bir hesap seçin.')
        existing = db.execute("""SELECT id FROM runs WHERE account_id=? AND
            json_extract(recipe,'$.mode')='background_edit' AND json_extract(recipe,'$.item_id')=?
            AND json_extract(recipe,'$.batch_id')=? ORDER BY created DESC,rowid DESC LIMIT 1""", (account_id, item_id, batch_id)).fetchone()
        if existing:
            return existing['id']
        self.ensure_pilot_account_available(db, account_id, batch_id)
        run_id, now = uid(), time.time()
        recipe = {'mode': 'background_edit', 'item_id': item_id, 'batch_id': batch_id,
                  'reference_id': reference_id, 'prompt': prompt, 'flow_name': 'Ürün Arka Planı_' + batch_id}
        db.execute('INSERT INTO runs(id,account_id,recipe,phase,created,updated) VALUES(?,?,?,?,?,?)',
                   (run_id, account_id, encode(recipe), 'open', now, now))
        return run_id

    @staticmethod
    def single_prompt(recipe, sequence, cycle):
        instructions = list(recipe['prompts'][:3])
        if cycle:
            instructions.append(recipe['prompts'][3])
        return ('Bu sohbet yalnızca bir görsel içindir. Yüklenen referansı ve aşağıdaki görsel tarifini kullan.\n\n'
                + '\n\n'.join(instructions)
                + f'\n\nSerideki {sequence}. bağımsız görseli üret. Eski seri veya tekrar talimatındaki adet '
                  'toplam iş hedefidir. Bu yanıt için tek bitmiş görsel üret; kolaj veya seçenek listesi hazırlama.')

    @staticmethod
    def claim_chat(db, run, url, sequence, *, any_account=False):
        if not EDIT_CHAT.fullmatch(url):
            raise ValueError('Görselin özel sohbet adresi doğrulanamadı.')
        chat_id = url.rstrip('/').rsplit('/', 1)[-1]
        if any_account and db.execute('SELECT 1 FROM image_chats WHERE chat_id=? AND run_id!=? LIMIT 1',
                                      (chat_id,run['id'])).fetchone():
            raise ValueError('Bu sohbet daha önce başka bir görsel için kullanıldı.')
        old = db.execute('SELECT run_id,image_sequence FROM image_chats WHERE account_id=? AND chat_id=?',
                         (run['account_id'], chat_id)).fetchone()
        if old:
            if old['run_id'] == run['id'] and old['image_sequence'] == sequence:
                return
            raise ValueError('Bu sohbet daha önce başka bir görsel için kullanıldı.')
        # Old databases record the last conversation in runs. Cover route/host aliases.
        variants = [f'https://{host}meta.ai/{route}/{chat_id}{tail}' for host in ('', 'www.')
                    for route in ('prompt', 'chat') for tail in ('', '/')]
        if db.execute('SELECT 1 FROM runs WHERE (account_id=? OR ?) AND id!=? AND chat_url IN (?,?,?,?,?,?,?,?) LIMIT 1',
                      (run['account_id'], any_account, run['id'], *variants)).fetchone():
            raise ValueError('Sohbet başka bir üretim kaydına ait.')
        db.execute('INSERT INTO image_chats VALUES(?,?,?,?)', (run['account_id'], chat_id, run['id'], sequence))

    @staticmethod
    def compact_history(db, run_id, recipe, field):
        keys = recipe.get(field, [])
        if len(keys) <= 128:
            return
        db.executemany('INSERT OR IGNORE INTO run_history_keys VALUES(?,?,?)', ((run_id,field,key) for key in keys))
        recipe[field] = []
        recipe[field+'_indexed'] = True

    def history_keys(self, run_id, recipe, field='baseline_keys', subset=None):
        if not recipe.get(field+'_indexed'):
            saved = recipe.get(field, [])
            return set(saved) if subset is None else set(saved).intersection(subset)
        query = 'SELECT source_key FROM run_history_keys WHERE run_id=? AND kind=?'
        if subset is None:
            return {row['source_key'] for row in self.store.all(query,(run_id,field))}
        matches = set()
        for offset in range(0,len(subset),180):
            batch = subset[offset:offset+180]
            placeholders = ','.join('?' for _ in batch)
            rows = self.store.all(query+' AND source_key IN (' + placeholders + ')',(run_id,field,*batch))
            matches.update(row['source_key'] for row in rows)
        return matches

    def verify_single_batch(self, db, run, expected, *, all_cycles=False):
        """Normal batches touch their own keys; final completion also checks prior files once."""
        query = """SELECT o.sequence,o.sha256 AS saved,m.sha256 AS disk FROM single_outputs o LEFT JOIN media m
                   ON m.account_id=o.account_id AND m.run_id=o.run_id AND m.source_key=o.output_key WHERE o.run_id=?"""
        args = (run['id'],)
        if not all_cycles:
            query += ' AND o.cycle=?'
            args += (run['cycle'],)
        outputs = db.execute(query, args).fetchall()
        if not outputs or len(outputs) != expected:
            return False
        if any(not item['disk'] or (item['saved'] and item['saved'] != item['disk']) for item in outputs):
            return False
        if not self.archive or not self.archive.verify_run_files(run['account_id'], run['id'], (item['disk'] for item in outputs)):
            return False
        for item in outputs:
            if not item['saved']:
                db.execute('UPDATE single_outputs SET sha256=? WHERE run_id=? AND sequence=?',
                           (item['disk'], run['id'], item['sequence']))
        return True

    def after_single_download(self, db, run, recipe):
        if recipe['single_in_batch'] < recipe['batch_size']:
            return 'single_open', run['state'], ''
        limit = recipe.get('cycle_limit',recipe['max_cycles'])
        final = bool(limit and run['cycle'] + 1 >= limit)
        expected = recipe['single_sequence'] if final else recipe['single_in_batch']
        if not self.verify_single_batch(db, run, expected, all_cycles=final):
            recipe['single_archive_recovery'] = True
            recipe['single_verify_all'] = final
            return 'archive', run['state'], 'Eksik dosyalar için kütüphane arşivi kontrol ediliyor.'
        return self._finish_batch(db, run, recipe)

    def start(self, recipe, account_ids, continue_chat=False):
        if recipe.get('mode') == 'background_edit':
            raise ValueError('Ürün fotoğrafı işlerini Arka Plan modundan başlatın.')
        if len(recipe.get('prompts', [])) != 4 or not all(str(x).strip() for x in recipe['prompts']):
            raise ValueError('Üç başlangıç promptunu ve tekrar promptunu doldurun.')
        if not recipe.get('reference_id'):
            raise ValueError('Referans görsel seçin.')
        if not account_ids:
            raise ValueError('En az bir hazır hesap seçin.')
        max_cycles = int(recipe.get('max_cycles', 0))
        expected = int(recipe.get('batch_size', 20))
        if not 0 <= max_cycles <= 10000 or not 1 <= expected <= 100:
            raise ValueError('Seri/adet sınırı geçersiz.')
        recipe = {**recipe, 'max_cycles': max_cycles, 'batch_size': expected}
        same_chat = series.enabled(recipe)
        if same_chat and 'account_order' not in recipe:
            recipe['account_order'] = list(dict.fromkeys(account_ids))
        bound_url = recipe.pop('series_chat_url', '')
        bound_step = recipe.pop('series_existing_step', '')
        if bound_url and (not same_chat or not series.chat_id(bound_url) or len(set(account_ids)) != 1):
            raise ValueError('Bir hesap için geçerli Meta AI sohbet adresi girin.')
        created = []
        with self.store.transaction() as db:
            if self.stopping:
                raise ValueError('Uygulama güvenle kapanıyor.')
            for account_id in dict.fromkeys(account_ids):
                account = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
                if not account or account['state'] != 'ready' or not account['token_hash']:
                    raise ValueError('Seçilen hesapların oturumu önce eklentiyle doğrulanmalı.')
                self.ensure_pilot_account_available(db, account_id)
                unresolved = db.execute("""SELECT recipe FROM runs WHERE account_id=? AND state='review'
                                            AND phase IN ('single_send','single_observe')""", (account_id,))
                if any(self.same_flow(json.loads(row['recipe']), recipe) for row in unresolved):
                    raise ValueError('Önce mevcut yanıtı kontrol edin. Aynı görsel için tekrar üretim başlatılmadı.')
                previous = None
                if continue_chat or bound_url:
                    candidates = db.execute(
                        "SELECT * FROM runs WHERE account_id=? AND state!='cancelled' "
                        "ORDER BY CASE WHEN ? AND chat_url!='' THEN 0 ELSE 1 END,created DESC,rowid DESC",
                        (account_id, same_chat))
                    for row in candidates:
                        old = json.loads(row['recipe'])
                        if not self.same_flow(old, recipe):
                            continue
                        if bound_url and series.chat_id(row['chat_url']) != series.chat_id(bound_url):
                            continue
                        if same_chat and (not series.compatible(row, old)
                                          or not (series.enabled(old) or series.chat_id(row['chat_url']))):
                            continue
                        if not same_chat and old.get('mode') in ('background_edit', series.MODE):
                            continue
                        previous = row
                        break
                if same_chat and continue_chat and not previous and not bound_url:
                    raise ValueError('Bu hesabın kayıtlı seri sohbeti bulunamadı. Mevcut sohbeti bağlayın veya yeni seri sohbeti açın.')
                if previous and previous['state'] in ('queued', 'running'):
                    if same_chat and not series.enabled(json.loads(previous['recipe'])):
                        raise ValueError('Eski üretim kaydının etkin adımı bitince kayıtlı işten devam edin.')
                    created.append(previous['id'])
                    continue
                if db.execute("SELECT id FROM runs WHERE account_id=? AND state IN ('running','queued')", (account_id,)).fetchone():
                    raise ValueError('Bu hesapta başka bir akış çalışıyor. Önce o işi duraklatın.')
                if db.execute("SELECT id FROM commands WHERE account_id=? AND state='dispatched'", (account_id,)).fetchone():
                    raise ValueError('Hesabın devam eden komutu bitmeden yeni iş başlatılamaz.')
                # An uncertain send must be resolved in its original job, never replayed.
                if previous and previous['state'] == 'review':
                    raise ValueError('Önce bu akışın kontrol bekleyen işini üretim oturumlarından çözün.')
                if not recipe.get('flow_id') and db.execute("""SELECT id FROM runs WHERE account_id=? AND state NOT IN
                        ('completed','quota','cancelled') AND COALESCE(json_extract(recipe,'$.mode'),'')!='background_edit'""", (account_id,)).fetchone():
                    raise ValueError('Bu hesapta bitmemiş iş var. Kaldığı yerden devam edin.')
                db.execute("UPDATE commands SET state='cancelled' WHERE account_id=? AND state='pending' AND run_id IS NOT NULL AND run_id!=?",
                           (account_id, previous['id'] if previous else ''))
                if previous:
                    old = json.loads(previous['recipe'])
                    old.update({k: recipe[k] for k in ('batch_size', 'max_cycles')})
                    old.update({k: recipe[k] for k in ('flow_id', 'flow_name', 'account_order') if k in recipe})
                    if same_chat:
                        old['mode'] = series.MODE
                        if previous['phase'] == 'archive':
                            db.execute("UPDATE commands SET state='cancelled' WHERE run_id=? AND kind='archive' AND state='pending'", (previous['id'],))
                    phase = previous['phase']
                    if previous['state'] == 'completed':
                        phase = 'repeat' if previous['chat_url'] else 'baseline'
                    elif previous['state'] == 'quota':
                        phase = old.pop('quota_phase', 'repeat' if previous['chat_url'] else 'baseline')
                    old['cycle_limit'] = previous['cycle'] + max_cycles if max_cycles else 0
                    detail = ('Kayıtlı adımdan aynı sohbetle devam edilecek.' if same_chat else
                              'Akış kaldığı sıradan devam edecek. Her yeni görsele ayrı sohbet açılır.')
                    db.execute("UPDATE runs SET recipe=?,phase=?,state='queued',quota=0,detail=?,updated=? WHERE id=?",
                               (encode(old), phase, detail, time.time(), previous['id']))
                    created.append(previous['id'])
                    continue
                run_id, now = uid(), time.time()
                if bound_url and bound_step not in series.BIND_STEPS:
                    raise ValueError('Bu sohbetin kayıtlı üretim adımı bulunamadı. Sıradaki adımı seçin.')
                if bound_url:
                    for other in db.execute("SELECT chat_url,recipe FROM runs WHERE chat_url!='' AND account_id=?",
                                            (account_id,)):
                        if (series.chat_id(other['chat_url']) == series.chat_id(bound_url)
                                and json.loads(other['recipe']).get('mode') == 'background_edit'):
                            raise ValueError('Bu sohbet ürün fotoğrafı işine ait.')
                phase = bound_step if bound_url else 'open' if same_chat else 'baseline'
                db.execute('INSERT INTO runs(id,account_id,recipe,phase,chat_url,created,updated) VALUES(?,?,?,?,?,?,?)',
                           (run_id, account_id, encode(recipe), phase, bound_url, now, now))
                created.append(run_id)
        return created

    def queue_check(self, account_id):
        with self.store.transaction() as db:
            command = pilot_quota_resume.queue_check(self, db, account_id, time.time(), manual=True)
            if not command:
                raise ValueError('Hesap eşleşmemiş veya bu hesapta etkin komut var.')
            return command

    @staticmethod
    def _finish_batch(db, run, recipe, warning=''):
        cycle = run['cycle'] + 1
        db.execute('UPDATE runs SET cycle=? WHERE id=?', (cycle, run['id']))
        for key in ('await_archive_target', 'batch_archive_started', 'batch_archive_checks',
                    'pending_setup_images', 'batch_review', 'single_in_batch', 'single_archived_in_batch', 'single_archive_recovery', 'single_verify_all'):
            recipe.pop(key, None)
        if warning:
            recipe['last_incomplete_batch'] = {'cycle': cycle, 'detail': warning}
        limit = recipe.get('cycle_limit', recipe['max_cycles'])
        completed = bool(limit and cycle >= limit)
        detail = warning + (' Seri sınırına ulaşıldı.' if completed else ' Sonraki seriyle devam ediliyor.') if warning else (
            'Belirlenen seri sayısı arşivlenerek tamamlandı.' if completed else '')
        return 'repeat', 'completed' if completed else 'running', detail

    @staticmethod
    def _command(db, account_id, run_id, kind, payload):
        command_id, now = uid(), time.time()
        db.execute('INSERT INTO commands(id,account_id,run_id,kind,payload,created,updated) VALUES(?,?,?,?,?,?,?)',
                   (command_id, account_id, run_id, kind, encode(payload), now, now))
        return command_id

    def production_filter(self):
        if self.product_edits_available:
            return ''
        return " AND COALESCE(json_extract(r.recipe,'$.mode'),'')!='background_edit'"

    def production_accounts(self, db):
        limit = self.profile_limit.limit(self.store.setting('production_profiles', 1))
        eligible = self.production_filter()
        cleanup_gate = ""
        occupied_states = "('running','quality')"
        if self.media_cleanup:
            # The scoped cleanup record is written during the download acknowledgement.
            # After its receipt, a local quality check no longer owns the browser profile.
            occupied_states = "('running')"
            cleanup_gate = """AND (NOT EXISTS(SELECT 1 FROM media_cleanup_jobs j
                WHERE j.account_id=a.id AND j.deleted_at IS NULL)
                OR (r.phase='series_archive' AND json_extract(r.recipe,'$.series_retry_only') IS NOT NULL))"""
        running = [row[0] for row in db.execute(f"""SELECT r.account_id FROM runs r JOIN accounts a ON a.id=r.account_id
            WHERE r.state='running'{eligible} {cleanup_gate} GROUP BY r.account_id ORDER BY MIN(r.created),r.account_id""")]
        if len(running) >= limit:
            return running
        # A delayed cleanup holds its own account without occupying a profile slot.
        extra = db.execute(f"""SELECT a.id FROM accounts a JOIN runs next ON next.rowid=(
                SELECT r.rowid FROM runs r WHERE r.account_id=a.id AND
                    ((r.state='queued' AND (a.state='ready' OR r.phase IN ('edit_observe','edit_save','series_archive',
                               'single_observe','single_save','final_archive','cleanup_media')))
                     OR (r.phase='cleanup_media' AND r.state IN ('paused','review')))
                {eligible} {cleanup_gate}
                ORDER BY (r.phase='cleanup_media') DESC,r.created,r.rowid LIMIT 1)
            WHERE next.state='queued'
                AND ((next.phase='cleanup_media' AND COALESCE(json_extract(next.recipe,'$.cleanup_retry_at'),0)<=?)
                    OR (next.phase!='cleanup_media' AND (a.state='ready'
                        OR (a.state='quota' AND next.phase IN {READ_ONLY_PHASES}))))
                AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.account_id=a.id AND r.state IN {occupied_states}{eligible})
            ORDER BY (next.phase='cleanup_media') DESC,next.created,next.rowid LIMIT ?""",
            (time.time(),limit-len(running)))
        return running + [row[0] for row in extra]

    @staticmethod
    def is_scoped_cleanup(command):
        return command['kind']=='cleanup_media' and json.loads(command['payload']).get('scoped_cleanup') is True

    def poll(self, account_id, *, recovery_protocol=True, scoped_cleanup=True):
        now = time.time()
        with self.store.transaction() as db:
            db.execute('UPDATE accounts SET seen=? WHERE id=?', (now, account_id))
            if self.stopping:
                # Drain only commands already sent. Closing an app-owned profile
                # is the sole new command permitted during shutdown.
                command = db.execute("""SELECT * FROM commands WHERE account_id=? AND
                    ((state='dispatched' AND ?) OR (state='pending' AND kind='close_profile'))
                    ORDER BY state='dispatched' DESC,created,rowid LIMIT 1""", (account_id,self.draining)).fetchone()
                if not command or (self.is_scoped_cleanup(command) and not scoped_cleanup):
                    return None
                if command['state'] == 'pending':
                    db.execute("UPDATE commands SET state='dispatched',updated=? WHERE id=?", (now, command['id']))
                return {'id': command['id'], 'kind': command['kind'], 'payload': json.loads(command['payload'])}
            # Startup may open a second connection tab if Chrome ignored its
            # initial URL. No registration or generation action may start until
            # that startup phase has finished. Polling still proves liveness.
            if self.store.setting('profile_starting_' + account_id, 0) > now:
                return None
            # A lost acknowledgement returns the SAME command id. The extension journal
            # returns its stored result; it must never repeat an uncertain UI action.
            eligible = self.production_filter()
            cleanup = db.execute("""SELECT id,state FROM runs WHERE account_id=? AND phase='cleanup_media'
                AND state IN ('running','queued','paused','review') ORDER BY created,rowid LIMIT 1""",
                (account_id,)).fetchone()
            cleanup_id = cleanup['id'] if cleanup else None
            account_state = db.execute('SELECT state FROM accounts WHERE id=?', (account_id,)).fetchone()[0]
            allowed = """account_id=? AND (state='dispatched' OR (state='pending' AND
                (? IS NULL OR run_id=? OR kind='check_session') AND
                (?='ready' OR kind NOT IN ('open_chat','upload_reference','send_prompt','send_edit'))))"""
            if eligible:
                allowed += """ AND (state='dispatched' OR NOT EXISTS (
                    SELECT 1 FROM runs r WHERE r.id=commands.run_id AND json_extract(r.recipe,'$.mode')='background_edit'))"""
            parameters = (account_id, cleanup_id, cleanup_id, account_state)
            command = db.execute("SELECT * FROM commands WHERE " + allowed +
                " AND available<=? ORDER BY (state='dispatched') DESC,created LIMIT 1", (*parameters, now)).fetchone()
            # Cleanup is independent of production slots and blocks only its own account.
            barrier = self.media_cleanup and self.media_cleanup.pending(db, account_id)
            if barrier and (not command or command['state'] != 'dispatched'):
                existing_cleanup = command and self.is_scoped_cleanup(command)
                recovery = db.execute("""SELECT id FROM runs WHERE account_id=? AND state IN ('running','queued')
                          AND phase='series_archive' AND json_extract(recipe,'$.series_retry_only') IS NOT NULL
                          ORDER BY created LIMIT 1""",(account_id,)).fetchone()
                continuation = command and (command['kind']=='check_session' or
                    (recovery and command['run_id']==recovery['id'] and command['kind']=='archive'))
                if not existing_cleanup and not continuation:
                    if not scoped_cleanup:
                        return None
                    command_id = self.media_cleanup.dispatch(db,account_id,now)
                    if command_id:
                        command = db.execute("SELECT * FROM commands WHERE id=?",(command_id,)).fetchone()
                    elif not recovery or command:
                        return None
            scoped_command = command and self.is_scoped_cleanup(command)
            if scoped_command and not scoped_cleanup:
                return None
            if not command and not cleanup and db.execute("SELECT id FROM commands WHERE " + allowed, parameters).fetchone():
                return None  # A delayed retry still owns this account's command slot.
            if command and command['run_id']:
                run = db.execute('SELECT * FROM runs WHERE id=?', (command['run_id'],)).fetchone()
                if run['state'] == 'paused' and command['state'] == 'pending' and not scoped_command:
                    return None
                if (command['state'] == 'dispatched' and not recovery_protocol
                        and command['kind'] in ('send_edit','send_prompt','save_edit')):
                    # Older extensions may lose the journal, but can still acknowledge a result.
                    return None
                if command['state'] == 'dispatched' and now - command['updated'] > 1800:
                    if scoped_command:
                        self.media_cleanup.finish(db,command,{'detail':'Temizlik doğrulanmadı, kayıtlı kaynak yeniden denenecek.'},now)
                        return None
                    else:
                        return None
                    return None
            if (command and command['state'] == 'pending' and command['run_id']
                    and command['kind'] in ('open_chat','upload_reference','send_prompt')
                    and json.loads(command['payload']).get('mode') not in ('background_edit', series.MODE)):
                # Replace never-dispatched legacy commands with current scoped payloads.
                db.execute("UPDATE commands SET state='cancelled' WHERE id=?", (command['id'],))
                command = None
            if command and command['state'] == 'pending' and command['kind'] == 'signup':
                owner = db.execute("SELECT e.state FROM enrollment e JOIN settings s ON s.key='enrollment_'||e.id WHERE json_extract(s.value,'$.current.command_id')=?", (command['id'],)).fetchone()
                if owner and owner['state'] != 'running':
                    return None
            if not command:
                # A production account stays selected until its run ends. Archive-only
                # recovery and session checks remain independent from production.
                if account_id not in self.production_accounts(db):
                    return None
                if cleanup:
                    run = db.execute('SELECT * FROM runs WHERE id=?', (cleanup_id,)).fetchone()
                    if run['state'] not in ('running','queued') or json.loads(run['recipe']).get('cleanup_retry_at',0)>now:
                        return None
                elif barrier:
                    run = db.execute("""SELECT * FROM runs WHERE account_id=? AND state IN ('running','queued')
                         AND phase='series_archive' AND json_extract(recipe,'$.series_retry_only') IS NOT NULL
                         ORDER BY created,rowid LIMIT 1""", (account_id,)).fetchone()
                else:
                    run = db.execute(f"SELECT r.* FROM runs r WHERE r.account_id=? AND r.state='running'{eligible} ORDER BY r.created,r.rowid LIMIT 1", (account_id,)).fetchone()
                if not run:
                    run = db.execute(f"""SELECT r.* FROM runs r WHERE r.account_id=? AND r.state='queued'{eligible}
                        AND (?='ready' OR r.phase IN {READ_ONLY_PHASES}) ORDER BY r.created,r.rowid LIMIT 1""",
                        (account_id, account_state)).fetchone()
                if not run:
                    return None
                phase = run['phase']
                if account_state != 'ready' and phase not in READ_ONLY_PHASES:
                    return None
                db.execute("UPDATE runs SET state='running',updated=? WHERE id=?", (now, run['id']))
                recipe = json.loads(run['recipe'])
                base = {'run_id': run['id'], 'chat_url': run['chat_url'], 'cycle': run['cycle']}
                if phase == 'cleanup_media':
                    keys, size = [], 0
                    for key in recipe['cleanup_keys']:
                        size += len(key.encode('utf-8')) + 4
                        if keys and size > 1024 * 1024:
                            break
                        keys.append(key)
                    kind, payload = 'cleanup_media', {**base, 'source_keys': keys}
                elif recipe.get('mode') == 'background_edit':
                    if phase in ('open', 'reference', 'edit_send'):
                        # A stale queue state must never replay a product that already has an output or a send.
                        prior = (run['generated'] or recipe.get('result_sha256') or recipe.get('output_key')
                                 or db.execute('SELECT 1 FROM media WHERE run_id=? LIMIT 1', (run['id'],)).fetchone()
                                 or db.execute('SELECT 1 FROM image_chats WHERE run_id=? LIMIT 1', (run['id'],)).fetchone()
                                 or db.execute("SELECT 1 FROM commands WHERE run_id=? AND kind IN ('send_edit','observe_edit','save_edit') AND state!='cancelled' LIMIT 1",
                                               (run['id'],)).fetchone())
                        if prior:
                            db.execute("UPDATE runs SET state='review',detail=?,updated=? WHERE id=?",
                                       ('Önceki gönderim veya indirme kaydı bulundu. Ürün yeniden gönderilmedi.', now, run['id']))
                            return None
                    base.update(mode='background_edit', reference_id=recipe['reference_id'])
                    if phase == 'open':
                        kind, payload = 'open_chat', base
                    elif phase == 'reference':
                        kind, payload = 'upload_reference', {**base, 'first_prompt': recipe['prompt']}
                    elif phase == 'edit_send':
                        kind, payload = 'send_edit', {**base, 'text': recipe['prompt'], 'produces_images': True, 'expected': 1}
                    elif phase == 'edit_observe':
                        kind, payload = 'observe_edit', {**base, 'text': recipe['prompt'], 'produces_images': True,
                            'expected': 1, 'target_message_id': recipe.get('target_message_id'), 'output_key': recipe.get('output_key')}
                    elif phase == 'edit_save':
                        kind, payload = 'save_edit', {**base, 'target_message_id': recipe['target_message_id'],
                                                      'output_key': recipe['output_key'], 'text': recipe['prompt'], 'require_command_id': True}
                        if recipe.get('cell_jobs') == 1:
                            payload['cell_jobs'] = 1
                    else:
                        raise ValueError('Ürün düzenleme aşaması geçersiz.')
                elif series.enabled(recipe) and phase != 'cleanup_media':
                    planned = series.command(self, db, run, recipe, base)
                    if not planned:
                        return None
                    kind, payload = planned
                elif phase == 'single_save':
                    sequence = recipe['single_sequence']
                    row = db.execute('SELECT * FROM single_outputs WHERE run_id=? AND sequence=?', (run['id'], sequence)).fetchone()
                    kind = 'save_edit'
                    payload = {**base, 'mode':'background_edit', 'single_image':True, 'image_sequence':sequence,
                               'reference_id':recipe['reference_id'], 'chat_url':row['chat_url'], 'output_key':row['output_key'],
                               'target_message_id':row['target_message_id'], 'text':self.single_prompt(recipe, sequence, run['cycle']),
                               'archive_folder':self.archive.folder_name(account_id,run['id']) if self.archive else None,
                               'require_command_id':True}
                elif phase in ('open','reference','prompt1','prompt2','prompt3','repeat','single_open','single_reference','single_send','single_observe'):
                    sequence = recipe.get('single_sequence', 0) + 1
                    if not phase.startswith('single_'):
                        # Dispatch already-journalled sends unchanged above. Every *new* send starts over in a fresh room.
                        if EDIT_CHAT.fullmatch(run['chat_url']):
                            chat_id = run['chat_url'].rstrip('/').rsplit('/', 1)[-1]
                            db.execute('INSERT OR IGNORE INTO image_chats VALUES(?,?,?,?)',
                                       (account_id, chat_id, run['id'], -1))
                        phase = 'single_open'
                        if 'legacy_cleanup_keys' not in recipe:
                            legacy = set(recipe.get('archive_keys', [])) - self.history_keys(run['id'],recipe)
                            recipe['legacy_cleanup_keys'] = sorted(legacy)
                            self.compact_history(db,run['id'],recipe,'legacy_cleanup_keys')
                            self.compact_history(db,run['id'],recipe,'baseline_keys')
                            recipe['archive_keys'] = []
                        db.execute("UPDATE runs SET phase=?,chat_url='',recipe=? WHERE id=?", (phase, encode(recipe), run['id']))
                    base.update(mode='background_edit', single_image=True, image_sequence=sequence, reference_id=recipe['reference_id'],
                                chat_url=run['chat_url'] if phase == 'single_observe' else '')
                    prompt = self.single_prompt(recipe, sequence, run['cycle'])
                    if phase == 'single_open':
                        kind, payload = 'open_chat', base
                    elif phase == 'single_reference':
                        kind, payload = 'upload_reference', {**base, 'first_prompt': prompt}
                    else:
                        kind = 'observe_edit' if phase == 'single_observe' else 'send_edit'
                        payload = {**base, 'text': prompt, 'produces_images': True, 'expected': 1}
                elif phase in ('baseline', 'archive', 'final_archive'):
                    kind, payload = 'archive', {**base, 'full_scan': True, 'baseline': phase == 'baseline',
                                                'exclude_keys': [] if phase == 'baseline' else recipe.get('baseline_keys', [])}
                else:
                    raise ValueError('Bilinmeyen üretim adımı.')
                command_id = self._command(db, account_id, run['id'], kind, payload)
                command = db.execute('SELECT * FROM commands WHERE id=?', (command_id,)).fetchone()
            first_dispatch = command['state'] == 'pending'
            if first_dispatch:
                payload = json.loads(command['payload'])
                owner = None
                if command['kind'] == 'archive' and command['run_id']:
                    owner = db.execute('SELECT recipe,phase FROM runs WHERE id=?', (command['run_id'],)).fetchone()
                    payload.setdefault('baseline', owner['phase'] == 'baseline')
                if self.archive and command['run_id'] and (command['kind'] == 'save_edit'
                        or command['kind'] == 'archive' and not payload.get('baseline')):
                    try:
                        self.archive.download_space()
                    except StorageSpaceUnavailable as exc:
                        db.execute('UPDATE runs SET detail=?,updated=? WHERE id=? AND detail!=?',
                                   (str(exc), now, command['run_id'], str(exc)))
                        return None
                if owner:
                    recipe = json.loads(owner['recipe'])
                    payload.update(flow_name=recipe.get('flow_name') or 'Akışsız',
                                   archive_folder=self.archive.folder_name(account_id, command['run_id']) if self.archive else None,
                                   exclude_keys=[] if payload['baseline'] else sorted(self.history_keys(command['run_id'],recipe)))
                    db.execute('UPDATE commands SET payload=? WHERE id=?', (encode(payload), command['id']))
                    command = db.execute('SELECT * FROM commands WHERE id=?', (command['id'],)).fetchone()
                db.execute("UPDATE commands SET state='dispatched',updated=? WHERE id=?", (now, command['id']))
            reply = {'id': command['id'], 'kind': command['kind'], 'payload': json.loads(command['payload'])}
            if command['kind'] in ('send_prompt','send_edit','save_edit'):
                reply['first_dispatch'] = first_dispatch
            return reply

    def observe_delayed_edit(self, db, run, recipe, cmd, result):
        """Reserve one read-only pass for the exact send just acknowledged by the browser."""
        chat = result.get('chat_url', '')
        target = result.get('target_message_id')
        if (run['phase'] != 'edit_send' or run['state'] not in ('running','paused') or cmd['state'] != 'dispatched'
                or cmd['kind'] != 'send_edit' or result['outcome'] != 'uncertain' or result.get('message_confirmed') is not True
                or result.get('before_send') or result.get('provider_refusal') or result.get('response_complete')
                or result.get('generated_count') not in (None,0,1) or recipe.get('auto_observed_send')
                or not isinstance(chat,str) or not EDIT_CHAT.fullmatch(chat) or '/prompt/' not in chat
                or not isinstance(target,str) or not target.strip() or len(target)>500):
            return False
        detail = str(result.get('detail','')).casefold()
        if re.search(r'reddet|redded|oluşturamıyorum|oluşturamam|düzenleyemem|üretemiyorum|cannot (?:create|generate)|can.t (?:create|generate)|'
                     r'kota|quota|limit reached|rate limit|kullanım sınırı|oturum gerekli|session required|captcha|'
                     r'erişim engel|access denied|forbidden|güvenlik kontrol|content policy|not able to generate|'
                     r'yardımcı olamam|yerine getiremiyorum|can(?:not|.t) (?:help|assist) with', detail):
            return False
        payload = json.loads(cmd['payload'])
        if (payload.get('mode') != 'background_edit' or payload.get('run_id') != run['id']
                or payload.get('text') != recipe['prompt'] or payload.get('reference_id') != recipe['reference_id']
                or any(url and url.rstrip('/') not in ('https://www.meta.ai','https://meta.ai') and url != chat
                       for url in (run['chat_url'],payload.get('chat_url')))
                or (recipe.get('target_message_id') and recipe['target_message_id'] != target)
                or (recipe.get('output_key') and result.get('output_key') and recipe['output_key'] != result['output_key'])):
            return False
        chat_id = chat.rstrip('/').rsplit('/',1)[-1]
        embedded = re.fullmatch(r'(.+)_\d+_user',target)
        if embedded and embedded[1] != chat_id:
            return False
        if db.execute("""SELECT 1 FROM commands WHERE run_id=? AND id!=? AND
                         (kind IN ('send_edit','observe_edit','save_edit') OR account_id!=?) LIMIT 1""",
                      (run['id'],cmd['id'],run['account_id'])).fetchone():
            return False
        variants = [f'https://{host}meta.ai/{route}/{chat_id}{tail}' for host in ('','www.')
                    for route in ('prompt','chat') for tail in ('','/')]
        if (db.execute('SELECT 1 FROM runs WHERE id!=? AND chat_url IN (?,?,?,?,?,?,?,?) LIMIT 1',
                       (run['id'],*variants)).fetchone() or
                db.execute('SELECT 1 FROM image_chats WHERE chat_id=? AND (run_id!=? OR image_sequence!=1) LIMIT 1',
                           (chat_id,run['id'])).fetchone()):
            return False
        db.execute('INSERT OR IGNORE INTO image_chats VALUES(?,?,?,1)',(run['account_id'],chat_id,run['id']))
        recipe.update(target_message_id=target,auto_observed_send=cmd['id'])
        if result.get('output_key'):
            recipe['output_key'] = result['output_key']
        return True

    def _check_saved_product(self, account, command_id, result):
        # Image processing runs outside the command transaction. The acknowledgement
        # rechecks the file and command identities before using the decision.
        if result['outcome'] != 'ok' or not result.get('sha256'):
            return None
        row = self.store.one("""SELECT r.id,json_extract(r.recipe,'$.reference_id') AS ref,
                json_extract(r.recipe,'$.prompt') AS prompt,s.value
            FROM commands c JOIN runs r ON r.id=c.run_id AND r.account_id=c.account_id
            JOIN media m ON m.run_id=r.id AND m.account_id=c.account_id AND m.source_key='edit:'||r.id
            JOIN settings s ON s.key='reference_'||json_extract(r.recipe,'$.reference_id')
            WHERE c.id=? AND c.account_id=? AND (c.state IN ('dispatched','uncertain')
              OR (c.state='finished' AND r.state='quality')) AND c.kind='save_edit'
              AND r.phase IN ('edit_save','edit_quality') AND json_extract(r.recipe,'$.mode')='background_edit'
              AND m.sha256=? AND json_extract(r.recipe,'$.output_key')=?""",
            (command_id, account, result['sha256'], result.get('output_key')))
        if not row or not self.archive:
            return None
        try:
            artifact = self.archive.for_run(account, result['sha256'], row['id'])
            if artifact:
                verify_product_result(result['sha256'], artifact['width'], artifact['height'], result.get('output_key'))
                verdict = check_files(json.loads(row['value'])['path'], row['ref'], artifact['path'], prompt=row['prompt'])
                return row['ref'], result['sha256'], verdict
        except (ValueError, OSError) as exc:
            return row['ref'], result['sha256'], {'verdict': 'error', 'reason': str(exc)}
        return None

    def reject_product(self, db, run, recipe, sha, reason):
        """Retire one verified candidate and atomically point its item at a fresh run."""
        attempt = recipe.get('quality_attempt', 1)
        detail = f'{attempt}. deneme reddedildi. {reason}'
        recipe.update(rejected_sha256=sha, quality_reason=reason)
        recipe.pop('result_sha256', None)
        recipe.pop('result_path', None)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_items'").fetchone():
            return detail
        owner = db.execute("""SELECT b.status FROM pilot_items i JOIN pilot_batches b ON b.id=i.batch_id
                WHERE i.id=? AND i.batch_id=? AND i.run_id=? AND i.reference_id=?
                  AND i.assigned_account=? AND i.status='submitted'""",
            (recipe['item_id'], recipe['batch_id'], run['id'], recipe['reference_id'], run['account_id'])).fetchone()
        if not owner:
            return detail
        cells = recipe.get('cell_jobs') == 1
        if attempt >= (MAX_PRODUCT_ATTEMPTS + 1 if cells else MAX_PRODUCT_ATTEMPTS):
            status = 'quality_skipped' if cells else 'rejected'
            detail = ('Atlandı — kalite doğrulanamadı. ' + detail if cells else detail + ' Deneme sınırına ulaşıldı.')
            db.execute("UPDATE pilot_items SET status=?,review_reason=?,detail=? WHERE run_id=?",
                       (status, reason, detail, run['id']))
            return detail
        held = run['state'] == 'paused' or owner['status'] == 'paused'
        # Manual review can happen after the account has started another batch.
        try:
            self.ensure_pilot_account_available(db, run['account_id'], recipe['batch_id'])
        except ValueError:
            held = True
        state = 'paused' if held else 'queued'
        detail += f' Yeni sohbet için {attempt + 1}. deneme ' + ('duraklatıldı.' if held else 'sırada.')
        self._retry_product(db, run, recipe, state, attempt + 1, detail, reason)
        return detail

    @staticmethod
    def _retry_product(db, run, recipe, state, attempt, detail, reason):
        next_recipe = {k: recipe[k] for k in ('mode','item_id','batch_id','reference_id','prompt','flow_name','cell_jobs') if k in recipe}
        next_recipe.update(quality_attempt=attempt, previous_run=run['id'])
        next_id, now = uid(), time.time()
        # Keep the original queue position and the earlier attempt's command/receipt records.
        created = math.nextafter(run['created'], -math.inf) if recipe.get('cell_jobs') == 1 else run['created']
        db.execute("""INSERT INTO runs(id,account_id,recipe,phase,state,detail,created,updated)
                      VALUES(?,?,?,'open',?,?,?,?)""",
                   (next_id,run['account_id'],encode(next_recipe),state,detail,created,now))
        db.execute("UPDATE pilot_items SET run_id=?,review_reason=?,detail='' WHERE run_id=?",
                   (next_id,reason,run['id']))

    def _requeue_cell(self, db, run, recipe, cmd, result):
        # An explicit provider refusal without an output and a pre-send quota block are safe.
        # A banner after clicking Send may coexist with an unfinished response.
        if result.get('output_key') or result.get('generated_count') not in (None, 0) or recipe.get('output_key'):
            return
        if cmd['kind'] in ('open_chat', 'upload_reference') or result.get('before_send') is True:
            if result.get('message_confirmed'):
                return
            if db.execute("""SELECT 1 FROM commands WHERE run_id=? AND id!=?
                    AND kind IN ('send_edit','observe_edit','save_edit') LIMIT 1""", (run['id'], cmd['id'])).fetchone():
                return
        elif (cmd['kind'] not in ('send_edit', 'observe_edit') or not confirmed_quota_reply(result)
              or cmd['kind'] == 'observe_edit' and run['chat_url'] != result.get('chat_url')
              or recipe.get('target_message_id') and recipe['target_message_id'] != result.get('target_message_id')):
            return
        if db.execute("SELECT 1 FROM media WHERE run_id=? LIMIT 1", (run['id'],)).fetchone():
            return
        if not db.execute("""SELECT 1 FROM pilot_items i JOIN pilot_batches b ON b.id=i.batch_id
                WHERE i.run_id=? AND i.id=? AND i.status='submitted' AND i.assigned_account=? AND b.cell_jobs=1""",
                (run['id'], recipe['item_id'], run['account_id'])).fetchone():
            return
        count = db.execute("SELECT COUNT(*) FROM pilot_quality_attempts WHERE item_id=?", (recipe['item_id'],)).fetchone()[0]
        state = 'paused' if run['state'] == 'paused' else 'queued'
        self._retry_product(db, run, recipe, state, count + 1, 'Kalite denemesi harcanmadı. Kullanılabilir hesap bekleniyor.', '')

    def _advance_background(self, db, run, recipe, kind, result, checked, *, defer_quality=False):
        phase, state = run['phase'], run['state']
        cells = recipe.get('cell_jobs') == 1
        if phase == 'open' and kind == 'open_chat' and result.get('empty_chat') is True:
            return 'reference', state, 0, ''
        if phase == 'reference' and kind == 'upload_reference' and result.get('attached_sha256') == recipe['reference_id']:
            return 'edit_send', state, 0, ''
        if (phase, kind) in (('edit_send', 'send_edit'), ('edit_observe', 'observe_edit')):
            if not (result.get('message_confirmed') and result.get('response_complete') and
                    result.get('target_message_id') and result.get('output_key') and
                    EDIT_CHAT.fullmatch(str(result.get('chat_url', '')))):
                raise ValueError('Yanıt ve bu ürüne ait tek bir görsel doğrulanamadı.')
            if cells:
                target, key = result['target_message_id'], result['output_key']
                if (result.get('generated_count', 1) != 1 or not isinstance(target, str) or not target.strip()
                        or len(target) > 500 or not isinstance(key, str) or not key.strip() or len(key) > 6000):
                    raise ValueError('Bu hücreye ait tek görsel ve mesaj kimliği doğrulanamadı.')
                embedded = re.fullmatch(r'(.+)_\d+_user', target)
                if embedded and embedded[1] != result['chat_url'].rstrip('/').rsplit('/', 1)[-1]:
                    raise ValueError('Yanıtın mesaj kimliği ürün sohbetiyle eşleşmedi.')
            if kind == 'observe_edit' and (result['chat_url'] != run['chat_url'] or any(
                    recipe.get(key) and result[key] != recipe[key] for key in ('target_message_id', 'output_key'))):
                raise ValueError('Sohbet, ürün mesajı veya görsel önceki kayıtla eşleşmedi.')
            self.claim_chat(db, run, result['chat_url'], 1, any_account=cells)
            recipe.update(target_message_id=result['target_message_id'], output_key=result['output_key'])
            if isinstance(result.get('protected_keys'),list) and result['output_key'] in result['protected_keys']:
                recipe['protected_media_keys'] = [result['output_key']]
            return 'edit_save', state, 0, ''
        if phase not in ('edit_save','edit_quality') or kind != 'save_edit':
            raise ValueError('Yeni sohbet veya yüklenen ürün fotoğrafı doğrulanamadı.')
        account_id, sha = run['account_id'], result.get('sha256')
        media = db.execute('SELECT sha256 FROM media WHERE account_id=? AND run_id=? AND source_key=?',
                           (account_id, run['id'], 'edit:' + run['id'])).fetchone()
        if not media or media['sha256'] != sha or result.get('output_key') != recipe['output_key']:
            raise ValueError('İndirme sonucu bu ürünün yanıtıyla eşleşmedi.')
        artifact = self.archive.for_run(account_id, sha, run['id']) if self.archive else None
        if artifact:
            verify_product_result(sha, artifact['width'], artifact['height'])
        if artifact and self.media_cleanup:
            if isinstance(result.get('protected_keys'),list) and recipe['output_key'] in result['protected_keys']:
                recipe['protected_media_keys'] = [recipe['output_key']]
            self.media_cleanup.register(db,run,recipe,recipe['output_key'],'edit:'+run['id'],sha)
        if artifact and cells and defer_quality:
            return 'edit_quality', 'quality', 0, 'İndirildi. Ürün kalite kontrolü bekliyor.'
        if not artifact or not checked or checked[:2] != (recipe['reference_id'], sha):
            raise ValueError('Ürünün kaynak ve sonuç dosyaları doğrulanamadı.')
        previous = db.execute("""SELECT 1 FROM media m JOIN runs r ON r.id=m.run_id WHERE m.sha256=?
                                 AND r.id!=? AND json_extract(r.recipe,'$.mode')='background_edit'
                                 AND json_extract(r.recipe,'$.reference_id')!=? LIMIT 1""",
                              (sha, run['id'], recipe['reference_id'])).fetchone()
        if previous and not cells:
            raise ValueError('Aynı sonuç başka bir kaynak fotoğraf için de indirildi. İnceleme gerekli.')
        verdict = checked[2]
        if verdict['verdict'] == 'error':
            raise ValueError(verdict['reason'])
        if recipe.get('previous_run') and db.execute("""SELECT 1 FROM runs WHERE (account_id=? OR ?)
                AND json_extract(recipe,'$.mode')='background_edit' AND json_extract(recipe,'$.batch_id')=?
                AND json_extract(recipe,'$.item_id')=? AND json_extract(recipe,'$.reference_id')=?
                AND json_extract(recipe,'$.rejected_sha256')=? LIMIT 1""",
                (account_id, cells, recipe['batch_id'], recipe['item_id'], recipe['reference_id'], sha)).fetchone():
            verdict = {'verdict':'reject', 'reason':'Meta bu ürün için daha önce reddedilen dosyayı tekrar döndürdü.'}
        if cells:
            if previous:
                verdict = {'verdict':'reject', 'reason':'Aynı sonuç farklı bir kaynak fotoğraf için de indirildi.'}
            owner = db.execute("""SELECT 1 FROM pilot_items i JOIN pilot_batches b ON b.id=i.batch_id
                WHERE i.id=? AND i.run_id=? AND i.status='submitted' AND i.assigned_account=?
                      AND i.reference_id=? AND b.cell_jobs=1""",
                (recipe['item_id'], run['id'], account_id, recipe['reference_id'])).fetchone()
            if not owner:
                raise ValueError('Görselin güncel Excel hücresiyle eşleşmesi doğrulanamadı.')
            attempt = db.execute("SELECT COUNT(*)+1 FROM pilot_quality_attempts WHERE item_id=?", (recipe['item_id'],)).fetchone()[0]
            if attempt > MAX_PRODUCT_ATTEMPTS + 1:
                raise ValueError('Bu hücre için kalite denemesi sınırına ulaşıldı.')
            recipe['quality_attempt'] = attempt
            db.execute("INSERT INTO pilot_quality_attempts(item_id,attempt,run_id,verdict,reason) VALUES(?,?,?,?,?)",
                (recipe['item_id'], attempt, run['id'], verdict['verdict'], verdict['reason']))
        recipe['product_check'] = verdict
        if verdict['verdict'] == 'reject' or (cells and verdict['verdict'] != 'pass'):
            detail = self.reject_product(db, run, recipe, sha, verdict['reason'])
            phase, state = 'quality_rejected', 'review'
            return phase, state, 0, detail
        recipe.update(result_sha256=sha, result_path=artifact['path'])
        if cells:
            db.execute("UPDATE pilot_items SET status='approved',review_reason='',detail=? WHERE run_id=?",
                       ('Ürün doğrulandı. Link Merkezi sırasına alındı.', run['id']))
        phase,state,detail = 'edit_save','completed', 'Ürün kalite kontrolünü geçti.' if cells else verdict['reason']
        return phase, state, 1, detail

    @staticmethod
    def queue_cleanup(db, run, recipe, keys, phase, state, detail):
        cleaned = {row[0] for row in db.execute("""SELECT source_key FROM run_history_keys
            WHERE run_id=? AND kind='media_cleaned'""", (run['id'],))}
        remaining = sorted(set(keys) - cleaned)
        if not remaining:
            return phase, state, detail
        recipe.update(cleanup_keys=remaining, cleanup_return={'phase': phase, 'state': state, 'detail': detail})
        return 'cleanup_media', 'running', 'Medya temizliği bekliyor. Yerel dosya doğrulandı.'

    @staticmethod
    def advance_cleanup(db, run, recipe, requested, result, outcome, detail, now):
        remaining = set(recipe['cleanup_keys'])
        removed, absent = result.get('removed_keys', []), result.get('absent_keys', [])
        valid = all(isinstance(items, list) and all(isinstance(key, str) for key in items)
                    for items in (removed, absent))
        if not valid or set(removed) & set(absent) or not (set(removed) | set(absent)) <= requested & remaining:
            removed, absent, outcome = [], [], 'error'
        confirmed = set(removed)
        if outcome != 'ok' or confirmed != requested:
            outcome = 'error'
        db.executemany("INSERT OR IGNORE INTO run_history_keys VALUES(?,'media_cleaned',?)",
                       ((run['id'], key) for key in confirmed))
        remaining -= confirmed
        removed_count = recipe.get('cleanup_removed',0) + len(removed)
        if not remaining:
            target = recipe.pop('cleanup_return')
            for key in ('cleanup_keys','cleanup_removed','cleanup_retry_at','cleanup_failures'):
                recipe.pop(key, None)
            return target['phase'], target['state'], f"{target['detail']} Medya temizliği doğrulandı ({removed_count} silindi).", 'ok'
        recipe.update(cleanup_keys=sorted(remaining), cleanup_removed=removed_count)
        if outcome != 'ok':
            failures = recipe.get('cleanup_failures',0) + 1
            recipe.update(cleanup_failures=failures, cleanup_retry_at=now + min(900, 15 * 2 ** min(failures-1,6)))
            return 'cleanup_media', 'queued', 'Medya temizliği yeniden denenecek. ' + (detail or 'Silme sonucu doğrulanamadı.'), outcome
        recipe.pop('cleanup_retry_at', None)
        return 'cleanup_media', 'running', f'{len(remaining)} görsel için Medya temizliği sürüyor.', outcome

    def next_cell_quality(self):
        return self.store.one("""SELECT r.id AS run_id,r.account_id,r.updated AS queued_at,c.id AS command_id,c.result
            FROM runs r JOIN commands c ON c.run_id=r.id AND c.account_id=r.account_id
            WHERE r.state='quality' AND r.phase IN ('edit_save','edit_quality') AND c.kind='save_edit' AND c.state='finished'
              AND json_extract(c.result,'$.outcome')='ok' ORDER BY r.created,r.rowid,c.created DESC LIMIT 1""")

    def finish_cell_quality(self, job):
        result = json.loads(job['result'])
        checked = self._check_saved_product(job['account_id'],job['command_id'],result)
        with self.store.transaction() as db:
            run = db.execute("SELECT * FROM runs WHERE id=? AND state='quality'", (job['run_id'],)).fetchone()
            if not run:
                return
            recipe = json.loads(run['recipe'])
            try:
                phase, state, generated, detail = self._advance_background(db, run, recipe, 'save_edit', result, checked)
            except (OSError, ValueError) as exc:
                phase, state, generated, detail = 'edit_quality', 'review', 0, str(exc)
            now = time.time()
            db.execute("UPDATE runs SET recipe=?,state=?,phase=?,generated=?,detail=?,updated=? WHERE id=?",
                       (encode(recipe),state,phase,generated,detail,now,run['id']))
            self.store.event('quality',detail,run['account_id'],run['id'])

    def heartbeat(self, account_id, command_id):
        with self.store.transaction() as db:
            db.execute("UPDATE commands SET updated=? WHERE id=? AND account_id=? AND state='dispatched'",
                       (time.time(), command_id, account_id))

    def resume(self):
        """Give browser journals time to return after a worker or Windows restart."""
        now = time.time()
        with self.store.transaction() as db:
            db.execute("DELETE FROM settings WHERE key GLOB 'profile_starting_*'")
            db.execute("UPDATE commands SET state='cancelled' WHERE kind='close_profile' AND state IN ('pending','dispatched')")
            db.execute("UPDATE commands SET updated=? WHERE state='dispatched'", (now,))
            db.execute("""UPDATE runs SET state='queued',updated=? WHERE phase='cleanup_media' AND state='review'
                AND json_type(recipe,'$.cleanup_return')='object' AND json_array_length(recipe,'$.cleanup_keys')>0""", (now,))

    def recover_downloads(self):
        """Proceed from the exact committed file when a save acknowledgement was lost."""
        if not self.archive:
            return
        for row in self.store.all("""SELECT c.id,c.account_id,c.payload,m.sha256
            FROM commands c JOIN runs r ON r.id=c.run_id AND r.account_id=c.account_id
            JOIN media m ON m.account_id=c.account_id AND m.run_id=r.id
                AND m.source_key=CASE r.phase WHEN 'edit_save' THEN 'edit:'||r.id
                    ELSE json_extract(c.payload,'$.output_key') END
            WHERE c.kind='save_edit' AND c.state='dispatched' AND r.phase IN ('edit_save','single_save')
                AND r.state='running' ORDER BY r.created LIMIT 12"""):
            payload = json.loads(row['payload'])
            try:
                archived = self.archive.for_run(row['account_id'],row['sha256'],payload['run_id'])
                if archived:
                    self.acknowledge(row['account_id'],row['id'], {
                        'outcome':'ok','sha256':row['sha256'],'output_key':payload['output_key'],
                        'method':'archive_recovery'
                    }, queue_cell_quality=True)
            except (OSError, ValueError) as exc:
                self.store.event('archive_recovery',str(exc),row['account_id'],payload['run_id'])

    def recover_offline(self, timeout=180):
        """A vanished browser cannot hold the whole account pool indefinitely."""
        now = time.time()
        with self.store.transaction() as db:
            if self.media_cleanup:
                self.media_cleanup.recover(db,now,timeout)
            rows = db.execute("""SELECT c.id,c.kind,c.payload,c.run_id,c.account_id,r.phase,r.recipe
                FROM commands c JOIN runs r ON r.id=c.run_id
                WHERE c.state='dispatched' AND c.updated<? AND r.state='running' AND json_extract(c.payload,'$.scoped_cleanup') IS NOT 1""", (now-timeout,)).fetchall()
            for row in rows:
                if row['kind'] == 'cleanup_media' and row['phase'] == 'cleanup_media':
                    recipe = json.loads(row['recipe'])
                    _, state, detail, _ = self.advance_cleanup(db, {'id':row['run_id']}, recipe,
                         set(json.loads(row['payload'])['source_keys']), {}, 'error', 'Eklenti bağlantısı kesildi.', now)
                    db.execute("UPDATE commands SET state='resolved',updated=?,result=? WHERE id=?",
                               (now,encode({'outcome':'error', 'detail':detail}),row['id']))
                    db.execute('UPDATE runs SET state=?,recipe=?,detail=?,updated=? WHERE id=?',
                               (state,encode(recipe),detail,now,row['run_id']))
                    continue
                detail = 'Eklenti bağlantısı kesildi. Gönderim tekrarlanmadı; kayıtlar kontrol için korundu.'
                db.execute("UPDATE commands SET state='uncertain' WHERE id=?", (row['id'],))
                db.execute("UPDATE runs SET state='review',detail=?,updated=? WHERE id=?", (detail, now, row['run_id']))
                db.execute('INSERT INTO events(created,account_id,run_id,kind,message) VALUES(?,?,?,?,?)', (now, row['account_id'], row['run_id'], 'connection_lost', detail))
        return len(rows)

    def command_receipt(self, db, command, replayed=False):
        receipt = {'accepted': True, **({'replayed':True} if replayed else {})}
        if command['kind'] not in ('send_edit','observe_edit'):
            return receipt
        # Read the durable result even on ACK replay. A later recovery or active command
        # invalidates the browser's authority to retire this work tab.
        row = db.execute("""SELECT c.result,c.payload,r.id,r.recipe,r.chat_url,r.account_id
            FROM commands c JOIN runs r ON r.id=c.run_id AND r.account_id=c.account_id
            WHERE c.id=? AND c.state='finished' AND r.state='review'
              AND r.phase=CASE c.kind WHEN 'send_edit' THEN 'edit_send' ELSE 'edit_observe' END
              AND NOT EXISTS(SELECT 1 FROM commands later WHERE later.run_id=r.id AND later.rowid>c.rowid)
              AND NOT EXISTS(SELECT 1 FROM commands busy WHERE busy.account_id=r.account_id
                             AND (busy.state IN ('pending','dispatched') OR (busy.state='uncertain'
                                  AND busy.kind IN ('send_edit','send_prompt','observe_edit','save_edit'))))""",(command['id'],)).fetchone()
        if not row:
            return receipt
        result, payload, recipe = (json.loads(row[k] or '{}') for k in ('result','payload','recipe'))
        target, chat = result.get('target_message_id'),row['chat_url']
        if (recipe.get('mode') != 'background_edit' or payload.get('mode') != 'background_edit'
                or not isinstance(target,str) or not target.strip() or not EDIT_CHAT.fullmatch(chat)
                or result.get('chat_url') != chat or result.get('message_confirmed') is not True
                or result.get('before_send') or result.get('output_key') or payload.get('run_id') != row['id']
                or payload.get('reference_id') != recipe.get('reference_id') or payload.get('text') != recipe.get('prompt')
                or any(x and x!=target for x in (payload.get('target_message_id'),recipe.get('target_message_id')))
                or (command['kind']=='observe_edit' and payload.get('chat_url')!=chat)):
            return receipt
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pilot_items'").fetchone():
            return receipt
        if not db.execute("""SELECT 1 FROM pilot_items WHERE id=? AND batch_id=? AND run_id=?
                AND assigned_account=? AND reference_id=? AND status='submitted'""",
                (recipe.get('item_id'),recipe.get('batch_id'),row['id'],row['account_id'],recipe.get('reference_id'))).fetchone():
            return receipt
        refusal = result.get('outcome')=='error' and result.get('provider_refusal') is True and result.get('response_complete') is True
        text = result.get('observed_text_only') is True and isinstance(result.get('reply_text'),str) and bool(result['reply_text'].strip())
        unreadable = re.fullmatch(r'Tek bir yeni sohbet görseli doğrulanamadı\. Yanıt: 1, görsel adayı: [01], okunabilir kaynak: 0\.',
                                  str(result.get('detail') or ''))
        if not (refusal or (result.get('outcome')=='quota' and confirmed_quota_reply(result)) or (result.get('outcome')=='uncertain' and (text or unreadable))):
            return receipt
        sends = db.execute("SELECT account_id,payload,result,state FROM commands WHERE run_id=? AND kind='send_edit'", (row['id'],)).fetchall()
        if len(sends)!=1 or sends[0]['account_id']!=row['account_id'] or sends[0]['state']!='finished':
            return receipt
        sent, frozen = (json.loads(sends[0][k] or '{}') for k in ('result','payload'))
        if (sent.get('message_confirmed') is not True or sent.get('before_send') or sent.get('chat_url')!=chat or
                sent.get('target_message_id')!=target or frozen.get('text')!=recipe.get('prompt') or
                frozen.get('reference_id')!=recipe.get('reference_id') or frozen.get('run_id')!=row['id']):
            return receipt
        chat_id = chat.rstrip('/').rsplit('/',1)[-1]
        embedded = re.fullmatch(r'(.+)_\d+_user',target)
        if embedded and embedded[1] != chat_id:
            return receipt
        variants = [f'https://{host}meta.ai/{route}/{chat_id}{tail}' for host in ('','www.')
                    for route in ('prompt','chat') for tail in ('','/')]
        if (db.execute('SELECT 1 FROM runs WHERE id!=? AND chat_url IN (?,?,?,?,?,?,?,?) LIMIT 1',(row['id'],*variants)).fetchone()
                or db.execute('SELECT 1 FROM image_chats WHERE chat_id=? AND (run_id!=? OR image_sequence!=1) LIMIT 1',
                              (chat_id,row['id'])).fetchone()):
            return receipt
        receipt['review_chat'] = {'run_id':row['id'],'command_id':command['id'],'chat_url':chat,'target_message_id':target}
        return receipt

    def acknowledge(self, account_id, command_id, result, *, queue_cell_quality=False):
        if not isinstance(result, dict) or result.get('outcome') not in ('ok', 'error', 'uncertain', 'quota', 'session_required', 'challenge', 'storage_wait'):
            raise ValueError('Komut sonucu geçersiz.')
        defer = queue_cell_quality and result['outcome'] == 'ok' and result.get('sha256') and self.store.one("""
            SELECT 1 FROM commands c JOIN runs r ON r.id=c.run_id WHERE c.id=? AND c.account_id=?
              AND c.kind='save_edit' AND json_extract(r.recipe,'$.mode')='background_edit'""", (command_id,account_id))
        checked = None if defer else self._check_saved_product(account_id, command_id, result)
        now = time.time()
        with self.store.transaction() as db:
            cmd = db.execute('SELECT * FROM commands WHERE id=? AND account_id=?', (command_id, account_id)).fetchone()
            if not cmd:
                raise ValueError('Komut bu hesaba ait değil.')
            if cmd['state'] in ('finished', 'resolved'):
                return self.command_receipt(db,cmd,replayed=True)
            if cmd['state'] not in ('dispatched', 'uncertain'):
                raise ValueError('Komut yürütülmedi.')
            if self.is_scoped_cleanup(cmd):
                return self.media_cleanup.finish(db,cmd,result,now)
            outcome = result['outcome']
            detail = str(result.get('detail', ''))[:1500]
            run = db.execute('SELECT * FROM runs WHERE id=?', (cmd['run_id'],)).fetchone() if cmd['run_id'] else None
            if outcome == 'storage_wait':
                payload = json.loads(cmd['payload'])
                if not run or cmd['state'] != 'dispatched' or cmd['kind'] not in ('archive', 'save_edit') or payload.get('baseline'):
                    raise ValueError('Bu komut disk alanı bekleme durumuna alınamaz.')
                db.execute("UPDATE commands SET state='finished',result=?,updated=? WHERE id=?",
                           (encode(result), now, command_id))
                if run['state'] in ('running', 'queued', 'paused'):
                    retry = self._command(db, account_id, run['id'], cmd['kind'], payload)
                    db.execute('UPDATE commands SET available=? WHERE id=?', (now + 30, retry))
                    db.execute('UPDATE runs SET detail=?,updated=? WHERE id=?', (detail, now, run['id']))
                return {'accepted': True}
            series_run = run and series.enabled(json.loads(run['recipe']))
            if cmd['kind'] == 'archive' and outcome == 'ok' and not (series_run and run['phase'] == 'series_archive'):
                keys = result.get('source_keys', [])
                baseline = json.loads(cmd['payload']).get('baseline') is True
                if result.get('scan_reason') != 'end-observed' or not isinstance(keys, list) or (not keys and not result.get('empty_confirmed')):
                    outcome, detail = 'error', 'Kütüphanenin sonu veya bulunan kaynak listesi doğrulanamadı.'
                elif not baseline and run and self.history_keys(run['id'],json.loads(run['recipe']),subset=keys):
                    outcome, detail = 'error', 'Başlangıçta bulunan eski görseller yeni akışın arşivine alınamaz.'
                elif not baseline and (not self.archive or len(self.archive.sources(account_id, keys, cmd['run_id'])) != len(set(keys))):
                    # sources processes a bounded batch; large libraries are checked in chunks.
                    valid_count = 0
                    if self.archive:
                        for pos in range(0, len(keys), 180):
                            valid_count += len(self.archive.sources(account_id, keys[pos:pos + 180], cmd['run_id']))
                    if valid_count != len(set(keys)):
                        outcome, detail = 'error', 'Bulunan görsellerin bir bölümü diskte doğrulanamadı. Arşiv eksik.'
            if outcome == 'ok' and cmd['kind'] in ('send_prompt','observe_prompt'):
                if not result.get('message_confirmed') or not result.get('response_complete'):
                    outcome, detail = 'uncertain', 'Mesaj veya yanıt tamamlanması doğrulanamadı; yeniden gönderilmedi.'
                elif series_run:
                    try:
                        series.verify_turn(run, result)
                    except ValueError as error:
                        outcome, detail = 'uncertain', str(error)
            db.execute("UPDATE commands SET state='finished',result=?,updated=? WHERE id=?", (encode({**result, 'outcome': outcome, 'detail': detail}), now, command_id))
            if not run:
                if cmd['kind'] == 'close_profile':
                    return {'accepted': True}
                if outcome == 'ok' and cmd['kind'] in ('signup', 'check_session') and not result.get('session_confirmed'):
                    outcome, detail = 'session_required', 'Meta AI hesap oturumu doğrulanmadı.'
                    db.execute('UPDATE commands SET result=? WHERE id=?', (encode({**result, 'outcome': outcome, 'detail': detail}), command_id))
                pilot_quota_resume.record(self.store, db, account_id, cmd['kind'], outcome,
                                          {**result, 'detail': detail}, now)
                return {'accepted': True}
            recipe = json.loads(run['recipe'])
            phase, state, quota = run['phase'], run['state'], run['quota']
            generated = run['generated']
            if phase == 'cleanup_media' and cmd['kind'] == 'cleanup_media':
                requested = set(json.loads(cmd['payload'])['source_keys'])
                phase, state, detail, outcome = self.advance_cleanup(db, run, recipe, requested, result, outcome, detail, now)
                db.execute('UPDATE commands SET result=? WHERE id=?', (encode({**result,'outcome':outcome,'detail':detail}),command_id))
            elif recipe.get('mode') == 'background_edit':
                if (cmd['kind'] in ('send_edit', 'observe_edit') and outcome in ('uncertain', 'error')
                        and confirmed_quota_reply(result)):
                    outcome = 'quota'
                    detail = 'Meta AI görsel üretim kotasının dolduğunu bildirdi. ' + str(result.get('reply_text') or detail)[:600]
                if outcome == 'ok':
                    try:
                        phase, state, generated, detail = self._advance_background(
                            db, run, recipe, cmd['kind'], result, checked, defer_quality=bool(defer))
                    except (OSError, ValueError) as exc:
                        outcome, detail = 'error', str(exc)
                if outcome != 'ok':
                    state = 'review'
                    if outcome in ('quota','challenge','session_required'):
                        account_state = 'quota' if outcome == 'quota' else 'session_required'
                        db.execute('UPDATE accounts SET state=?,detail=? WHERE id=?', (account_state, detail, account_id))
                    db.execute('UPDATE commands SET result=? WHERE id=?',
                               (encode({**result, 'outcome': outcome, 'detail': detail}), command_id))
                    if outcome in ('quota','session_required','challenge') and recipe.get('cell_jobs') == 1:
                        self._requeue_cell(db, run, recipe, cmd, result)
                    observation = ({**result, 'outcome':'uncertain', 'detail':''} if outcome == 'quota'
                                   and recipe.get('cell_jobs') == 1 and not confirmed_quota_reply(result) else result)
                    if observation.get('outcome') == 'uncertain' and self.observe_delayed_edit(db, run, recipe, cmd, observation):
                        phase, state = 'edit_observe', run['state']
                        detail = 'Gönderilen ürünün aynı sohbetteki yanıtı bir kez daha kontrol edilecek.'
            elif series_run and phase != 'cleanup_media':
                phase, state, quota, generated, series_chat, detail = series.advance(
                    self, db, run, recipe, cmd, {**result, 'quota_reply_confirmed': confirmed_quota_reply(result)},
                    outcome, detail, now)
            elif phase.startswith('single_'):
                # On loss of the sender acknowledgement, only observation of the original room is allowed.
                if outcome == 'ok':
                    try:
                        if phase == 'single_open' and cmd['kind'] == 'open_chat' and result.get('empty_chat') is True:
                            phase = 'single_reference'
                        elif phase == 'single_reference' and cmd['kind'] == 'upload_reference' and result.get('attached_sha256') == recipe['reference_id']:
                            phase = 'single_send'
                        elif cmd['kind'] in ('send_edit', 'observe_edit') and phase in ('single_send', 'single_observe'):
                            sequence = recipe.get('single_sequence', 0) + 1
                            if not (result.get('message_confirmed') and result.get('response_complete') and result.get('target_message_id')
                                    and result.get('output_key') and result.get('generated_count', 1) == 1):
                                raise ValueError('Sohbet yanıtında tam olarak bir bitmiş görsel doğrulanamadı.')
                            if phase == 'single_observe' and run['chat_url'] != result.get('chat_url'):
                                raise ValueError('İncelenen sohbet gönderimin sohbetiyle eşleşmedi.')
                            key = result['output_key']
                            if (not isinstance(key, str) or len(key) > 6000 or key.startswith('edit:') or self.history_keys(run['id'],recipe,subset=[key])
                                    or db.execute("SELECT 1 FROM media WHERE account_id=? AND source_key=?", (account_id,key)).fetchone()
                                    or db.execute("SELECT 1 FROM single_outputs WHERE account_id=? AND output_key=?", (account_id,key)).fetchone()):
                                raise ValueError('Görsel kaynağı önceden kullanılmış veya belirsiz.')
                            self.claim_chat(db, run, str(result.get('chat_url', '')), sequence)
                            db.execute("""INSERT INTO single_outputs(run_id,account_id,sequence,cycle,chat_url,target_message_id,output_key)
                                          VALUES(?,?,?,?,?,?,?)""", (run['id'],account_id,sequence,run['cycle'],result['chat_url'],result['target_message_id'],key))
                            recipe['single_sequence'] = sequence
                            recipe['single_in_batch'] = recipe.get('single_in_batch', 0) + 1
                            generated += 1
                            phase = 'single_save'
                            recipe['last_observed'] = recipe['single_in_batch']
                        elif phase == 'single_save' and cmd['kind'] == 'save_edit':
                            output = db.execute("""SELECT o.output_key,m.sha256 FROM single_outputs o LEFT JOIN media m ON
                                m.account_id=o.account_id AND m.run_id=o.run_id AND m.source_key=o.output_key
                                WHERE o.run_id=? AND o.sequence=?""", (run['id'],recipe['single_sequence'])).fetchone()
                            if (not output or not output['sha256'] or result.get('sha256') != output['sha256']
                                    or result.get('output_key') != output['output_key']):
                                raise ValueError('Sohbetin indirme makbuzu beklenen dosyayla eşleşmedi.')
                            db.execute('UPDATE single_outputs SET sha256=? WHERE run_id=? AND sequence=?',
                                       (output['sha256'],run['id'],recipe['single_sequence']))
                            phase, state, detail = self.after_single_download(db, run, recipe)
                        else:
                            raise ValueError('Yeni boş sohbet veya kaynağın eklendiği doğrulanamadı.')
                    except ValueError as exc:
                        outcome, detail = 'uncertain', str(exc)
                if outcome != 'ok':
                    state = 'review'
                    if outcome in ('quota', 'session_required', 'challenge'):
                        account_state = 'quota' if outcome == 'quota' else 'session_required'
                        db.execute('UPDATE accounts SET state=?,detail=? WHERE id=?', (account_state, detail, account_id))
                        if outcome == 'quota' and (cmd['kind'] in ('open_chat', 'upload_reference') or result.get('before_send') is True):
                            recipe['quota_phase'] = 'single_open'
                            quota, phase, state = 1, 'final_archive', 'running'
                    db.execute('UPDATE commands SET result=? WHERE id=?',
                               (encode({**result, 'outcome': outcome, 'detail': detail}), command_id))
                    if cmd['kind'] == 'save_edit' and outcome in ('error','uncertain'):
                        phase, state, detail = self.after_single_download(db, run, recipe)
            elif outcome == 'quota':
                recipe['quota_phase'] = phase
                quota, phase, state = 1, 'final_archive', 'running'
                db.execute("UPDATE accounts SET state='quota',detail=? WHERE id=?", (detail, account_id))
            elif outcome != 'ok':
                safe_retry = cmd['kind'] in ('archive', 'open_chat', 'upload_reference') or (cmd['kind'] == 'send_prompt' and result.get('before_send') is True)
                if cmd['kind'] in ('send_prompt','observe_prompt') and result.get('message_confirmed') and outcome in ('uncertain', 'error'):
                    recipe['manual_archive_return_phase'] = phase
                    recipe['incomplete_response'] = detail
                    already = int(json.loads(cmd['payload']).get('already_counted', 0)) if cmd['kind']=='observe_prompt' else 0
                    generated += max(0, int(result.get('generated_count', 0))-already)
                    phase, state = 'final_archive', 'running'
                    detail = 'Yanıt tamamlanmadı; mevcut görseller arşivleniyor. Yeni prompt gönderilmeyecek.'
                elif outcome == 'error' and safe_retry and cmd['attempts'] < 3:
                    # A fresh command id is necessary: a completed extension journal entry
                    # intentionally never executes again, even when the server requests retry.
                    retry_id = self._command(db, account_id, run['id'], cmd['kind'], json.loads(cmd['payload']))
                    db.execute('UPDATE commands SET attempts=?,available=? WHERE id=?',
                               (cmd['attempts'] + 1, now + min(120, 5 * 2 ** cmd['attempts']), retry_id))
                    detail = 'Yeniden deneme bekliyor: ' + detail
                elif outcome == 'error' and cmd['kind'] == 'archive' and phase in ('archive', 'final_archive'):
                    warning = 'Arşiv eksik kaldı; indirme denemeleri tamamlandı: ' + detail
                    if phase == 'archive' and recipe.get('single_archive_recovery'):
                        state, detail = 'review', 'Eksik sohbet dosyaları tam taramada doğrulanamadı. ' + warning
                    elif phase == 'archive':
                        phase, state, detail = self._finish_batch(db, run, recipe, warning)
                    elif quota:
                        state, detail = 'quota', warning + ' Kullanım sınırı görüldü; sıradaki hesaba geçilebilir.'
                    else:
                        state, detail = 'review', warning
                else:
                    state = 'review'
                    if outcome in ('session_required', 'challenge'):
                        db.execute("UPDATE accounts SET state='session_required',detail=? WHERE id=?", (detail, account_id))
            else:
                if phase == 'baseline':
                    db.execute('DELETE FROM run_history_keys WHERE run_id=? AND kind=?', (run['id'],'baseline_keys'))
                    recipe.pop('baseline_keys_indexed',None)
                    recipe['baseline_keys'] = sorted(set(result.get('source_keys', [])))
                    self.compact_history(db,run['id'],recipe,'baseline_keys')
                    recipe['archive_keys'] = recipe['baseline_keys'].copy()
                    phase = 'open'
                elif phase == 'open':
                    phase = 'reference'
                elif phase == 'reference':
                    phase = 'prompt1'
                elif phase == 'prompt1':
                    already = int(json.loads(cmd['payload']).get('already_counted',0)) if cmd['kind']=='observe_prompt' else 0
                    added_setup = max(0, int(result.get('generated_count', 0))-already)
                    generated += added_setup
                    recipe['pending_setup_images'] = recipe.get('pending_setup_images',0)+added_setup
                    phase = 'prompt2'
                elif phase == 'prompt2':
                    already = int(json.loads(cmd['payload']).get('already_counted',0)) if cmd['kind']=='observe_prompt' else 0
                    added_setup = max(0, int(result.get('generated_count', 0))-already)
                    generated += added_setup
                    recipe['pending_setup_images'] = recipe.get('pending_setup_images',0)+added_setup
                    phase = 'prompt3'
                elif phase in ('prompt3', 'repeat'):
                    observed = max(0, int(result.get('generated_count', 0)))
                    already = int(json.loads(cmd['payload']).get('already_counted', 0)) if cmd['kind']=='observe_prompt' else 0
                    generated += max(0, observed-already)
                    recipe['last_observed'] = observed
                    phase = 'archive'
                    if result.get('requires_archive_verification'):
                        recipe['await_archive_target'] = True
                        recipe['batch_archive_started'] = now
                        recipe.pop('batch_review',None)
                    # Save produced images first, then hold a short/uncertain batch for review.
                    elif observed != recipe['batch_size']:
                        detail = f"{recipe['batch_size']} istendi, {observed} görsel gözlendi. Önce arşivlenecek; sonra kontrol beklenecek."
                        recipe['batch_review'] = detail
                elif phase == 'archive' and recipe.get('single_archive_recovery'):
                    final = recipe.get('single_verify_all', False)
                    expected = recipe['single_sequence'] if final else recipe['single_in_batch']
                    if self.verify_single_batch(db, run, expected, all_cycles=final):
                        phase, state, detail = self._finish_batch(db, run, recipe)
                    else:
                        state, detail = 'review', 'Tam tarama bitti. Serideki her sohbetin dosyası diskte doğrulanamadı.'
                elif phase == 'archive':
                    current_keys = set(result.get('source_keys', []))
                    previous_keys = set(recipe.get('archive_keys', []))
                    added = len(current_keys - previous_keys)
                    carried = recipe.get('single_archived_in_batch', 0)
                    actual_batch = carried + max(0, added-recipe.get('pending_setup_images',0))
                    awaiting = recipe.get('await_archive_target',False)
                    recipe['batch_archive_checks'] = recipe.get('batch_archive_checks', 0) + 1
                    shortage = actual_batch < recipe['batch_size'] or added + carried < recipe.get('last_observed', 0)
                    retry_batch = shortage and recipe['batch_archive_checks'] < 3 and now-recipe.get('batch_archive_started',now) < 600
                    if retry_batch:
                        detail = f"{recipe['batch_size']} görselden {actual_batch} dosya doğrulandı; yeni prompt gönderilmiyor."
                        retry_id = self._command(db,account_id,run['id'],'archive',{'run_id':run['id'],'chat_url':run['chat_url'],'cycle':run['cycle'],'full_scan':True,
                                                                               'exclude_keys':recipe.get('baseline_keys',[])})
                        db.execute('UPDATE commands SET available=? WHERE id=?',(now+3,retry_id))
                    else:
                        if awaiting:
                            generated += max(0, actual_batch-recipe.get('last_observed',0))
                            recipe['last_observed'] = actual_batch
                        recipe['archive_keys'] = sorted(current_keys)
                        warning = f"Seri eksik: hedef {recipe['batch_size']}, doğrulanan {actual_batch} dosya. Eksikler tamamlanmış sayılmadı." if shortage else ''
                        phase, state, detail = self._finish_batch(db, run, recipe, warning)
                elif phase == 'final_archive':
                    current_keys = set(result.get('source_keys', []))
                    if quota and recipe.get('single_in_batch'):
                        new_files = len(current_keys.difference(recipe.get('archive_keys', [])))
                        recipe['single_archived_in_batch'] = min(recipe['single_in_batch'],
                            recipe.get('single_archived_in_batch', 0) + new_files)
                    recipe['archive_keys'] = [] if 'legacy_cleanup_keys' in recipe else sorted(current_keys)
                    state, detail = ('quota', 'Kullanım sınırı görüldü; erişilebilen kütüphane arşivlendi.') if quota else ('review', 'Arşiv kontrolü tamamlandı. Üretim adımını kontrol edin.')
                    if not quota:
                        phase = recipe.pop('manual_archive_return_phase', 'repeat')
            if series_run and not self.media_cleanup and cmd['kind'] != 'cleanup_media' and state in ('completed','quota'):
                cleanup_keys = [row[0] for row in db.execute("""SELECT m.source_key FROM media m
                    JOIN run_history_keys h ON h.run_id=m.run_id AND h.source_key=m.source_key AND h.kind='series_seen'
                    WHERE m.run_id=? AND m.account_id=?""", (run['id'],account_id))]
                phase, state, detail = self.queue_cleanup(db, run, recipe, cleanup_keys, phase, state, detail)
            if (not series_run and (cmd['kind'] == 'archive' and outcome == 'ok' or cmd['kind'] == 'save_edit' and run['phase'] == 'single_save') and state in ('completed', 'quota')
                    and not (state == 'completed' and recipe.get('last_incomplete_batch', {}).get('cycle') == run['cycle'] + 1)):
                cleanup_keys = (self.history_keys(run['id'],recipe,'legacy_cleanup_keys') if 'legacy_cleanup_keys' in recipe else
                    set(recipe.get('archive_keys', [])) - self.history_keys(run['id'],recipe))
                cleanup_keys.update(row['output_key'] for row in db.execute(
                    'SELECT output_key FROM single_outputs WHERE run_id=? AND sha256 IS NOT NULL', (run['id'],)))
                cleanup_keys = sorted(cleanup_keys.intersection(row['source_key'] for row in db.execute(
                    'SELECT source_key FROM media WHERE account_id=? AND run_id=?', (account_id, run['id']))))
                phase, state, detail = self.queue_cleanup(db, run, recipe, cleanup_keys, phase, state, detail)
            if run['state'] == 'paused' and state in ('queued','running','quality'):
                state = 'paused'
            chat_url = str(result.get('chat_url') or run['chat_url'])[:2000]
            if series_run and run['phase'] != 'cleanup_media':
                chat_url = series_chat
            if run['phase'].startswith('single_'):
                chat_url = (result.get('chat_url') or run['chat_url']) if result.get('message_confirmed') else run['chat_url']
                if phase == 'single_open' or phase == 'single_reference' or not EDIT_CHAT.fullmatch(str(chat_url)):
                    chat_url = ''
            if (cmd['kind'] in ('observe_edit','save_edit','cleanup_media') or
                    (cmd['kind']=='send_edit' and outcome=='uncertain' and EDIT_CHAT.fullmatch(run['chat_url']))):
                chat_url = run['chat_url']
            db.execute('UPDATE runs SET recipe=?,state=?,phase=?,quota=?,generated=?,detail=?,chat_url=?,updated=? WHERE id=?',
                       (encode(recipe), state, phase, quota, generated, detail, chat_url, now, run['id']))
            pilot_quota_resume.record(self.store, db, account_id, cmd['kind'], outcome,
                                      {**result, 'detail': detail}, now)
            if series_run and outcome == 'quota' and recipe.get('account_order'):
                order = encode(recipe['account_order'])
                db.execute("""UPDATE runs SET state='account_wait',updated=?
                    WHERE state='queued' AND id!=? AND account_id IN (SELECT value FROM json_each(?))
                    AND json_extract(recipe,'$.mode')='same_chat' AND json_extract(recipe,'$.account_order')=json(?)
                    AND json_extract(recipe,'$.flow_id') IS ? AND phase!='cleanup_media'""",
                    (now, run['id'], order, order, recipe.get('flow_id')))
            if cmd['kind'] in ('send_edit', 'observe_edit'):
                wait_ms = result.get('provider_wait_ms')
                if outcome == 'quota' or (type(wait_ms) in (float, int) and 0 <= wait_ms <= 900_000):
                    self.profile_limit.observe(0 if outcome == 'quota' else wait_ms / 1000,
                                               blocked=outcome == 'quota',
                                               configured=self.store.setting('production_profiles', 1))
            db.execute('INSERT INTO events(created,account_id,run_id,kind,message) VALUES(?,?,?,?,?)',
                       (now, account_id, run['id'], outcome, detail or f"{cmd['kind']} doğrulandı"))
            return self.command_receipt(db,cmd)

    def control(self, run_id, action, observation=None):
        if action == 'retry_media_cleanup' and self.media_cleanup and not self.stopping:
            return self.media_cleanup.retry(run_id=run_id)
        with self.store.transaction() as db:
            if self.stopping and action != 'pause':
                raise ValueError('Uygulama güvenle kapanıyor.')
            row = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            if not row:
                raise ValueError('İş bulunamadı.')
            run_recipe = json.loads(row['recipe'])
            if (action in ('resume', 'reobserve', 'confirm_sent', 'confirm_not_sent')
                    and not series.enabled(run_recipe) and series.compatible(row, run_recipe)
                    and series.chat_id(row['chat_url']) and run_recipe.get('flow_id')):
                run_recipe['mode'] = series.MODE
                db.execute('UPDATE runs SET recipe=? WHERE id=?', (encode(run_recipe), run_id))
                if row['phase'] == 'archive':
                    db.execute("UPDATE commands SET state='cancelled' WHERE run_id=? AND kind='archive' AND state='pending'", (run_id,))
            if series.enabled(run_recipe) and action == 'restart_setup':
                raise ValueError('Seri üretim kayıtlı sohbetinde devam eder.')
            if action != 'pause':
                pilot_batch = run_recipe.get('batch_id') if run_recipe.get('mode') == 'background_edit' else None
                self.ensure_pilot_account_available(db, row['account_id'], pilot_batch)
            if run_recipe.get('mode') == 'background_edit':
                if not (action == 'pause' or action == 'resume' and row['state'] == 'paused'):
                    raise ValueError('Bu ürün için belirsiz işlemler tekrarlanamaz. Sonucu Arka Plan modunda inceleyin.')
            if row['phase'].startswith('single_') and row['state'] == 'review':
                if action == 'reobserve' and row['phase'] in ('single_send', 'single_observe'):
                    sent = db.execute("""SELECT result FROM commands WHERE run_id=? AND kind='send_edit'
                                         AND json_extract(payload,'$.image_sequence')=? ORDER BY created DESC LIMIT 1""",
                                      (run_id, run_recipe.get('single_sequence', 0) + 1)).fetchone()
                    evidence = json.loads(sent['result'] or '{}') if sent else {}
                    if not (row['chat_url'] and evidence.get('message_confirmed') and evidence.get('chat_url') == row['chat_url']):
                        raise ValueError('Mesajın gönderildiği sohbet doğrulanamadı. Yeniden gönderim yapılmadı.')
                    db.execute("UPDATE runs SET phase='single_observe',state='queued',updated=? WHERE id=?", (time.time(), run_id))
                    db.execute("UPDATE commands SET state='resolved' WHERE run_id=? AND kind IN ('send_edit','observe_edit') AND state='uncertain'", (run_id,))
                    return
                if action == 'resume' and row['phase'] == 'single_save':
                    db.execute("UPDATE runs SET state='queued',updated=? WHERE id=?", (time.time(), run_id))
                    db.execute("UPDATE commands SET state='resolved' WHERE run_id=? AND kind='save_edit' AND state='uncertain'", (run_id,))
                    return
                if action in ('resume','restart_setup') and row['phase'] != 'single_save':
                    if row['phase'] in ('single_send', 'single_observe'):
                        last = db.execute("""SELECT result FROM commands WHERE run_id=? AND kind='send_edit'
                                             AND json_extract(payload,'$.image_sequence')=? ORDER BY created DESC LIMIT 1""",
                                          (run_id, run_recipe.get('single_sequence', 0) + 1)).fetchone()
                        result = json.loads(last['result'] or '{}') if last else {}
                        if result.get('before_send') is not True or result.get('message_confirmed'):
                            raise ValueError('Belirsiz gönderim var. Yalnız mevcut yanıt kontrol edilebilir.')
                    db.execute("UPDATE runs SET phase='single_open',chat_url='',state='queued',updated=? WHERE id=?", (time.time(), run_id))
                    db.execute("UPDATE commands SET state='resolved' WHERE run_id=? AND kind IN ('open_chat','upload_reference','send_edit') AND state='uncertain'", (run_id,))
                    return
                raise ValueError('Bu görsel için yeniden gönderim yapılamaz. Mevcut yanıtı kontrol edin.')
            if row['phase'] == 'cleanup_media' and action not in ('pause','resume'):
                raise ValueError('Bu iş kayıtlı Medya temizliği adımında.')
            if action == 'pause' and row['state'] in ('running', 'queued', 'quality'):
                if self.media_cleanup:
                    db.execute("UPDATE media_cleanup_jobs SET paused=1 WHERE run_id=? AND deleted_at IS NULL",
                               (run_id,))
                state = 'paused'
            elif action == 'restart_setup' and row['state'] == 'review' and row['phase'] in ('open', 'reference', 'prompt1', 'prompt2') and not row['generated'] and not row['cycle']:
                if db.execute("SELECT id FROM commands WHERE run_id=? AND state='dispatched'", (run_id,)).fetchone():
                    raise ValueError('Etkin komut bitmeden kurulum yeniden başlatılamaz.')
                if db.execute("""SELECT 1 FROM commands WHERE run_id=? AND kind='send_prompt'
                                 AND (state='uncertain' OR json_extract(result,'$.outcome')='uncertain')
                                 AND COALESCE(json_extract(result,'$.before_send'),0)!=1 LIMIT 1""", (run_id,)).fetchone():
                    raise ValueError('Belirsiz gönderim var. Önce mevcut sohbeti kontrol edin.')
                db.execute("UPDATE commands SET state='cancelled' WHERE run_id=? AND state='pending'", (run_id,))
                db.execute("UPDATE commands SET state='resolved',result=? WHERE run_id=? AND (state='uncertain' OR (state='finished' AND json_extract(result,'$.outcome')='uncertain'))", (encode({'outcome': 'restart_setup', 'detail': 'Yeni sohbet kullanılacak; eski sohbet mesajı tekrar gönderilmez.'}), run_id))
                recipe = json.loads(row['recipe'])
                db.execute('DELETE FROM run_history_keys WHERE run_id=?', (run_id,))
                for key in ('archive_keys','baseline_keys','baseline_keys_indexed','legacy_cleanup_keys','legacy_cleanup_keys_indexed',
                            'last_observed','batch_review','manual_archive_return_phase'):
                    recipe.pop(key, None)
                db.execute("UPDATE runs SET phase='baseline',chat_url='',recipe=? WHERE id=?", (encode(recipe), run_id))
                state = 'queued'
            elif action == 'resume' and row['state'] in ('paused', 'review'):
                if self.media_cleanup and row['state'] == 'paused':
                    db.execute("UPDATE media_cleanup_jobs SET paused=0 WHERE run_id=? AND deleted_at IS NULL",
                               (run_id,))
                if row['phase'] in ('cleanup_media','edit_quality'):
                    state = 'quality' if row['phase'] == 'edit_quality' else 'queued'
                    run_recipe.pop('cleanup_retry_at', None)
                    db.execute("UPDATE runs SET state=?,recipe=?,updated=? WHERE id=?",
                               (state,encode(run_recipe),time.time(),run_id))
                    return
                # A confirmed product send is pinned to a read-only observation, including when paused.
                pinned_send = run_recipe.get('auto_observed_send','') if (run_recipe.get('mode') == 'background_edit'
                    and row['phase'] in ('edit_observe','edit_save') and row['state'] == 'paused') else ''
                uncertain = db.execute("""SELECT * FROM commands WHERE run_id=? AND id!=? AND
                    (state='uncertain' OR (state='finished' AND json_extract(result,'$.outcome')='uncertain')
                     OR (? AND kind IN ('send_prompt','observe_prompt') AND json_extract(result,'$.outcome')='quota'
                         AND COALESCE(json_extract(result,'$.before_send'),0)=0))
                    ORDER BY created DESC LIMIT 1""", (run_id,pinned_send,
                        series.enabled(run_recipe) and row['state']=='review' and bool(row['quota']))).fetchone()
                if uncertain:
                    raise ValueError('Belirsiz gönderim var. Önce sohbeti kontrol ederek gönderim sonucunu seçin.')
                state = 'queued'
            elif action == 'resume' and row['state'] == 'quota':
                account = db.execute('SELECT * FROM accounts WHERE id=?', (row['account_id'],)).fetchone()
                status = pilot_quota_resume.status(db, account, time.time())
                if account['state'] != 'ready' or status['quota_status'] != 'available' or not status['session_fresh']:
                    raise ValueError('Aynı sohbetten devam etmek için hesabın oturumu ve görsel kotası doğrulanmalı.')
                recipe = json.loads(row['recipe'])
                phase = recipe.pop('quota_phase', 'repeat' if row['cycle'] else 'open')
                db.execute('UPDATE runs SET recipe=?,phase=?,quota=0 WHERE id=?', (encode(recipe), phase, run_id))
                state = 'queued'
            elif action == 'reobserve' and row['state'] == 'review':
                cmd = db.execute("SELECT * FROM commands WHERE run_id=? AND kind IN ('send_prompt','observe_prompt') ORDER BY created DESC LIMIT 1", (run_id,)).fetchone()
                previous = json.loads(cmd['result'] or '{}') if cmd else {}
                observed_quota = (series.enabled(run_recipe) and row['quota'] and previous.get('outcome')=='quota'
                                  and not previous.get('before_send') and not confirmed_quota_reply(previous))
                if not cmd or (cmd['state'] != 'uncertain' and previous.get('outcome') != 'uncertain' and not observed_quota):
                    raise ValueError('Yeniden kontrol edilecek belirsiz mesaj bulunamadı.')
                payload = json.loads(cmd['payload'])
                already = max(int(payload.get('already_counted',0)),int(previous.get('generated_count',0)) if previous.get('message_confirmed') else 0)
                payload.update({'chat_url':previous.get('chat_url') or row['chat_url'],'already_counted':already})
                if observation and observation.get('message_id'):
                    payload['target_message_id'] = str(observation['message_id'])[:500]
                if previous.get('target_message_id'):
                    payload.setdefault('target_message_id', previous['target_message_id'])
                if series.enabled(run_recipe):
                    if not series.chat_id(payload['chat_url']) or not payload.get('target_message_id'):
                        raise ValueError('Bu gönderimin tam sohbeti ve mesajı doğrulanamadı. Yeni mesaj gönderilmedi.')
                    payload['mode'] = series.MODE
                db.execute("UPDATE commands SET state='resolved',result=? WHERE id=?", (encode({**previous,'outcome':'reobserve'}),cmd['id']))
                self._command(db,row['account_id'],run_id,'observe_prompt',payload)
                state = 'queued'
            elif action in ('confirm_sent', 'confirm_not_sent') and row['state'] == 'review':
                cmd = db.execute("SELECT * FROM commands WHERE run_id=? AND kind='send_prompt' ORDER BY created DESC LIMIT 1", (run_id,)).fetchone()
                if not cmd or (cmd['state'] != 'uncertain' and json.loads(cmd['result'] or '{}').get('outcome') != 'uncertain'):
                    raise ValueError('Belirsiz prompt komutu bulunamadı.')
                db.execute("UPDATE commands SET state='resolved',result=? WHERE id=?", (encode({'outcome': action}), cmd['id']))
                if action == 'confirm_sent':
                    if series.enabled(run_recipe):
                        raise ValueError('Seri üretimde görselleri belirlemek için mevcut yanıtı kontrol edin.')
                    if observation is not None:
                        chat_url = str(observation.get('chat_url', ''))
                        observed = int(observation.get('generated_count', 0))
                        if not re.fullmatch(r'https://(?:www\.)?meta\.ai/(?:prompt|chat)/[A-Za-z0-9_-]+/?', chat_url) or not 0 <= observed <= 1000:
                            raise ValueError('Doğrulanan sohbet ve görsel adedi geçersiz.')
                        previous = json.loads(cmd['result'] or '{}')
                        already_counted = max(0, int(previous.get('generated_count', 0))) if previous.get('message_confirmed') else 0
                        db.execute('UPDATE runs SET chat_url=?,generated=MAX(0,generated+?) WHERE id=?', (chat_url, observed-already_counted, run_id))
                    next_phase = {'prompt1': 'prompt2', 'prompt2': 'prompt3', 'prompt3': 'archive', 'repeat': 'archive'}.get(row['phase'])
                    if not next_phase:
                        raise ValueError('Bu adım gönderim onayı beklemiyor.')
                    if row['phase'] in ('prompt3', 'repeat'):
                        recipe = json.loads(row['recipe'])
                        recipe['batch_review'] = 'Gönderim kullanıcı tarafından doğrulandı; görsel adedi otomatik doğrulanamadı.'
                        db.execute('UPDATE runs SET recipe=? WHERE id=?', (encode(recipe), run_id))
                    db.execute('UPDATE runs SET phase=? WHERE id=?', (next_phase, run_id))
                state = 'queued'
            elif action == 'archive_only' and series.enabled(run_recipe):
                cleanup_wait = self.media_cleanup and self.media_cleanup.pending(db,row['account_id'])
                if ((row['state'] in ('queued', 'running') and not cleanup_wait) or row['phase'] == 'series_archive'
                        or db.execute("SELECT id FROM commands WHERE run_id=? AND state='dispatched'", (run_id,)).fetchone()):
                    raise ValueError('Serinin etkin adımı bitmeden eksik arşiv yeniden denenemez.')
                missing = [item['source_key'] for item in db.execute(
                    "SELECT source_key FROM run_history_keys WHERE run_id=? AND kind='series_missing' LIMIT 1000", (run_id,))]
                if not missing:
                    raise ValueError('Yeniden indirilecek eksik seri görseli bulunamadı.')
                run_recipe['series_retry_only'] = {'state': row['state'], 'phase': row['phase']}
                series.wait_for_archive(run_recipe, missing, row['phase'])
                db.execute("UPDATE runs SET phase='series_archive',recipe=? WHERE id=?", (encode(run_recipe), run_id))
                state = 'queued'
            elif action == 'archive_only':
                if db.execute("SELECT id FROM commands WHERE run_id=? AND state='dispatched'", (run_id,)).fetchone():
                    raise ValueError('Etkin komut bitmeden arşiv adımı değiştirilemez.')
                db.execute("UPDATE commands SET state='cancelled' WHERE run_id=? AND state='pending'", (run_id,))
                recipe = json.loads(row['recipe'])
                recipe['manual_archive_return_phase'] = row['phase']
                db.execute('UPDATE runs SET recipe=? WHERE id=?', (encode(recipe), run_id))
                db.execute("UPDATE runs SET phase='final_archive' WHERE id=?", (run_id,))
                state = 'queued'
            else:
                raise ValueError('Bu durum için işlem uygun değil.')
            db.execute('UPDATE runs SET state=?,detail=?,updated=? WHERE id=?',
                       (state, 'Kullanıcı işlemi: ' + action, time.time(), run_id))
