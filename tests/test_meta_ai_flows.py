from __future__ import annotations

import json
from pathlib import Path

import pytest

from meta_ai_center.engine import Engine
from meta_ai_center.server import make_server
from meta_ai_center.store import Store, encode


@pytest.fixture
def center(tmp_path):
    app, server = make_server(Path(__file__).resolve().parents[1], tmp_path, port=0)
    app.archive.root = tmp_path / 'archive'
    account = app.store.add_account('Akış test hesabı')
    app.store.pair(app.store.pairing(account))
    with app.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    app.store.set_setting('reference_ref', {'path': str(tmp_path / 'ref.png')})
    yield app, account
    server.server_close()
    app.store.close()


def recipe(**changes):
    return {'reference_id': 'ref', 'prompts': ['bir', 'iki', 'üç', '20 daha'],
            'batch_size': 20, 'max_cycles': 1, **changes}


def flow(app, name='Botanik', **changes):
    return app.ui_action('/ui/flow-save', {'name': name, 'recipe': recipe(**changes)})['flow_id']


def start(app, account, flow_id, **changes):
    return app.ui_action('/ui/start', {'flow_id': flow_id, 'account_ids': [account], **changes})['runs'][0]


def finish(app, run, state='completed', phase='repeat'):
    with app.store.transaction() as db:
        db.execute('UPDATE runs SET state=?,phase=?,chat_url=?,cycle=2 WHERE id=?',
                   (state, phase, 'https://www.meta.ai/chat/same-conversation', run))


def test_saved_incomplete_flows_can_be_prepared_and_survive_reopen(center):
    app, account = center
    fid = flow(app, reference_id='', prompts=['', '', '', ''])
    with pytest.raises(ValueError, match='Referans'):
        start(app, account, fid)
    second = Store(app.data / 'center.sqlite3')
    try:
        assert second.flows()[0]['id'] == fid
        assert second.flows()[0]['recipe']['prompts'] == ['', '', '', '']
    finally:
        second.close()


def test_edit_and_copy_do_not_change_existing_run(center):
    app, account = center
    fid = flow(app)
    run = start(app, account, fid)
    changed = recipe(prompts=['yeni', 'iki', 'üç', '20 daha'])
    app.ui_action('/ui/flow-save', {'flow_id': fid, 'name': 'Yeni adı', 'recipe': changed})
    copy = app.ui_action('/ui/flow-save', {'name': 'Kopya', 'recipe': changed})['flow_id']
    assert copy != fid
    assert len(app.store.flows()) == 2
    assert json.loads(app.store.one('SELECT recipe FROM runs WHERE id=?', (run,))['recipe'])['prompts'][0] == 'bir'


@pytest.mark.parametrize('state,phase', [('completed', 'archive'), ('quota', 'final_archive'), ('paused', 'repeat')])
def test_next_day_same_flow_reuses_run_and_starts_new_chat(center, state, phase):
    app, account = center
    fid = flow(app)
    run = start(app, account, fid)
    finish(app, run, state, phase)
    assert start(app, account, fid) == run
    row = app.store.one('SELECT * FROM runs WHERE id=?', (run,))
    assert row['chat_url'] == 'https://www.meta.ai/chat/same-conversation'
    command = app.engine.poll(account)
    assert command['kind'] == 'open_chat' and not command['payload']['chat_url']
    assert json.loads(row['recipe'])['cycle_limit'] == 3


def test_resumed_batch_limit_allows_one_additional_batch(center):
    app, account = center
    fid = flow(app)
    run = start(app, account, fid)
    finish(app, run)
    start(app, account, fid)
    row = app.store.one('SELECT * FROM runs WHERE id=?', (run,))
    saved = json.loads(row['recipe'])
    with app.store.transaction() as db:
        phase, state, _ = Engine._finish_batch(db, row, saved, 'Seri eksik.')
    assert state == 'completed' and phase == 'repeat'
    assert app.store.one('SELECT cycle FROM runs WHERE id=?', (run,))['cycle'] == 3


@pytest.mark.parametrize('change', ['prompt', 'reference', 'new_flow', 'force_new'])
def test_new_content_or_flow_starts_fresh_chat(center, change):
    app, account = center
    fid = flow(app)
    old = start(app, account, fid)
    finish(app, old)
    if change == 'new_flow':
        fid = flow(app, name='Başka akış')
    elif change != 'force_new':
        value = recipe(prompts=['farklı', 'iki', 'üç', '20 daha']) if change == 'prompt' else recipe(reference_id='new-ref')
        app.store.set_setting('reference_new-ref', {'path': 'test-only'})
        app.ui_action('/ui/flow-save', {'flow_id': fid, 'name': 'Düzenlenen', 'recipe': value})
    new = start(app, account, fid, new_chat=change == 'force_new')
    assert new != old
    row = app.store.one('SELECT phase,chat_url FROM runs WHERE id=?', (new,))
    assert row == {'phase': 'baseline', 'chat_url': ''}


