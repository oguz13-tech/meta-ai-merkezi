from pathlib import Path
import hashlib
import json
import os

import pytest
from PIL import Image

from meta_ai_center.server import make_server
from meta_ai_center.storage_space import StorageSpaceUnavailable


@pytest.fixture
def center(tmp_path):
    app, server = make_server(Path(__file__).resolve().parents[1], tmp_path / 'data', 0)
    app.archive.root = tmp_path / 'archive'
    app.archive.download_roots = [tmp_path]
    account = app.store.add_account('Test')
    app.store.pair(app.store.pairing(account))
    with app.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    yield app, account, tmp_path
    server.server_close()
    app.store.close()


def run(app, account, name):
    recipe = {'reference_id': 'ref', 'prompts': ['a', 'b', 'c', 'd'], 'batch_size': 20, 'max_cycles': 1}
    fid = app.store.save_flow(name, recipe)
    rid = app.engine.start({**recipe, 'flow_id': fid, 'flow_name': name}, [account])[0]
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET state='paused',phase='archive' WHERE id=?", (rid,))
    return fid, rid


def image(tmp_path):
    path = tmp_path / 'download.png'
    Image.new('RGB', (256, 320), 'orange').save(path)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_identical_bytes_have_separate_verified_files_per_category(center):
    app, account, tmp = center
    _, first = run(app, account, 'Botanik')
    _, second = run(app, account, 'Manzara')
    path, sha = image(tmp)
    old = app.archive.commit(account, 'botanik-image', path, sha, first)
    new = app.archive.commit(account, 'new-manzara-image', path, sha, second)
    assert Path(old['path']).parent.name == 'Botanik'
    assert Path(new['path']).parent.name == 'Manzara'
    assert old['path'] != new['path']
    assert Path(old['path']).read_bytes() == Path(new['path']).read_bytes()
    assert app.archive.sources(account, ['new-manzara-image'], second)['new-manzara-image']['path'] == new['path']
    # Losing the canonical old category must not hide this category's valid copy.
    Path(old['path']).unlink()
    assert app.archive.sources(account, ['new-manzara-image'], second)


def test_hash_hit_copies_local_file_into_new_category_before_reporting_success(center):
    app, account, tmp = center
    _, first = run(app, account, 'Botanik')
    _, second = run(app, account, 'Manzara')
    path, sha = image(tmp)
    old = app.archive.commit(account, 'old', path, sha, first)
    result = app.bridge_action('/bridge/hash', {'id': account}, {'run_id': second, 'source_key': 'new', 'sha256': sha})
    assert Path(result['artifact']['path']).parent.name == 'Manzara'
    assert Path(result['artifact']['path']).is_file() and Path(old['path']).is_file()
    assert app.store.one('SELECT run_id FROM media WHERE source_key=?', ('new',))['run_id'] == second


@pytest.mark.parametrize('first_name,second_name', [('Botanik', 'Botanik'), ('Cam:Tablo', 'Cam?Tablo'), ('botanik', 'BOTANIK')])
def test_equal_windows_folder_names_do_not_merge_categories(center, first_name, second_name):
    app, account, tmp = center
    _, first = run(app, account, first_name)
    _, second = run(app, account, second_name)
    path, sha = image(tmp)
    a = app.archive.commit(account, 'a', path, sha, first)
    b = app.archive.commit(account, 'b', path, sha, second)
    assert Path(a['path']).parent.name.casefold() != Path(b['path']).parent.name.casefold()
    assert Path(a['path']).exists() and Path(b['path']).exists()


def test_missing_new_category_copy_is_restored_without_touching_old_copy(center):
    app, account, tmp = center
    _, first = run(app, account, 'Botanik')
    _, second = run(app, account, 'Manzara')
    path, sha = image(tmp)
    old = app.archive.commit(account, 'old', path, sha, first)
    new = app.archive.commit(account, 'new', path, sha, second)
    Path(new['path']).unlink()
    known = app.archive.sources(account, ['new'], second)
    assert Path(known['new']['path']).is_file()
    assert Path(old['path']).is_file()


def test_previous_baseline_cannot_be_copied_by_source_lookup(center):
    app, account, tmp = center
    _, first = run(app, account, 'Botanik')
    _, second = run(app, account, 'Manzara')
    path, sha = image(tmp)
    app.archive.commit(account, 'old', path, sha, first)
    row = app.store.one('SELECT recipe FROM runs WHERE id=?', (second,))
    recipe = json.loads(row['recipe']);recipe['baseline_keys'] = ['old']
    with app.store.transaction() as db:
        db.execute('UPDATE runs SET recipe=? WHERE id=?', (json.dumps(recipe), second))
    assert app.bridge_action('/bridge/sources', {'id': account}, {'run_id': second, 'keys': ['old']}) == {'known': {}}
    assert not (app.archive.root / 'Manzara').exists()


def test_pending_archive_retry_gets_the_same_category_directory(center):
    app, account, _ = center
    _, rid = run(app, account, 'Botanik')
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET state='queued' WHERE id=?", (rid,))
        app.engine._command(db, account, rid, 'archive', {'run_id': rid, 'full_scan': True})
    command = app.engine.poll(account)
    assert command['payload']['archive_folder'] == 'Botanik'
    assert command['payload']['flow_name'] == 'Botanik'


