from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from meta_ai_center.archive import Archive
from meta_ai_center.engine import Engine
from meta_ai_center.grabmail import GrabMail
from meta_ai_center.mailbox import MailError, verification_code
from meta_ai_center.server import make_server
from meta_ai_center.store import Store


@pytest.fixture
def setup_center(tmp_path):
    store = Store(tmp_path / 'center.sqlite3')
    account = store.add_account('Hesap 001', 'test@grabmail.io')
    paired = store.pair(store.pairing(account))
    engine = Engine(store)
    archive = Archive(store, tmp_path / 'archive', [tmp_path])
    engine.archive = archive
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    yield store, engine, archive, account, paired['token']
    store.close()


def recipe(cycles=1):
    return {'reference_id': 'reference', 'prompts': ['ilk', 'ikinci', 'üçüncü', '20 daha'], 'batch_size': 20, 'max_cycles': cycles}


def image(tmp_path, name='source.png', color='red'):
    path = tmp_path / name
    Image.new('RGB', (256, 320), color).save(path)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def result(**kwargs):
    return {'outcome': 'ok', 'message_confirmed': True, 'response_complete': True, 'chat_url': 'https://www.meta.ai/chat/test', **kwargs}


def baseline(engine, account):
    command = engine.poll(account)
    assert command['kind'] == 'archive'
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=[], empty_confirmed=True))


def legacy_inflight(engine, account, run, phase='prompt3', setup_images=0):
    # A database created by the old version can contain a dispatched multi-image prompt.
    baseline(engine, account)
    with engine.store.transaction() as db:
        row = db.execute('SELECT recipe FROM runs WHERE id=?', (run,)).fetchone()
        saved = json.loads(row['recipe'])
        saved['pending_setup_images'] = setup_images
        db.execute('UPDATE runs SET phase=?,recipe=?,generated=? WHERE id=?', (phase, json.dumps(saved), setup_images, run))
        index = {'prompt1':0, 'prompt3':2}[phase]
        payload = {'run_id': run, 'text': saved['prompts'][index], 'produces_images': index==2, 'expected': saved['batch_size'] if index==2 else 0}
        old = engine._command(db, account, run, 'send_prompt', payload)
        db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (old,))


def test_pair_code_single_use_expiry_and_wrong_token(setup_center):
    store, _, _, account, token = setup_center
    assert store.authenticated(token)['id'] == account
    assert store.authenticated('incorrect') is None
    code = store.pairing(account)
    store.pair(code)
    with pytest.raises(ValueError):
        store.pair(code)


def test_only_explicit_app_pairing_grants_managed_profile_scope(setup_center):
    store, _, _, account, _ = setup_center
    assert store.pair(store.pairing(account))['managed'] is False
    assert store.setting('profile_managed_' + account) is False
    assert store.pair(store.pairing(account, managed=True))['managed'] is True
    assert store.setting('profile_managed_' + account) is True
    code = store.pairing(account)
    with store.transaction() as db:
        db.execute('UPDATE accounts SET pair_until=0 WHERE id=?', (account,))
    with pytest.raises(ValueError):
        store.pair(code)


