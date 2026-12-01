from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from meta_ai_center.server import make_server
from meta_ai_center.store import encode

CHAT = 'https://www.meta.ai/chat/existing-room'
PROMPTS = ['Hazırlık 1\nAynen', 'Hazırlık 2', '20 görsel üret', '20 adet daha']


def make_panel(tmp_path):
    return make_server(Path(__file__).resolve().parents[1], tmp_path / 'data', port=0)


def ready_account(app):
    account = app.store.add_account('Seri test hesabı')
    app.store.pair(app.store.pairing(account))
    with app.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    return account


def reference(app):
    app.store.set_setting('reference_ref', {'path': 'synthetic.png'})


def reply(**extra):
    return {'outcome': 'ok', **extra}


def confirmed_response(message_id, keys=()):
    return reply(chat_url=CHAT, message_confirmed=True, response_complete=True,
                 target_message_id=message_id, generated_count=len(keys), image_keys=list(keys))


def command(app, account, kind):
    pending = app.engine.poll(account)
    assert pending is not None and pending['kind'] == kind
    return pending


def save_turn(app, account, run, tmp_path, source_ids, prefix):
    for index, source_id in enumerate(source_ids):
        path = tmp_path / f'{prefix}-{index}.png'
        Image.new('RGB', (280, 330), (index + 1, 20, ord(prefix[0]))).save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        app.archive.commit(account, source_id, str(path), digest, run)


def acknowledge_delete(app, account, cleanup, key):
    data = {'command_id': cleanup['id'], 'source_key': key}
    assert app.bridge_action('/bridge/cleanup-file', {'id': account}, data)['authorized']
    assert app.bridge_action('/bridge/cleanup-receipt', {'id': account}, data)['accepted']


def confirmed_cleanup(app, account, cleanup, keys):
    assert cleanup['payload']['scoped_cleanup'] is True
    assert set(cleanup['payload']['source_keys']) == set(keys)
    for key in keys:
        acknowledge_delete(app, account, cleanup, key)
    app.engine.acknowledge(account, cleanup['id'], reply(
        cleanup_complete=True, removed_keys=list(keys), absent_keys=[], source_keys=list(keys)))


def media_counts(app, run):
    row = next(item for item in app.state()['runs'] if item['id'] == run)
    return tuple(row[key] for key in ('media_downloaded', 'media_deleted', 'media_pending'))