def test_media_cleanup_rechecks_physical_archive_instead_of_download_history(center):
    app, account, tmp = center
    _, rid = run(app, account, 'Botanik')
    _, other = run(app, account, 'Manzara')
    path, sha = image(tmp)
    key = 'www.meta.ai/images/downloaded'
    foreign = 'www.meta.ai/images/another-run'
    omitted = 'www.meta.ai/images/not-requested'
    artifact = app.archive.commit(account, key, path, sha, rid)
    app.archive.commit(account, foreign, path, sha, other)
    app.archive.commit(account, omitted, path, sha, rid)
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET state='running' WHERE id=?", (rid,))
        for run_id, source in ((rid, key), (other, foreign), (rid, omitted)):
            owner = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            app.engine.media_cleanup.register(db, owner, json.loads(owner['recipe']), source, source, sha)
        command_id = app.engine._command(db, account, rid, 'cleanup_media',
                                         {'source_keys': [key, foreign], 'scoped_cleanup': True})
        db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (command_id,))
    def authorize(source=key, owner=account):
        return app.bridge_action('/bridge/cleanup-file', {'id': owner},
                                 {'command_id': command_id, 'source_key': source})

    assert authorize() == {'authorized': True}
    with pytest.raises(ValueError, match='kalıcı temizlik kaydı'):
        authorize(foreign)
    with pytest.raises(ValueError, match='etkin temizlik listesi'):
        authorize(omitted)
    with pytest.raises(ValueError, match='bu hesaba ait değil'):
        authorize(owner=app.store.add_account('Başka test hesabı'))
    target = Path(artifact['path'])
    original_stat = target.stat()
    target.write_bytes(bytes(original_stat.st_size))
    os.utime(target, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert authorize() == {'authorized': False}
    target.unlink()
    assert authorize() == {'authorized': False}
    assert not target.exists()
    assert app.bridge_action('/bridge/sources', {'id': account}, {'run_id': rid, 'keys': [key], 'physical': True}) == {'known': {}, 'physical': True}


def test_pausing_a_run_blocks_only_its_scoped_media_authorizations(center):
    app, account, tmp = center
    _, rid = run(app, account, 'Botanik')
    _, other = run(app, account, 'Manzara')
    path, sha = image(tmp)
    for run_id, key in ((rid, 'www.meta.ai/images/paused'), (other, 'www.meta.ai/images/independent')):
        app.archive.commit(account, key, path, sha, run_id)
        with app.store.transaction() as db:
            db.execute("UPDATE runs SET state='queued' WHERE id=?", (run_id,))
            owner = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            app.engine.media_cleanup.register(db, owner, json.loads(owner['recipe']), key, key, sha)
    command = app.engine.poll(account)
    assert command['payload']['run_id'] == rid
    request = {'command_id': command['id'], 'source_key': 'www.meta.ai/images/paused'}
    app.engine.control(rid, 'pause')
    assert app.bridge_action('/bridge/cleanup-file', {'id': account}, request) == {'authorized': False}
    assert app.store.all("SELECT run_id,paused FROM media_cleanup_jobs ORDER BY created") == [
        {'run_id': rid, 'paused': 1}, {'run_id': other, 'paused': 0}]
    app.engine.acknowledge(account, command['id'], {'outcome': 'error'})
    next_cleanup = app.engine.poll(account)
    assert next_cleanup['payload']['run_id'] == other
    assert app.bridge_action('/bridge/cleanup-file', {'id': account}, {
        'command_id': next_cleanup['id'], 'source_key': 'www.meta.ai/images/independent'
    }) == {'authorized': True}
    app.engine.control(rid, 'resume')
    assert app.store.all("SELECT run_id,paused FROM media_cleanup_jobs ORDER BY created") == [
        {'run_id': rid, 'paused': 0}, {'run_id': other, 'paused': 0}]


def test_download_space_hold_preserves_pending_command_and_resumes(center, monkeypatch):
    app, account, _ = center
    _, rid = run(app, account, 'Botanik')
    full = True

    def space(size=None):
        if full:
            raise StorageSpaceUnavailable('Disk bekleniyor.')

    monkeypatch.setattr(app.archive, 'download_space', space)
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET state='queued' WHERE id=?", (rid,))
        command = app.engine._command(db, account, rid, 'archive', {'run_id': rid, 'full_scan': True})
    assert app.engine.poll(account) is None
    assert app.store.one('SELECT state FROM commands WHERE id=?', (command,))['state'] == 'pending'
    assert app.store.one('SELECT detail FROM runs WHERE id=?', (rid,))['detail'] == 'Disk bekleniyor.'
    full = False
    assert app.engine.poll(account)['id'] == command
    assert app.engine.acknowledge(account, command, {'outcome': 'storage_wait', 'detail': 'Disk bekleniyor.'})['accepted']
    assert app.store.one('SELECT state,phase FROM runs WHERE id=?', (rid,)) == {'state': 'queued', 'phase': 'archive'}
    assert app.engine.poll(account) is None
    with app.store.transaction() as db:
        db.execute("UPDATE commands SET available=0 WHERE run_id=? AND state='pending'", (rid,))
    retry = app.engine.poll(account)
    assert retry['id'] != command and retry['kind'] == 'archive'