def test_quota_requires_verified_ready_account(center):
    app, account = center
    fid = flow(app)
    run = start(app, account, fid)
    finish(app, run, 'quota', 'final_archive')
    with app.store.transaction() as db:
        db.execute("UPDATE accounts SET state='quota' WHERE id=?", (account,))
    with pytest.raises(ValueError, match='doğrulanmalı'):
        start(app, account, fid)


def test_active_flow_cannot_be_displaced_and_repeat_click_is_idempotent(center):
    app, account = center
    fid = flow(app)
    run = start(app, account, fid)
    assert start(app, account, fid) == run
    other = flow(app, name='Başka')
    with pytest.raises(ValueError, match='duraklatın'):
        start(app, account, other)
    assert app.store.one('SELECT COUNT(*) AS n FROM runs')['n'] == 1


def test_new_category_never_adopts_a_legacy_job_even_with_identical_prompts(center):
    app, account = center
    old = app.engine.start(recipe(), [account])[0]
    finish(app, old)
    fid = flow(app)
    new = start(app, account, fid)
    assert new != old
    assert app.store.one('SELECT phase,chat_url FROM runs WHERE id=?', (new,)) == {'phase': 'baseline', 'chat_url': ''}
    assert 'flow_id' not in json.loads(app.store.one('SELECT recipe FROM runs WHERE id=?', (old,))['recipe'])


def test_unknown_flow_update_is_rejected(center):
    app, _ = center
    with pytest.raises(ValueError, match='bulunamadı'):
        app.ui_action('/ui/flow-save', {'flow_id': 'missing', 'name': 'Test', 'recipe': recipe()})


def test_existing_draft_is_migrated_once_without_changing_jobs(tmp_path):
    store = Store(tmp_path / 'center.sqlite3')
    store.set_setting('draft', recipe())
    store.close()
    root = Path(__file__).resolve().parents[1]
    for _ in range(2):
        app, server = make_server(root, tmp_path, port=0)
        try:
            saved = app.store.flows()
            assert len(saved) == 1
            assert saved[0]['name'] == 'Mevcut akış'
            assert saved[0]['recipe'] == recipe()
            assert app.store.setting('draft')['flow_id'] == saved[0]['id']
            assert app.store.one('SELECT COUNT(*) AS n FROM runs')['n'] == 0
        finally:
            server.server_close()
            app.store.close()


def test_baseline_only_records_old_sources_without_requiring_downloads(center):
    app, account = center
    run = start(app, account, flow(app))
    command = app.engine.poll(account)
    assert command['payload']['baseline'] is True
    old = ['old-unarchived-image', 'old-missing-file']
    app.engine.acknowledge(account, command['id'], {
        'outcome': 'ok', 'scan_reason': 'end-observed', 'source_keys': old,
        'baseline_only': True,
    })
    row = app.store.one('SELECT phase,recipe FROM runs WHERE id=?', (run,))
    assert row['phase'] == 'open'
    assert json.loads(row['recipe'])['baseline_keys'] == sorted(old)
    assert app.store.one('SELECT count(*) AS n FROM artifacts')['n'] == 0
    assert app.store.one('SELECT count(*) AS n FROM media')['n'] == 0
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET phase='archive' WHERE id=?", (run,))
    archive = app.engine.poll(account)
    assert archive['payload']['exclude_keys'] == sorted(old)
    app.engine.acknowledge(account, archive['id'], {
        'outcome': 'ok', 'scan_reason': 'end-observed', 'source_keys': [old[0]],
    })
    rejected = app.store.one('SELECT result FROM commands WHERE id=?', (archive['id'],))
    assert json.loads(rejected['result'])['outcome'] == 'error'
    retry = app.store.one("SELECT payload FROM commands WHERE run_id=? AND state='pending'", (run,))
    assert json.loads(retry['payload'])['exclude_keys'] == sorted(old)


def test_large_initial_gallery_keeps_an_index_after_restart_and_excludes_old_keys(center):
    app,account = center
    run = start(app,account,flow(app))
    old = [f'old-{i:05d}' for i in range(1024)]
    command = app.engine.poll(account)
    app.engine.acknowledge(account,command['id'],{'outcome':'ok','scan_reason':'end-observed','source_keys':old})
    saved = json.loads(app.store.one('SELECT recipe FROM runs WHERE id=?',(run,))['recipe'])
    assert saved['baseline_keys_indexed'] and saved['baseline_keys'] == [] and saved['archive_keys'] == []
    reopened = Store(app.data/'center.sqlite3')
    try:
        assert Engine(reopened).history_keys(run,saved,subset=[old[-1],'unrelated']) == {old[-1]}
    finally:
        reopened.close()
    with pytest.raises(ValueError,match='eski görsel'):
        app.bridge_action('/bridge/hash',{'id':account},{'run_id':run,'source_key':old[0],'sha256':'a'*64})
    app.engine.control(run,'pause')
    app.engine.control(run,'archive_only')
    fallback = app.engine.poll(account)
    assert fallback['kind'] == 'archive' and fallback['payload']['exclude_keys'] == old
    app.engine.acknowledge(account,fallback['id'],{'outcome':'ok','scan_reason':'end-observed','source_keys':[old[0]]})
    result = json.loads(app.store.one('SELECT result FROM commands WHERE id=?',(fallback['id'],))['result'])
    assert result['outcome'] == 'error'


