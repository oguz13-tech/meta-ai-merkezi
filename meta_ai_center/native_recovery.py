"""Inspect and reconcile completed native downloads without producing a new image."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import struct

from .native_download import native_artifact
from .archive import file_hash, Archive
from .engine import Engine
from .store import Store


def journals(profile):
    directory = profile/'Default'/'Local Extension Settings'/'fgmdflecjhjhcbncgcplajkoghdmelch'
    for path in directory.glob('*.log'):
        data = path.read_bytes()
        parts = []
        for block in range(0,len(data),32768):
            pos = block
            boundary = min(block+32768,len(data))
            while pos+7 <= boundary:
                length,kind = struct.unpack_from('<HB',data,pos+4)
                pos += 7
                if kind not in (1,2,3,4) or pos+length > boundary: break
                entry = data[pos:pos+length]
                pos += length
                if kind in (1,2): parts = []
                parts.append(entry)
                if kind not in (1,4): continue
                # The write batch stores one Chrome local-storage key/value as
                # a length-prefixed UTF-8 JSON value. Decode only this key.
                batch = b''.join(parts)
                key = b'\x01\x13meta_center_command'
                if batch[12:12+len(key)] != key: continue
                offset = 12+len(key)
                size = 0
                for shift in range(0,35,7):
                    if offset >= len(batch): break
                    byte = batch[offset]
                    size |= (byte&127)<<shift
                    offset += 1
                    if byte < 128: break
                try: value = json.loads(batch[offset:offset+size])
                except (ValueError,UnicodeDecodeError): continue
                if value and value.get('nativeEdit'): yield value


def collect(data, roots, batch_id=None, cells=()):
    jobs = []
    with closing(sqlite3.connect((data/'center.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory = sqlite3.Row
        query = """SELECT i.id AS item,i.batch_id,i.sku,i.cell,i.run_id,i.reference_id,r.chat_url,
             c.id AS command,c.account_id,c.payload,c.created,c.updated,s.value AS reference
             FROM pilot_items i JOIN runs r ON r.id=i.run_id JOIN commands c ON c.run_id=r.id
             JOIN settings s ON s.key='reference_'||i.reference_id
             WHERE c.kind='save_edit' AND c.state='finished' AND json_extract(c.result,'$.outcome')='error'
             AND r.phase='edit_save' AND r.state='review'"""
        parameters=[]
        if batch_id:
            query += ' AND i.batch_id=?'
            parameters.append(batch_id)
        if cells:
            query += ' AND i.cell IN (SELECT value FROM json_each(?))'
            parameters.append(json.dumps(list(cells)))
        jobs = list(db.execute(query+' ORDER BY c.created',parameters))
    receipts = {}
    for account in {row['account_id'] for row in jobs}:
        profile = data/'profiles'/account
        for j in journals(profile):
            if j.get('kind')=='save_edit' and j.get('state')=='started' and j['nativeEdit'].get('account')==account:
                receipts.setdefault(j['id'],set()).add(json.dumps([j['payload'],j['nativeEdit']],sort_keys=True))
    results=[]
    for row in jobs:
        item = {key:row[key] for key in ('item','batch_id','sku','cell','run_id','reference_id','command','chat_url')}
        try:
            saved=receipts.get(row['command'],set())
            if len(saved)!=1: raise ValueError('Tekil eklenti tıklama kaydı bulunamadı.')
            payload,ticket=json.loads(next(iter(saved)))
            if (payload!=json.loads(row['payload']) or payload['chat_url']!=row['chat_url'] or ticket.get('unavailable') or
                    payload['run_id']!=row['run_id'] or payload['reference_id']!=row['reference_id'] or
                    not re.fullmatch('[0-9a-f]{64}',ticket.get('sha256',''))):
                raise ValueError('Beklenen sohbet, komut ve tıklama kaydı eşleşmedi.')
            started=ticket['started']
            if not row['created']-1<=started/1000<=row['updated']: raise ValueError('Tıklama zamanı komut dışında.')
            reference=Path(json.loads(row['reference'])['path'])
            if file_hash(reference)!=row['reference_id']: raise ValueError('Kaynak özeti değişti.')
            found=native_artifact(data/'profiles'/row['account_id'],row['chat_url'],started,roots,reference)
            item.update(found,click_ms=started,source_path=str(reference),preview_sha256=ticket['sha256'],
                        target_message_id=payload['target_message_id'],output_key=payload['output_key'],matched=True)
        except (OSError,ValueError,sqlite3.Error) as error:
            item.update(matched=False,reason=str(error))
        results.append(item)
    # No physical download can satisfy two different products.
    owners=Counter(row['filename'] for row in results if row.get('matched'))
    for row in results:
        if row.get('matched') and owners[row['filename']]!=1:
            row.update(matched=False,reason='Dosyaya birden fazla ürün bağlı.')
    return results


def reconcile(store, data, archive, batch, cells, *, apply=False):
    if not batch or not cells or len(set(cells))!=len(cells):
        raise ValueError('Tek bir kayıtlı liste ve benzersiz Excel hücreleri gerekli.')
    rows=collect(data,archive.download_roots,batch,set(cells))
    if (len(rows)!=len(cells) or {r['cell'] for r in rows}!=set(cells) or not all(r['matched'] for r in rows)
            or len({r['sha256'] for r in rows})!=len(rows)):
        raise ValueError('Seçilen her satır için benzersiz ve doğrulanmış bir makbuz gerekli.')
    if not apply: return rows
    engine=Engine(store)
    engine.archive=archive
    with store.transaction() as db:
        if (db.execute("SELECT 1 FROM runs WHERE state IN ('running','queued') LIMIT 1").fetchone() or
                db.execute("""SELECT 1 FROM commands c WHERE c.state IN ('pending','dispatched') AND
                    (c.account_id IN (SELECT r.account_id FROM runs r JOIN pilot_items i ON i.run_id=r.id
                       WHERE i.batch_id=? AND i.cell IN (SELECT value FROM json_each(?))) OR
                     EXISTS (SELECT 1 FROM enrollment e JOIN settings s ON s.key='enrollment_'||e.id
                       WHERE e.state='running' AND json_extract(s.value,'$.current.command_id')=c.id))
                    LIMIT 1""",(batch,json.dumps(list(cells)))).fetchone() or
                db.execute("SELECT 1 FROM pilot_batches WHERE status='preparing' LIMIT 1").fetchone()):
            raise ValueError('Üretim veya komut çalışırken dosya uzlaştırılamaz.')
        for row in rows:
            old=db.execute("""SELECT c.payload,c.account_id,r.recipe FROM commands c JOIN runs r ON r.id=c.run_id
                JOIN pilot_items i ON i.run_id=r.id AND i.id=? AND i.batch_id=? AND i.cell=?
                WHERE c.id=? AND c.run_id=? AND r.account_id=c.account_id AND c.kind='save_edit'
                AND c.state='finished' AND json_extract(c.result,'$.outcome')='error'
                AND i.status='submitted' AND i.reference_id=? AND r.state='review' AND r.phase='edit_save' AND r.chat_url=?
                AND NOT EXISTS(SELECT 1 FROM commands next WHERE next.run_id=r.id AND next.rowid>c.rowid)
                AND NOT EXISTS(SELECT 1 FROM runs other WHERE other.account_id=r.account_id AND other.chat_url=r.chat_url AND other.id!=r.id)
                AND NOT EXISTS(SELECT 1 FROM media elsewhere WHERE elsewhere.sha256=? AND elsewhere.run_id!=r.id)""",
                (row['item'],batch,row['cell'],row['command'],row['run_id'],row['reference_id'],row['chat_url'],row['sha256'])).fetchone()
            if not old:
                raise ValueError('Satır, iş veya önceki komut değişti. Dosya işlenmedi.')
            payload,recipe=json.loads(old['payload']),json.loads(old['recipe'])
            if (recipe.get('mode')!='background_edit' or recipe.get('item_id')!=row['item'] or recipe.get('batch_id')!=batch
                    or any(recipe.get(k)!=row[k] or payload.get(k)!=row[k] for k in ('reference_id','target_message_id','output_key'))):
                raise ValueError('Ürün, referans ve sohbet makbuzu aynı işe ait olmalı.')
            account,run=old['account_id'],row['run_id']
            if file_hash(Path(row['source_path']))!=row['reference_id'] or file_hash(Path(row['filename']))!=row['sha256']:
                raise ValueError('Kaynak veya indirilen dosya doğrulamadan sonra değişti.')
            payload.update(recovered_from=row['command'],native_download_id=row['download_id'])
            command=engine._command(db,account,run,'save_edit',payload)
            db.execute("UPDATE runs SET state='paused' WHERE id=?",(run,))
            db.execute("UPDATE commands SET state='dispatched' WHERE id=?",(command,))
            archive.commit(account,'edit:'+run,row['filename'],row['sha256'],run,edit_command_id=command)
            result={k:row[k] for k in ('sha256','output_key','click_ms','download_id','chat_url','preview_sha256')}
            result.update(outcome='ok',method='chat_button_recovered',recovered_from=row['command'])
            engine.acknowledge(account,command,result)
            final=db.execute("SELECT state,recipe FROM runs WHERE id=?",(run,)).fetchone()
            verified = json.loads(final['recipe'])
            if final['state']=='review' and verified.get('rejected_sha256')==row['sha256']:
                row['quality_rejection'] = verified['quality_reason']
            elif final['state']!='completed' or verified.get('result_sha256')!=row['sha256']:
                raise ValueError('Kurtarılan görsel normal arşiv ve ürün kontrollerinden geçemedi.')
            row['receipt_command']=command
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('data',type=Path);p.add_argument('batch');p.add_argument('cells',nargs='+')
    p.add_argument('--apply',action='store_true')
    args=p.parse_args()
    data=args.data.resolve(strict=True)
    if args.apply:
        from .maintenance_backup import create_backup
        create_backup(data/'center.sqlite3', reason='before-recovery')
    store=Store(data/'center.sqlite3',existing=True)
    try:
        downloads=Path(store.setting('download_root',str(Path.home()/'Downloads')))
        archive=Archive(store,Path(store.setting('archive_root',str(downloads/'MetaAI_Arsiv'))),[downloads])
        print(json.dumps(reconcile(store,data,archive,args.batch,args.cells,apply=args.apply),ensure_ascii=False))
    finally: store.db.close()