def test_same_command_is_reissued_not_new_prompt(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    command = engine.poll(account)
    assert engine.poll(account)['id'] == command['id']
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    assert store.one('SELECT state FROM runs WHERE id=?', (run,))['state'] == 'running'


def test_expired_dispatched_command_never_replays(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    command = engine.poll(account)
    with store.transaction() as db:
        db.execute('UPDATE commands SET updated=? WHERE id=?', (time.time()-1900, command['id']))
    assert engine.poll(account) is None
    assert engine.recover_offline() == 1
    assert store.one('SELECT state FROM runs WHERE id=?', (run,))['state'] == 'review'
    assert store.all('SELECT id,state FROM commands WHERE run_id=?', (run,)) == [
        {'id': command['id'], 'state': 'uncertain'}]


def test_disconnected_browser_does_not_block_next_account(setup_center):
    store, engine, _, account, _ = setup_center
    other = store.add_account('Hesap 002')
    store.pair(store.pairing(other))
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (other,))
    engine.start(recipe(), [account, other])
    command = engine.poll(account)
    assert engine.poll(other) is None
    with store.transaction() as db:
        db.execute('UPDATE commands SET updated=? WHERE id=?', (time.time()-200, command['id']))
    assert engine.recover_offline() == 1
    assert engine.poll(other)['kind'] == 'archive'


def test_archive_identical_bytes_across_accounts_and_deleted_file(setup_center, tmp_path):
    store, _, archive, account, _ = setup_center
    path, sha = image(tmp_path)
    first = archive.commit(account, 'asset-a', str(path), sha)
    second_account = store.add_account('Hesap 002')
    second = archive.commit(second_account, 'asset-b', str(path), sha)
    assert second['duplicate'] is True
    assert first['path'] == second['path']
    assert archive.sources(second_account, ['asset-b'])
    Path(first['path']).unlink()
    assert not archive.sources(account, ['asset-a'])
    recovered = archive.commit(account, 'asset-a', str(path), sha)
    assert Path(recovered['path']).is_file()


def test_download_receipt_survives_rename_move_and_restart(setup_center, tmp_path):
    store, _, archive, account, _ = setup_center
    path, sha = image(tmp_path)
    saved = archive.commit(account, 'asset-a', str(path), sha)
    moved = tmp_path / 'moved' / 'renamed.png'
    moved.parent.mkdir()
    Path(saved['path']).rename(moved)
    restarted = Archive(store, archive.root, [tmp_path])
    assert not restarted.valid(sha)
    assert not restarted.sources(account, ['asset-a'])  # Production acceptance still needs a physical archive.
    assert restarted.sources(account, ['asset-a'], history=True)['asset-a']['sha256'] == sha
    assert restarted.receipt(sha)['downloaded'] is True
    assert restarted.receipt('0' * 64) is None
    other = store.add_account('Other')
    assert not restarted.sources(other, ['asset-a'], history=True)


def test_archive_groups_new_images_by_flow_across_accounts_and_sessions(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    flow_id = store.save_flow('Botanik Yapraklar', recipe())
    flow_recipe = {**recipe(), 'flow_id': flow_id, 'flow_name': 'Eski adı'}
    run = engine.start(flow_recipe, [account])[0]
    path, sha = image(tmp_path)
    first = archive.commit(account, 'asset-a', path, sha, run)
    other = store.add_account('Hesap 002')
    store.pair(store.pairing(other))
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (other,))
    other_run = engine.start(flow_recipe, [other])[0]
    path, sha = image(tmp_path, 'other.png', 'blue')
    second = archive.commit(other, 'asset-b', path, sha, other_run)
    assert Path(first['path']).parent == archive.root / 'Botanik Yapraklar'
    assert Path(second['path']).parent == Path(first['path']).parent
    with Image.open(second['path']) as saved:
        assert saved.getpixel((0, 0)) == (0, 0, 255)


@pytest.mark.parametrize('flow_name,folder', [
    ('Manzara', 'Manzara'), ('../Deniz:Gece', '_Deniz_Gece'),
    ('CON', 'Hesap_CON'), ('', 'Akışsız'),
])
def test_archive_uses_snapshot_name_safely_without_saved_flow(setup_center, tmp_path, flow_name, folder):
    _, engine, archive, account, _ = setup_center
    run = engine.start({**recipe(), 'flow_name': flow_name}, [account])[0]
    path, sha = image(tmp_path)
    saved = archive.commit(account, 'asset', path, sha, run)
    assert Path(saved['path']).parent == archive.root / folder
    assert archive.valid(sha, force=True)


def test_archive_without_flow_uses_unassigned_folder(setup_center, tmp_path):
    _, _, archive, account, _ = setup_center
    path, sha = image(tmp_path)
    saved = archive.commit(account, 'asset', path, sha)
    assert Path(saved['path']).parent == archive.root / 'Akışsız'


def test_archive_rejects_fake_png_wrong_hash_and_outside_root(setup_center, tmp_path):
    _, _, archive, account, _ = setup_center
    fake = tmp_path / 'bad.png'
    fake.write_text('<html>not image</html>')
    with pytest.raises(OSError):
        archive.commit(account, 'bad', str(fake), 'a'*64)
    path, _ = image(tmp_path)
    with pytest.raises(ValueError, match='eşleşmiyor'):
        archive.commit(account, 'bad', str(path), 'a'*64)
    archive.download_roots = [(tmp_path / 'other').resolve()]
    with pytest.raises(ValueError, match='dışında'):
        archive.commit(account, 'bad', str(path), 'a'*64)


def begin_single(engine, account, sequence):
    opened = engine.poll(account)
    assert opened['kind'] == 'open_chat'
    assert opened['payload']['chat_url'] == '' and opened['payload']['image_sequence'] == sequence
    engine.acknowledge(account, opened['id'], {'outcome':'ok', 'empty_chat':True})
    attach = engine.poll(account)
    assert attach['kind'] == 'upload_reference' and attach['payload']['image_sequence'] == sequence
    engine.acknowledge(account, attach['id'], {'outcome':'ok', 'attached_sha256':'reference'})
    send = engine.poll(account)
    assert send['kind'] == 'send_edit' and send['payload']['expected'] == 1
    assert send['payload']['image_sequence'] == sequence and send['payload']['text'] == attach['payload']['first_prompt']
    return send


def single_reply(room, **changes):
    return result(chat_url='https://www.meta.ai/chat/' + room, target_message_id='message', output_key=room, **changes)


def save_single(engine, account, run, tmp_path, name, color):
    command = engine.poll(account)
    assert command['kind'] == 'save_edit' and command['payload']['output_key'] == name
    assert command['payload']['chat_url'] == 'https://www.meta.ai/chat/' + name
    path, sha = image(tmp_path, name + '.png', color)
    engine.archive.commit(account, name, path, sha, run, edit_command_id=command['id'])
    engine.acknowledge(account, command['id'], {'outcome':'ok', 'sha256':sha, 'output_key':name})


def test_new_flow_verifies_every_archive_file_without_rescanning_gallery(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start({**recipe(cycles=2),'batch_size':2}, [account])[0]
    baseline(engine, account)
    keys = []
    for sequence in (1,2):
        send = begin_single(engine, account, sequence)
        assert all(text in send['payload']['text'] for text in ('ilk','ikinci','üçüncü'))
        assert '20 daha' not in send['payload']['text']
        key = 'art' + str(sequence)
        response = single_reply(key)
        engine.acknowledge(account, send['id'], response)
        assert engine.acknowledge(account, send['id'], response)['replayed']
        save_single(engine, account, run, tmp_path, key, ('red','blue')[sequence-1])
    assert len(store.all("SELECT 1 FROM commands WHERE run_id=? AND kind='archive'", (run,))) == 1
    send = begin_single(engine, account, 3)
    assert '20 daha' in send['payload']['text']
    engine.acknowledge(account, send['id'], single_reply('art1'))
    row = store.one('SELECT state,generated,cycle FROM runs WHERE id=?', (run,))
    assert row == {'state':'review','generated':2,'cycle':1}
    assert engine.poll(account) is None
    with pytest.raises(ValueError):
        engine.control(run, 'resume')


def test_confirmed_single_recovers_read_only_after_restart_and_uncertain_send_stops(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start({**recipe(),'batch_size':2}, [account])[0]
    baseline(engine, account)
    send = begin_single(engine, account, 1)
    engine.acknowledge(account, send['id'], single_reply('fixed',outcome='uncertain'))
    engine = Engine(store)
    engine.archive = archive
    engine.control(run, 'reobserve')
    command = engine.poll(account)
    assert command['kind'] == 'observe_edit'
    assert command['payload']['chat_url'] == 'https://www.meta.ai/chat/fixed' and command['payload']['text'] == send['payload']['text']
    engine.acknowledge(account, command['id'], single_reply('fixed'))
    save_single(engine, account, run, tmp_path, 'fixed', 'cyan')
    send = begin_single(engine, account, 2)
    engine.acknowledge(account, send['id'], {'outcome':'uncertain'})
    for action in ('resume','restart_setup','confirm_not_sent','reobserve','archive_only'):
        with pytest.raises(ValueError):
            engine.control(run, action)
    assert engine.poll(account) is None
    assert len(store.all("SELECT id FROM commands WHERE run_id=? AND kind='send_edit'", (run,))) == 2


def test_quota_mid_single_series_preserves_verified_files_and_next_room(setup_center,tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start({**recipe(), 'batch_size':2}, [account])[0]
    baseline(engine, account)
    sent = begin_single(engine, account, 1)
    engine.acknowledge(account, sent['id'], single_reply('first'))
    save_single(engine, account, run, tmp_path, 'first','purple')
    opened = engine.poll(account)
    engine.acknowledge(account, opened['id'], {'outcome':'quota'})
    def archive_one(name,color):
        path, sha = image(tmp_path, name + '.png', color)
        archive.commit(account, name, path, sha, run)
        archive_command = engine.poll(account)
        engine.acknowledge(account, archive_command['id'], result(scan_reason='end-observed',source_keys=[name]))
        cleanup = engine.poll(account)
        assert cleanup['kind'] == 'cleanup_media'
        engine.acknowledge(account, cleanup['id'], result(cleanup_complete=True,removed_keys=[name],absent_keys=[]))
    archive_one('first', 'purple')
    check = engine.queue_check(account)
    assert engine.poll(account)['id'] == check
    engine.acknowledge(account, check, {'outcome':'ok', 'session_confirmed':True})
    with pytest.raises(ValueError, match='görsel kotası doğrulanmalı'):
        engine.control(run,'resume')
    check = engine.queue_check(account)
    assert engine.poll(account)['id'] == check
    engine.acknowledge(account, check, {'outcome':'ok', 'session_confirmed':True, 'quota_status':'available'})
    engine.control(run,'resume')
    sent = begin_single(engine, account, 2)
    engine.acknowledge(account, sent['id'], single_reply('second'))
    save_single(engine, account, run, tmp_path, 'second','orange')
    cleanup = engine.poll(account)
    assert cleanup['kind'] == 'cleanup_media' and cleanup['payload']['source_keys'] == ['second']
    engine.acknowledge(account, cleanup['id'],result(cleanup_complete=True,removed_keys=['second'],absent_keys=[]))
    assert store.one('SELECT generated,cycle,state FROM runs WHERE id=?',(run,)) == {'generated':2,'cycle':1,'state':'completed'}


@pytest.mark.parametrize('recover', [False,True])
def test_missing_chat_download_uses_full_scan_and_requires_exact_file(setup_center,tmp_path,recover):
    store,engine,archive,account,_=setup_center
    run = engine.start({**recipe(),'batch_size':1},[account])[0]
    baseline(engine,account)
    send = begin_single(engine,account,1)
    engine.acknowledge(account,send['id'],single_reply('specific'))
    save = engine.poll(account)
    assert save['kind'] == 'save_edit'
    engine.acknowledge(account, save['id'], {'outcome':'error','detail':'Old extension or interrupted download'})
    scan = engine.poll(account)
    assert scan['kind'] == 'archive' and scan['payload']['full_scan']
    name = 'specific' if recover else 'unrelated'
    path,sha=image(tmp_path,name+'.png','navy')
    archive.commit(account,name,path,sha,run)
    engine.acknowledge(account,scan['id'],result(scan_reason='end-observed',source_keys=[name]))
    if recover:
        cleanup=engine.poll(account)
        assert cleanup['kind']=='cleanup_media' and cleanup['payload']['source_keys']==['specific']
    else:
        assert engine.poll(account) is None
        assert store.one('SELECT state,cycle FROM runs WHERE id=?',(run,)) == {'state':'review','cycle':0}


def test_final_completion_rechecks_old_files_without_generating_again(setup_center,tmp_path):
    store,engine,archive,account,_=setup_center
    run = engine.start({**recipe(cycles=2),'batch_size':1},[account])[0]
    baseline(engine,account)
    send = begin_single(engine,account,1)
    engine.acknowledge(account,send['id'],single_reply('earlier'))
    save_single(engine,account,run,tmp_path,'earlier','red')
    sha = store.one("SELECT sha256 FROM media WHERE run_id=? AND source_key='earlier'", (run,))['sha256']
    Path(archive.for_run(account,sha,run)['path']).unlink()
    send = begin_single(engine,account,2)
    engine.acknowledge(account,send['id'],single_reply('later'))
    save_single(engine,account,run,tmp_path,'later','blue')
    fallback = engine.poll(account)
    assert fallback['kind']=='archive'
    engine.acknowledge(account,fallback['id'],result(scan_reason='end-observed',source_keys=['later']))
    assert store.one('SELECT state,cycle FROM runs WHERE id=?',(run,)) == {'state':'review','cycle':1}
    assert engine.poll(account) is None


def test_pending_legacy_prompt_migrates_without_replay(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    legacy_inflight(engine, account, run)
    with store.transaction() as db:
        db.execute("UPDATE commands SET state='pending' WHERE run_id=? AND kind='send_prompt'", (run,))
    cmd = engine.poll(account)
    assert cmd['kind'] == 'open_chat' and not cmd['payload']['chat_url']
    assert store.one("SELECT state FROM commands WHERE kind='send_prompt' AND run_id=?", (run,))['state'] == 'cancelled'


def test_inflight_legacy_batch_archives_before_next_fresh_room(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(cycles=2), [account])[0]
    legacy_inflight(engine, account, run)
    command = engine.poll(account)
    assert command['payload']['text'] == 'üçüncü'
    engine.acknowledge(account, command['id'], result(generated_count=20))
    command = engine.poll(account)
    assert command['kind'] == 'archive'
    path, sha = image(tmp_path)
    keys = ['asset-'+str(x) for x in range(20)]
    for key in keys:
        archive.commit(account, key, str(path), sha, run)
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=keys))
    command = engine.poll(account)
    assert command['kind'] == 'open_chat' and not command['payload']['chat_url']
    assert store.one('SELECT cycle FROM runs WHERE id=?', (run,))['cycle'] == 1


@pytest.mark.parametrize('cycles', [0, 1, 2])
@pytest.mark.parametrize('verify_library', [False, True])
@pytest.mark.parametrize('file_count', [0, 17])
def test_partial_batch_retries_then_continues(setup_center, tmp_path, cycles, verify_library, file_count):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(cycles=cycles), [account])[0]
    legacy_inflight(engine, account, run)
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], result(generated_count=17, requires_archive_verification=verify_library))
    command = engine.poll(account)
    assert command['kind'] == 'archive'
    path, sha = image(tmp_path)
    keys = ['partial-'+str(x) for x in range(file_count)]
    for key in keys:
        archive.commit(account, key, str(path), sha, run)
    for attempt in range(3):
        engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=keys, empty_confirmed=not keys))
        if attempt < 2:
            assert engine.poll(account) is None
            with store.transaction() as db:
                db.execute("UPDATE commands SET available=0 WHERE state='pending'")
            command = engine.poll(account)
            assert command['kind'] == 'archive'
    row = store.one('SELECT state,cycle,detail FROM runs WHERE id=?', (run,))
    assert row['state'] == ('completed' if cycles == 1 else 'running')
    assert row['cycle'] == 1
    assert f'doğrulanan {file_count} dosya' in row['detail'] and 'eksik' in row['detail']
    if cycles != 1:
        command = engine.poll(account)
        assert command['kind'] == 'open_chat' and not command['payload']['chat_url']
        engine.acknowledge(account, command['id'], result(empty_chat=True))
        assert engine.poll(account)['kind'] == 'upload_reference'
        assert 'batch_archive_checks' not in json.loads(store.one('SELECT recipe FROM runs WHERE id=?', (run,))['recipe'])
    else:
        assert engine.poll(account) is None