def test_series_same_room_distinct_messages_archives_actual_counts_and_restarts(tmp_path):
    app, server = make_panel(tmp_path)
    app.archive.download_roots = [tmp_path]
    app.archive.root = tmp_path / 'archive'
    account = ready_account(app)
    reference(app)
    recipe = {'reference_id': 'ref', 'prompts': PROMPTS, 'batch_size': 20, 'max_cycles': 0}
    flow = app.ui_action('/ui/flow-save', {'name': 'Kayıtlı seri', 'recipe': recipe})['flow_id']
    data = {'flow_id': flow, 'production_mode': 'same_chat', 'chat_url': CHAT, 'existing_step': 'reference',
            'account_ids': [account]}
    run = app.ui_action('/ui/start', data)['runs'][0]
    old_key = 'scontent.example.fbcdn.net/v/t1.1/old.png'
    save_turn(app, account, None, tmp_path, [old_key], 'old')
    upload = command(app, account, 'upload_reference')
    assert upload['payload']['chat_url'] == CHAT
    app.engine.acknowledge(account, upload['id'], reply(attached_sha256='ref', chat_url=CHAT))
    sent = []
    for index, count in enumerate((0, 0, 20, 15, 5)):
        pending = command(app, account, 'send_prompt')
        assert pending['payload']['chat_url'] == CHAT
        assert pending['first_dispatch'] is True
        assert app.engine.poll(account)['first_dispatch'] is False
        sent.append(pending['payload']['text'])
        keys = [f'scontent.example.fbcdn.net/v/t1.1/turn-{index}-{j}.png' for j in range(count)]
        app.engine.acknowledge(account, pending['id'], confirmed_response(f'msg-{index}', keys))
        if not keys:
            continue

        archiving = command(app, account, 'archive')
        assert set(archiving['payload']['include_keys']) == set(keys)
        with pytest.raises(ValueError, match='indirme listesine'):
            app.bridge_action('/bridge/hash', {'id': account},
                              {'run_id': run, 'source_key': 'unrelated', 'sha256': '0' * 64})
        if count == 15:
            save_turn(app, account, run, tmp_path, keys[:-1], 'p')
            app.engine.acknowledge(account, archiving['id'],
                                   {'outcome': 'error', 'detail': 'Geçici dosya hatası.'})
            app.engine.control(run, 'pause')
            app.store.close()
            server.server_close()
            app, server = make_panel(tmp_path)
            app.archive.download_roots = [tmp_path]
            app.archive.root = tmp_path / 'archive'
            app.engine.control(run, 'resume')
            with app.store.transaction() as db:
                db.execute("UPDATE commands SET available=0 WHERE run_id=? AND state='pending'", (run,))
            archiving = command(app, account, 'archive')
            assert archiving['payload']['include_keys'] == keys[-1:]
            save_turn(app, account, run, tmp_path, keys[-1:], 'q')
        else:
            save_turn(app, account, run, tmp_path, keys, {20: 'a', 5: 'b'}[count])
        app.engine.acknowledge(account, archiving['id'], reply(scan_reason='end-observed', source_keys=keys))
        saved = json.loads(app.store.one('SELECT recipe FROM runs WHERE id=?', (run,))['recipe'])
        assert saved['series_last_count'] == saved['series_last_observed'] == count
        cleanup = command(app, account, 'cleanup_media')
        confirmed_cleanup(app, account, cleanup, keys)
        assert app.store.one('SELECT run_id FROM media WHERE account_id=? AND source_key=?',
                             (account, old_key))['run_id'] is None

    following = command(app, account, 'send_prompt')
    assert following['payload']['chat_url'] == CHAT
    sent.append(following['payload']['text'])
    assert sent == PROMPTS[:3] + ['20 adet daha'] * 3
    assert app.store.one("SELECT COUNT(*) n FROM commands WHERE run_id=? AND kind='upload_reference'", (run,))['n'] == 1
    assert app.store.one("SELECT COUNT(*) n FROM commands WHERE run_id=? AND kind='open_chat'", (run,))['n'] == 0
    assert app.store.one('SELECT COUNT(*) n FROM media WHERE run_id=?', (run,))['n'] == 40
    assert media_counts(app, run) == (40, 40, 0)
    app.store.close()
    server.server_close()


