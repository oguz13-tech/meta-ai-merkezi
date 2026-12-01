"""Synthetic classic command journal and archive receipt benchmark; no browser or external service."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meta_ai_center.archive import Archive
from meta_ai_center.engine import Engine
from meta_ai_center.store import Store


def measure(total, existing=0):
    if total < 20 or total % 20:
        raise ValueError('A multiple of 20 images is required.')
    with TemporaryDirectory(prefix='meta_single_fixture_') as directory:
        root = Path(directory)
        store = Store(root / 'fixture.sqlite3')
        try:
            engine = Engine(store)
            archive = engine.archive = Archive(store, root/'archive', [root])
            src = root/'fixture.png'
            Image.new('RGB',(32,48),'navy').save(src)
            sha = hashlib.sha256(src.read_bytes()).hexdigest()
            account = store.add_account('Local fixture')
            store.pair(store.pairing(account))
            commands = Counter()
            checked = Counter()
            lookup = archive._category_file

            def counted_lookup(file_sha,folder):
                checked['physical_file_lookups'] += 1
                return lookup(file_sha,folder)

            archive._category_file = counted_lookup
            start = time.perf_counter()
            # Nested savepoints still exercise atomic command changes; this measures
            # command counts and receipt discovery, not per-commit fsync latency.
            with store.transaction() as db:
                db.execute("UPDATE accounts SET state='ready' WHERE id=?",(account,))
                run = engine.start({'reference_id':'fixture-ref','prompts':['one','two','three','four'],
                                    'batch_size':20,'max_cycles':total//20},[account])[0]
                archive.commit(account,'fixture-seed',src,sha,run)
                while True:
                    command = engine.poll(account)
                    if not command:
                        break
                    kind, payload = command['kind'], command['payload']
                    commands[kind] += 1
                    result = {'outcome':'ok'}
                    if kind == 'archive':
                        if not payload['baseline']:
                            checked['intermediate_full_gallery_scans'] += 1
                            raise AssertionError('Healthy batches must not enumerate the gallery.')
                        result.update(scan_reason='end-observed',source_keys=['preexisting-'+str(i) for i in range(existing)],empty_confirmed=not existing)
                    elif kind == 'open_chat':
                        assert not payload['chat_url']
                        result['empty_chat'] = True
                    elif kind == 'upload_reference':
                        result['attached_sha256'] = 'fixture-ref'
                    elif kind == 'send_edit':
                        key = 'candidate-' + str(payload['image_sequence'])
                        result.update(chat_url='https://www.meta.ai/chat/'+key,target_message_id='message-'+key,
                                      output_key=key, message_confirmed=True,response_complete=True)
                    elif kind == 'save_edit':
                        key = payload['output_key']
                        # Distinct reply keys intentionally share one physical file.
                        archive.alias(account,key,sha,run)
                        result.update(sha256=sha,output_key=key)
                    elif kind == 'cleanup_media':
                        checked['cleanup_keys'] += len(payload['source_keys'])
                        result.update(cleanup_complete=True,removed_keys=[],absent_keys=payload['source_keys'])
                    else:
                        raise AssertionError(kind)
                    engine.acknowledge(account,command['id'],result)
            final = store.one('SELECT state,generated,cycle FROM runs WHERE id=?',(run,))
            assert final == {'state':'completed','generated':total,'cycle':total//20}
            unique = store.one('SELECT COUNT(*) AS n FROM single_outputs WHERE sha256=?',(sha,))['n']
            assert unique == total and commands['open_chat'] == total and commands['archive'] == 1
            metadata = store.one('SELECT length(recipe) AS size FROM runs WHERE id=?',(run,))['size']
            return {'synthetic_keys':unique,'baseline_keys':existing,'final_recipe_chars':metadata,
                    'physical_fixture_files':1,'commands':dict(commands),
                    'intermediate_full_gallery_scans':checked['intermediate_full_gallery_scans'],
                    'physical_lookups':checked['physical_file_lookups'],'final_cleanup_keys':checked['cleanup_keys'],
                    'elapsed_fixture_seconds':round(time.perf_counter()-start,3)}
        finally:
            store.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--images',type=int,default=15000)
    parser.add_argument('--existing',type=int,default=0)
    args = parser.parse_args()
    print(json.dumps(measure(args.images,args.existing),indent=2))