@pytest.mark.parametrize('quota', [False, True])
def test_archive_errors_exhaust_retries_without_blocking_production(setup_center, quota):
    store, engine, _, account, _ = setup_center
    other = store.add_account('Next account')
    store.pair(store.pairing(other))
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (other,))
    run = engine.start(recipe(cycles=0), [account, other])[0]
    legacy_inflight(engine, account, run)
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], {'outcome': 'quota'} if quota else result(generated_count=20))
    for attempt in range(4):
        with store.transaction() as db:
            db.execute("UPDATE commands SET available=0 WHERE state='pending'")
        command = engine.poll(account)
        assert command['kind'] == 'archive'
        engine.acknowledge(account, command['id'], {'outcome': 'error', 'detail': 'Dosya indirilemedi'})
    row = store.one('SELECT state,detail FROM runs WHERE id=?', (run,))
    assert row['state'] == ('quota' if quota else 'running')
    assert 'Arşiv eksik' in row['detail']
    if not quota:
        assert engine.poll(account)['kind'] == 'open_chat'
    else:
        assert engine.poll(other)['kind'] == 'archive'
    assert store.one('SELECT COUNT(*) AS n FROM artifacts')['n'] == 0


def test_missing_archive_cannot_claim_success(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    baseline(engine, account)
    with store.transaction() as db:
        db.execute("UPDATE runs SET phase='archive' WHERE id=?", (run,))
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=['not-on-disk']))
    row = store.one('SELECT * FROM runs WHERE id=?', (run,))
    assert row['phase'] == 'archive'
    assert row['state'] != 'completed'
    retry = store.one("SELECT * FROM commands WHERE run_id=? AND state='pending'", (run,))
    assert retry['id'] != command['id']
    assert retry['available'] > time.time()
    assert engine.poll(account) is None
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 3