@pytest.mark.parametrize('invalid_copy', ['missing', 'corrupt'])
def test_cleanup_waits_for_proven_delete_isolates_account_and_resumes_only_remaining_key(tmp_path, invalid_copy):
    app, server = make_panel(tmp_path)
    try:
        app.archive.download_roots = [tmp_path]
        app.archive.root = tmp_path / 'archive'
        reference(app)
        account = ready_account(app)
        other = ready_account(app)
        recipe = {'reference_id': 'ref', 'prompts': PROMPTS, 'batch_size': 20, 'max_cycles': 0}
        flow = app.ui_action('/ui/flow-save', {'name': 'Dayanıklı temizleme', 'recipe': recipe})['flow_id']
        run = app.ui_action('/ui/start', {
            'flow_id': flow, 'production_mode': 'same_chat', 'chat_url': CHAT, 'existing_step': 'repeat',
            'account_ids': [account],
        })['runs'][0]
        prompt = command(app, account, 'send_prompt')
        first, last = [f'scontent.example.fbcdn.net/v/t1.1/check-{position}.png' for position in (1, 2)]
        app.engine.acknowledge(account, prompt['id'], confirmed_response('reply-cleanup', [first,last]))
        archive = command(app, account, 'archive')
        save_turn(app, account, run, tmp_path, [first,last], 'testclean')
        app.engine.acknowledge(account, archive['id'], reply(source_keys=[first,last], scan_reason='end-observed'))
        assert media_counts(app, run) == (2,0,2)
        assert app.engine.poll(account, scoped_cleanup=False) is None
        with app.store.transaction() as db:
            stale = app.engine._command(db, account, None, 'signup', {})
        cleanup = command(app, account, 'cleanup_media')
        assert app.engine.poll(account)['id'] == cleanup['id']
        with app.store.transaction() as db:
            db.execute("UPDATE commands SET state='cancelled' WHERE id=?", (stale,))
        assert cleanup['payload']['scoped_cleanup'] is True
        assert set(cleanup['payload']['source_keys']) == {first,last}
        client = {'command_id': cleanup['id'], 'source_key': 'unrelated'}
        with pytest.raises(ValueError):
            app.bridge_action('/bridge/cleanup-receipt', {'id': account}, client)
        acknowledge_delete(app, account, cleanup, first)
        artifact = app.archive.sources(account, [last], run)[last]
        local = Path(artifact['path'])
        original = local.read_bytes()
        if invalid_copy == 'missing':
            local.unlink()
        else:
            stat = local.stat()
            local.write_bytes(bytes(len(original)))
            os.utime(local, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert not app.bridge_action('/bridge/cleanup-file', {'id': account},
                                     {'command_id': cleanup['id'], 'source_key': last})['authorized']
        for recipient in (account,other):
            with pytest.raises(ValueError):
                app.bridge_action('/bridge/cleanup-receipt', {'id': recipient},
                                  {'command_id': cleanup['id'], 'source_key': last})
        # Aggregate success is insufficient without the individual authorized receipt.
        app.engine.acknowledge(account, cleanup['id'], reply(
            cleanup_complete=True, removed_keys=[first,last], absent_keys=[], source_keys=[first,last]))
        assert media_counts(app, run) == (2,1,1)
        assert app.engine.poll(account) is None

        [other_run] = app.engine.start({**recipe, 'mode': 'same_chat'}, [other])
        assert command(app, other, 'open_chat')['payload']['run_id'] == other_run
        app.engine.control(other_run, 'pause')

        app.store.close()
        server.server_close()
        app, server = make_panel(tmp_path)
        app.archive.download_roots = [tmp_path]
        app.archive.root = tmp_path / 'archive'
        assert media_counts(app, run) == (2,1,1)
        local.write_bytes(original)
        if invalid_copy == 'missing':
            assert app.ui_action('/ui/control', {'run_id': run, 'action': 'retry_media_cleanup'})['queued'] == 1
        else:
            with app.store.transaction() as db:
                db.execute('UPDATE media_cleanup_jobs SET next_try=0 WHERE run_id=? AND deleted_at IS NULL', (run,))
        retry = command(app, account, 'cleanup_media')
        assert retry['id'] != cleanup['id']
        confirmed_cleanup(app, account, retry, [last])
        assert media_counts(app, run) == (2,2,0)
        assert local.read_bytes() == original
        check = command(app, account, 'send_prompt')
        assert check['payload']['text'] == PROMPTS[3]
        assert check['payload']['chat_url'] == CHAT
        kinds = app.store.all('SELECT kind FROM commands WHERE run_id=? ORDER BY rowid', (run,))
        assert [row['kind'] for row in kinds] == [
            'send_prompt', 'archive', 'cleanup_media', 'cleanup_media', 'send_prompt',
        ]
    finally:
        app.store.close()
        server.server_close()


def test_old_gallery_identity_cannot_be_rebound_to_authorize_deletion(tmp_path):
    app, server = make_panel(tmp_path)
    try:
        app.archive.download_roots = [tmp_path]
        app.archive.root = tmp_path / 'archive'
        reference(app)
        account = ready_account(app)
        original_key = 'scontent.example.fbcdn.net/v/t1.1/existing-media.png'
        new_key = 'scontent.example.fbcdn.net/v/t1.1/fresh-media.png'
        save_turn(app, account, None, tmp_path, [original_key], 'existing')
        old = app.archive.sources(account, [original_key])[original_key]
        recipe = {'reference_id': 'ref', 'prompts': PROMPTS, 'batch_size': 20, 'max_cycles': 1}
        flow = app.ui_action('/ui/flow-save', {'name': 'Önceki medya', 'recipe': recipe})['flow_id']
        run = app.ui_action('/ui/start', {
            'flow_id': flow, 'production_mode': 'same_chat', 'account_ids': [account],
            'chat_url': CHAT, 'existing_step': 'repeat',
        })['runs'][0]
        prompt = command(app, account, 'send_prompt')
        app.engine.acknowledge(account, prompt['id'], confirmed_response('reply-new', [original_key,new_key]))
        archive = command(app, account, 'archive')
        with pytest.raises(ValueError):
            app.bridge_action('/bridge/hash', {'id': account}, {
                'run_id': run, 'source_key': original_key, 'sha256': old['sha256'],
            })
        assert app.store.one('SELECT run_id FROM media WHERE account_id=? AND source_key=?',
                             (account,original_key))['run_id'] is None
        save_turn(app, account, run, tmp_path, [new_key], 'fresh')
        with app.store.transaction() as db:
            db.execute('UPDATE commands SET attempts=3 WHERE id=?', (archive['id'],))
        app.engine.acknowledge(account, archive['id'], reply(source_keys=[new_key], scan_reason='end-observed'))
        confirmed_cleanup(app, account, command(app, account,'cleanup_media'), [new_key])
        assert media_counts(app, run) == (1,1,1)
        assert app.engine.poll(account) is None
    finally:
        app.store.close()
        server.server_close()


def test_known_legacy_room_beats_newer_single_job_and_uncertain_send_stays_held(tmp_path):
    app, server = make_panel(tmp_path)
    try:
        reference(app)
        account = ready_account(app)
        recipe = {'reference_id': 'ref', 'prompts': PROMPTS, 'batch_size': 20, 'max_cycles': 0}
        flow = app.ui_action('/ui/flow-save', {'name': 'Seri', 'recipe': recipe})['flow_id']
        legacy = {**recipe, 'flow_id': flow}
        with app.store.transaction() as db:
            db.execute('INSERT INTO runs(id,account_id,recipe,state,phase,chat_url,created,updated) VALUES(?,?,?,?,?,?,?,?)',
                       ('legacy', account, encode(legacy), 'paused', 'repeat', CHAT, 1, 1))
            db.execute('INSERT INTO runs(id,account_id,recipe,state,phase,chat_url,created,updated) VALUES(?,?,?,?,?,?,?,?)',
                       ('single', account, encode({**legacy, 'single_sequence': 2}), 'paused', 'single_open', '', 2, 2))
        got = app.ui_action('/ui/start', {'flow_id': flow, 'production_mode': 'same_chat', 'account_ids': [account]})
        assert got['runs'] == ['legacy']
        pending = command(app, account, 'send_prompt')
        assert pending['payload']['text'] == PROMPTS[3] and pending['payload']['chat_url'] == CHAT
        app.engine.acknowledge(account, pending['id'], {'outcome': 'uncertain', 'detail': 'Bağlantı kesildi.'})
        assert app.engine.poll(account) is None
        with pytest.raises(ValueError, match='Belirsiz gönderim'):
            app.engine.control('legacy', 'resume')
        assert app.store.one('SELECT phase FROM runs WHERE id=?', ('single',))['phase'] == 'single_open'
    finally:
        app.store.close()
        server.server_close()


def test_series_resume_needs_bound_chat_and_session_check_does_not_clear_quota(tmp_path):
    app, server = make_panel(tmp_path)
    try:
        account = ready_account(app)
        reference(app)
        recipe = {'reference_id': 'ref', 'prompts': PROMPTS, 'batch_size': 20, 'max_cycles': 0}
        flow = app.ui_action('/ui/flow-save', {'name': 'Seri', 'recipe': recipe})['flow_id']
        request = {'flow_id': flow, 'production_mode': 'same_chat', 'account_ids': [account]}
        with pytest.raises(ValueError, match='Mevcut sohbeti bağlayın'):
            app.ui_action('/ui/start', request)
        assert app.store.one('SELECT COUNT(*) n FROM runs')['n'] == 0
        job = app.ui_action('/ui/start', {**request, 'new_chat': True})['runs'][0]
        opening = command(app, account, 'open_chat')
        app.engine.acknowledge(account, opening['id'], {'outcome': 'quota', 'detail': 'Kota doldu.'})
        assert app.store.one('SELECT state FROM runs WHERE id=?', (job,))['state'] == 'quota'
        app.engine.queue_check(account)
        checking = command(app, account, 'check_session')
        app.engine.acknowledge(account, checking['id'], reply(session_confirmed=True))
        assert app.store.one('SELECT state FROM accounts WHERE id=?', (account,))['state'] == 'quota'
    finally:
        app.store.close()
        server.server_close()