def test_short_batch_retry_and_final_archive_keep_baseline_exclusions(center):
    app, account = center
    run = start(app, account, flow(app))
    command = app.engine.poll(account)
    app.engine.acknowledge(account, command['id'], {
        'outcome': 'ok', 'scan_reason': 'end-observed', 'source_keys': ['old'],
    })
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET phase='archive' WHERE id=?", (run,))
    command = app.engine.poll(account)
    app.engine.acknowledge(account, command['id'], {
        'outcome': 'ok', 'scan_reason': 'end-observed', 'source_keys': [], 'empty_confirmed': True,
    })
    retry = app.store.one("SELECT payload FROM commands WHERE run_id=? AND state='pending'", (run,))
    assert json.loads(retry['payload'])['exclude_keys'] == ['old']
    with app.store.transaction() as db:
        db.execute("UPDATE commands SET state='cancelled' WHERE run_id=? AND state='pending'", (run,))
        db.execute("UPDATE runs SET phase='final_archive' WHERE id=?", (run,))
    assert app.engine.poll(account)['payload']['exclude_keys'] == ['old']


@pytest.mark.parametrize('endpoint', ['/bridge/hash', '/bridge/commit'])
def test_bridge_rejects_old_images_before_writing_or_aliasing(center, endpoint):
    app, account = center
    run = start(app, account, flow(app))
    request = {'run_id': run, 'source_key': 'old', 'sha256': 'a' * 64, 'filename': 'not-used.png'}
    with pytest.raises(ValueError, match='eski görsel'):
        app.bridge_action(endpoint, {'id': account}, request)
    command = app.engine.poll(account)
    app.engine.acknowledge(account, command['id'], {'outcome': 'ok', 'scan_reason': 'end-observed', 'source_keys': ['old']})
    with pytest.raises(ValueError, match='eski görsel'):
        app.bridge_action(endpoint, {'id': account}, request)
    assert app.store.one('SELECT count(*) AS n FROM artifacts')['n'] == 0
    assert app.store.one('SELECT count(*) AS n FROM media')['n'] == 0


def test_chat_download_requires_active_command_and_verified_file(center, tmp_path):
    import hashlib
    from PIL import Image
    app, account = center
    app.archive.download_roots = [tmp_path]
    path = tmp_path / 'browser-download.png'
    Image.new('RGB', (320, 480), 'blue').save(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with app.store.transaction() as db:
        run = app.engine.enqueue_background(db, account, 'ref', 'Ürünü koru', 'item', 'batch')
        db.execute("UPDATE runs SET phase='edit_save',state='running' WHERE id=?", (run,))
        command = app.engine._command(db, account, run, 'save_edit', {'require_command_id':True})
        db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (command,))
    payload = {'run_id':run, 'filename':str(path), 'sha256':sha, 'source_key':'edit:' + run}
    for fields in ({}, {'command_id':'stale'}, {'command_id':command,'sha256':'b'*64}):
        with pytest.raises(ValueError):
            app.bridge_action('/bridge/commit', {'id':account}, {**payload, **fields})
    artifact = app.bridge_action('/bridge/commit', {'id':account}, {**payload, 'command_id':command})['artifact']
    assert Path(artifact['path']).read_bytes() == path.read_bytes()
    Image.new('RGB', (320, 480), 'green').save(path)
    other_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='doğrulanmış dosyası'):
        app.bridge_action('/bridge/commit', {'id':account}, {**payload, 'command_id':command, 'sha256':other_sha})
    assert not app.archive.receipt(other_sha)


def test_bridge_keeps_download_history_when_archived_file_was_moved(center, tmp_path):
    import hashlib
    from PIL import Image
    app, account = center
    source = tmp_path / 'source.png'
    Image.new('RGB', (256, 320), 'red').save(source)
    app.archive.download_roots = [tmp_path]
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    saved = app.archive.commit(account, 'source-a', str(source), sha)
    Path(saved['path']).rename(tmp_path / 'renamed.png')
    known = app.bridge_action('/bridge/sources', {'id': account}, {'keys': ['source-a']})['known']
    assert known['source-a']['sha256'] == sha
    found = app.bridge_action('/bridge/hash', {'id': account}, {'source_key': 'source-b', 'sha256': sha})
    assert found['artifact']['downloaded'] is True
    assert app.archive.sources(account, ['source-b'], history=True)['source-b']['sha256'] == sha
    assert not app.archive.sources(account, ['source-b'])