def test_uncertain_prompt_requires_explicit_resolution(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    legacy_inflight(engine, account, run)
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], {'outcome': 'uncertain', 'detail': 'sayfa kapandı'})
    assert engine.poll(account) is None
    with pytest.raises(ValueError, match='Belirsiz'):
        engine.control(run, 'resume')
    engine.control(run, 'confirm_sent')
    assert engine.acknowledge(account, command['id'], {'outcome': 'uncertain'})['replayed']
    assert engine.poll(account)['kind'] == 'archive'


def test_ack_replay_never_advances_twice(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    command = engine.poll(account)
    data = result(scan_reason='end-observed', source_keys=[], empty_confirmed=True)
    engine.acknowledge(account, command['id'], data)
    assert engine.acknowledge(account, command['id'], data)['replayed']
    assert store.one('SELECT phase FROM runs WHERE id=?', (run,))['phase'] == 'open'


def test_pause_allows_inflight_result_but_no_next_prompt(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    command = engine.poll(account)
    engine.control(run, 'pause')
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=[], empty_confirmed=True))
    assert engine.poll(account) is None
    assert store.one('SELECT state FROM runs WHERE id=?', (run,))['state'] == 'paused'
    engine.control(run, 'resume')
    assert engine.poll(account)['kind'] == 'open_chat'


def test_session_check_needs_evidence(setup_center):
    store, engine, _, account, _ = setup_center
    command_id = engine.queue_check(account)
    engine.poll(account)
    engine.acknowledge(account, command_id, {'outcome': 'ok'})
    assert store.one('SELECT state FROM accounts WHERE id=?', (account,))['state'] == 'session_required'


def test_quota_resumes_original_phase_only_after_session_and_quota_proof(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(cycles=0), [account])[0]
    legacy_inflight(engine, account, run)
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], {'outcome': 'quota', 'detail': 'daily image limit reached'})
    archive = engine.poll(account)
    assert archive['kind'] == 'archive'
    engine.acknowledge(account, archive['id'], result(scan_reason='end-observed', source_keys=[], empty_confirmed=True))
    with pytest.raises(ValueError, match='görsel kotası doğrulanmalı'):
        engine.control(run, 'resume')
    check_id = engine.queue_check(account)
    assert engine.poll(account)['id'] == check_id
    engine.acknowledge(account, check_id, {'outcome': 'ok', 'session_confirmed': True})
    with pytest.raises(ValueError, match='görsel kotası doğrulanmalı'):
        engine.control(run, 'resume')
    check_id = engine.queue_check(account)
    assert engine.poll(account)['id'] == check_id
    engine.acknowledge(account, check_id, {'outcome': 'ok', 'session_confirmed': True,
                                          'quota_status': 'available'})
    engine.control(run, 'resume')
    resumed = engine.poll(account)
    assert resumed['kind'] == 'open_chat' and not resumed['payload']['chat_url']
    assert store.one('SELECT quota FROM runs WHERE id=?', (run,))['quota'] == 0


def test_manual_archive_restores_interrupted_prompt_phase(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    baseline(engine, account)
    engine.control(run, 'pause')
    engine.control(run, 'archive_only')
    command = engine.poll(account)
    assert command['kind'] == 'archive'
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=[], empty_confirmed=True))
    row = store.one('SELECT state,phase FROM runs WHERE id=?', (run,))
    assert row == {'state': 'review', 'phase': 'open'}


def test_code_requires_sender_recipient_freshness_unique_code():
    now = time.time()
    message = {'from': {'address': 'notification@email.meta.com'}, 'to': [{'address': 'ours@grabmail.io'}],
               'createdAt': datetime.fromtimestamp(now, timezone.utc).isoformat(), 'subject': 'Confirm your email', 'text': 'Code 123456'}
    assert verification_code(message, 'ours@grabmail.io', now) == '123456'
    assert verification_code(message, 'other@grabmail.io', now) is None
    assert verification_code(message, 'ours@grabmail.io', now+30) is None
    assert verification_code({**message, 'from': {'address': 'fake@meta.com.evil.test'}}, 'ours@grabmail.io', now) is None
    assert verification_code({**message, 'text': '123456 or 654321'}, 'ours@grabmail.io', now) is None


def test_confirmation_code_ignores_digits_in_mailbox_names_and_tracking_urls():
    now = time.time()
    address = 'a654321b789012c@grabmail.io'
    message = {'from': {'address': 'notification@email.meta.com'}, 'to': [{'address': address}],
               'createdAt': datetime.fromtimestamp(now, timezone.utc).isoformat(),
               'subject': 'E-posta adresinizi onaylayın',
               'text': f'Onay kodu: 123456\n{address} <mailto:{address}> https://meta.com/654321/789012'}
    assert verification_code(message, address, now) == '123456'
    assert verification_code({**message, 'text': message['text'] + '\nİkinci kod: 234567'}, address, now) is None


def test_setup_restart_keeps_archive_and_opens_fresh_chat(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    baseline(engine, account)
    with store.transaction() as db:
        db.execute("UPDATE runs SET phase='reference' WHERE id=?", (run,))
        old = engine._command(db, account, run, 'upload_reference', {'reference_id':'reference'})
        db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (old,))
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], {'outcome':'uncertain','detail':'fixture'})
    path, sha = image(tmp_path)
    archive.commit(account, 'saved-before-restart', path, sha, run)
    engine.control(run, 'restart_setup')
    assert store.one('SELECT state FROM commands WHERE id=?', (command['id'],))['state'] == 'resolved'
    command = engine.poll(account)
    assert command['kind'] == 'archive'
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=['saved-before-restart']))
    assert engine.poll(account)['kind'] == 'open_chat'
    assert store.one('SELECT COUNT(*) AS n FROM artifacts')['n'] == 1


def test_incomplete_image_batch_archives_without_sending_repeat(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    legacy_inflight(engine, account, run)
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], {'outcome':'uncertain','message_confirmed':True,'generated_count':1,'detail':'Still short of 20'})
    path, sha = image(tmp_path)
    archive.commit(account, 'partial-image', path, sha, run)
    command = engine.poll(account)
    assert command['kind'] == 'archive'
    engine.acknowledge(account, command['id'], result(scan_reason='end-observed', source_keys=['partial-image']))
    assert store.one('SELECT state,phase,generated FROM runs WHERE id=?', (run,)) == {'state':'review','phase':'prompt3','generated':1}
    assert engine.poll(account) is None
    engine.control(run, 'confirm_sent', {'chat_url':'https://www.meta.ai/prompt/partial','generated_count':1})
    assert store.one('SELECT generated FROM runs WHERE id=?', (run,))['generated'] == 1


def test_confirmed_send_keeps_verified_conversation_and_count(setup_center):
    store, engine, _, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    legacy_inflight(engine, account, run, phase='prompt1')
    command = engine.poll(account)
    engine.acknowledge(account, command['id'], {'outcome':'uncertain'})
    with pytest.raises(ValueError):
        engine.control(run, 'confirm_sent', {'chat_url':'https://evil.test/prompt/id','generated_count':1})
    url = 'https://www.meta.ai/prompt/verified-id'
    engine.control(run, 'confirm_sent', {'chat_url':url,'generated_count':1})
    assert store.one('SELECT phase,chat_url,generated FROM runs WHERE id=?', (run,)) == {'phase':'prompt2','chat_url':url,'generated':1}
    next_image = engine.poll(account)
    assert next_image['kind'] == 'open_chat' and not next_image['payload']['chat_url']


def test_reobserve_counts_existing_response_without_sending_or_double_counting(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(),[account])[0]
    legacy_inflight(engine,account,run)
    command = engine.poll(account)
    engine.acknowledge(account,command['id'],{'outcome':'uncertain','message_confirmed':True,'generated_count':15,'chat_url':'https://www.meta.ai/prompt/id'})
    command = engine.poll(account)
    engine.acknowledge(account,command['id'],result(scan_reason='end-observed',source_keys=[],empty_confirmed=True))
    engine.control(run,'reobserve')
    check = engine.poll(account)
    assert check['kind'] == 'observe_prompt'
    assert check['payload']['text'] == 'üçüncü'
    assert check['payload']['already_counted'] == 15
    engine.acknowledge(account,check['id'],result(generated_count=20))
    assert store.one('SELECT generated,phase FROM runs WHERE id=?',(run,)) == {'generated':20,'phase':'archive'}
    assert engine.poll(account)['kind'] == 'archive'


def test_next_twenty_waits_for_twenty_verified_library_files(setup_center, tmp_path):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(cycles=2),[account])[0]
    legacy_inflight(engine,account,run)
    command = engine.poll(account)
    engine.acknowledge(account,command['id'],result(generated_count=15,requires_archive_verification=True))
    keys=[]
    for n in range(19):
        path,sha=image(tmp_path,f'{n}.png',(n*10,20,40));key=f'image-{n}';keys.append(key);archive.commit(account,key,path,sha,run)
    command=engine.poll(account)
    assert command['kind']=='archive'
    engine.acknowledge(account,command['id'],result(scan_reason='end-observed',source_keys=keys))
    assert store.one('SELECT phase,cycle FROM runs WHERE id=?',(run,))=={'phase':'archive','cycle':0}
    assert engine.poll(account) is None
    with store.transaction() as db:db.execute("UPDATE commands SET available=0 WHERE state='pending'")
    command=engine.poll(account)
    assert command['kind']=='archive'
    path,sha=image(tmp_path,'last.png','blue');archive.commit(account,'image-19',path,sha,run);keys.append('image-19')
    engine.acknowledge(account,command['id'],result(scan_reason='end-observed',source_keys=keys))
    assert store.one('SELECT generated,cycle FROM runs WHERE id=?',(run,))=={'generated':20,'cycle':1}
    command=engine.poll(account)
    assert command['kind']=='open_chat' and not command['payload']['chat_url']


def test_setup_images_are_separate_from_twenty_file_target(setup_center,tmp_path):
    store,engine,archive,account,_=setup_center
    run=engine.start(recipe(),[account])[0]
    legacy_inflight(engine, account, run, setup_images=2)
    command=engine.poll(account);engine.acknowledge(account,command['id'],result(generated_count=15,requires_archive_verification=True))
    keys=[]
    for n in range(22):
        path,sha=image(tmp_path,f'setup-{n}.png',(n*9,30,60));key=f'key-{n}';keys.append(key);archive.commit(account,key,path,sha,run)
    command=engine.poll(account);engine.acknowledge(account,command['id'],result(scan_reason='end-observed',source_keys=keys))
    assert store.one('SELECT phase,state FROM runs WHERE id=?',(run,))=={'phase':'cleanup_media','state':'running'}
    cleanup=engine.poll(account)
    assert cleanup['kind']=='cleanup_media' and set(cleanup['payload']['source_keys'])==set(keys)
    engine.acknowledge(account,cleanup['id'],result(cleanup_complete=True,removed_keys=keys,absent_keys=[]))
    assert store.one('SELECT state,generated FROM runs WHERE id=?',(run,))=={'state':'completed','generated':22}


def test_final_media_cleanup_failure_does_not_complete_or_send_new_prompt(setup_center, tmp_path, monkeypatch):
    store, engine, archive, account, _ = setup_center
    run = engine.start(recipe(), [account])[0]
    path, sha = image(tmp_path)
    archive.commit(account, 'new-image', path, sha, run)
    with store.transaction() as db:
        db.execute("UPDATE runs SET phase='final_archive',quota=1 WHERE id=?", (run,))
        value = recipe(); value.update(baseline_keys=['old-image'])
        db.execute('UPDATE runs SET recipe=? WHERE id=?', (json.dumps(value), run))
    cmd = engine.poll(account)
    engine.acknowledge(account, cmd['id'], result(scan_reason='end-observed', source_keys=['new-image']))
    cmd = engine.poll(account)
    assert cmd['kind'] == 'cleanup_media' and cmd['payload']['source_keys'] == ['new-image']
    engine.acknowledge(account, cmd['id'], result(cleanup_complete=True, removed_keys=[], absent_keys=['new-image']))
    row = store.one('SELECT state,phase,recipe FROM runs WHERE id=?', (run,))
    assert (row['state'], row['phase']) == ('queued', 'cleanup_media')
    assert engine.poll(account) is None
    due = json.loads(row['recipe'])['cleanup_retry_at']
    assert due > time.time()
    monkeypatch.setattr(time, 'time', lambda: due + 1)
    cmd = engine.poll(account)
    assert cmd['kind'] == 'cleanup_media' and cmd['payload']['source_keys'] == ['new-image']
    engine.acknowledge(account, cmd['id'], result(cleanup_complete=True, removed_keys=['new-image'], absent_keys=[]))
    assert store.one('SELECT state FROM runs WHERE id=?', (run,))['state'] == 'quota'
    assert archive.sources(account, ['new-image'], run)


def test_registration_secret_requires_grant_and_stays_encrypted(tmp_path):
    import os
    if os.name != 'nt':
        pytest.skip('Windows DPAPI')
    center, server = make_server(Path(__file__).resolve().parents[1], tmp_path, port=0)
    try:
        account = center.store.add_account('Synthetic registration')
        with center.store.transaction() as db:
            command = center.engine._command(db, account, None, 'signup', {'email': 'synthetic@grabmail.io'})
        center.engine.poll(account)
        with pytest.raises(ValueError, match='izni yok'):
            center.bridge_action('/bridge/registration-secret', {'id': account}, {'command_id': command})
        assert center.store.one('SELECT COUNT(*) AS n FROM credentials')['n'] == 0
        center.store.set_setting('allow_signup_password', True)
        password = center.bridge_action('/bridge/registration-secret', {'id': account}, {'command_id': command})['password']
        assert len(password) >= 28
        assert center.credentials.get_or_create(account) == password
        assert password not in center.store.one('SELECT secret FROM credentials')['secret']
        assert password not in center.store.one('SELECT payload FROM commands')['payload']
    finally:
        server.server_close()
        center.store.close()


def test_server_rejects_second_live_listener_on_same_port(tmp_path):
    import socket
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    center, first = make_server(Path(__file__).resolve().parents[1], tmp_path / 'first', port=0)
    try:
        with pytest.raises(OSError):
            make_server(Path(__file__).resolve().parents[1], tmp_path / 'second', first.server_port)
        # Also reject the previous implementation, which enables SO_REUSEADDR.
        with pytest.raises(OSError):
            ThreadingHTTPServer(first.server_address, BaseHTTPRequestHandler)
        assert first.socket.fileno() >= 0
        assert first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR) == 0
    finally:
        first.server_close()
        center.store.close()


def test_profile_startup_reports_liveness_without_dispatching_side_effects(setup_center):
    store, engine, _, account, _ = setup_center
    with store.transaction() as db:
        command = engine._command(db, account, None, 'signup', {'email': 'local@example.invalid'})
    store.set_setting('profile_starting_' + account, time.time() + 60)
    assert engine.poll(account) is None
    assert store.one('SELECT state FROM commands WHERE id=?', (command,))['state'] == 'pending'
    assert store.one('SELECT seen FROM accounts WHERE id=?', (account,))['seen']
    store.set_setting('profile_starting_' + account, 0)
    assert engine.poll(account)['id'] == command


def test_grabmail_respects_server_retry_after(setup_center):
    store, _, _, _, _ = setup_center
    calls = []
    def blocked(url):
        calls.append(url)
        raise MailError('daily_limit_reached', 3600)
    mail = GrabMail(store, blocked)
    with pytest.raises(MailError):
        mail.request('mailbox', address='ours@grabmail.io')
    with pytest.raises(MailError):
        mail.request('mailbox', address='ours@grabmail.io')
    assert len(calls) == 1


def test_server_authorization_origin_and_pair_boundaries(tmp_path):
    center, server = make_server(Path(__file__).resolve().parents[1], tmp_path, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def request(path, data=None, key=None, origin=None):
        headers = {'Content-Type': 'application/json'}
        if key:
            headers['Authorization'] = 'Bearer ' + key
        if origin:
            headers['Origin'] = origin
        req = Request(center.url+path, data=json.dumps(data).encode() if data is not None else None, headers=headers)
        with urlopen(req, timeout=3) as response:
            return json.load(response)
    try:
        with pytest.raises(HTTPError) as exc:
            request('/ui/state')
        assert exc.value.code == 401
        account = request('/ui/account', {'label': 'API test'}, center.ui_key)['account_id']
        pair = request('/ui/pair', {'account_id': account}, center.ui_key)['code']
        token = request('/pair', {'code': pair})['token']
        with pytest.raises(HTTPError) as exc:
            request('/ui/account', {'label': 'untrusted'}, center.ui_key, 'https://evil.test')
        assert exc.value.code == 403
        with pytest.raises(HTTPError) as exc:
            request('/ui/account', {'label': 'wrong role'}, token)
        assert exc.value.code == 401
        assert request('/bridge/poll', {}, token)['command'] is None
        assert request('/ui/state', key=center.ui_key)['accounts'][0]['label'] == 'API test'
    finally:
        server.shutdown()
        server.server_close()
        center.store.close()

def test_bounded_parallel_profiles_handle_equal_queue_times(setup_center):
    store, engine, _, first, _ = setup_center
    accounts = [first]
    for name in ('Second','Third'):
        identifier = store.add_account(name)
        store.pair(store.pairing(identifier))
        accounts.append(identifier)
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready'")
    runs = engine.start(recipe(), accounts)
    with store.transaction() as db:
        db.execute('UPDATE runs SET created=1234')
    assert engine.poll(accounts[1]) is None
    store.set_setting('production_profiles', 2)
    assert engine.poll(accounts[2]) is None
    cmd = engine.poll(first)
    assert cmd and engine.poll(first)['id'] == cmd['id']
    assert engine.poll(accounts[1])['payload']['run_id'] == runs[1]
    assert engine.poll(accounts[2]) is None
    assert len(store.all("SELECT id FROM runs WHERE state='running'")) == 2
