import os

from meta_ai_center.archive import Archive, file_hash
from meta_ai_center.engine import Engine
from meta_ai_center.product_pipeline import AdaptiveLimit

from test_background_edit_engine import advance_to_send
from test_cell_product_pipeline import begin_cells
from test_product_pilot import pilot
from test_product_quality import photo
from test_series_mode import confirmed_cleanup


def test_profile_can_start_next_cell_while_quality_is_durable(pilot, tmp_path, monkeypatch):
    mode, account, _, _, _, _, items = begin_cells(pilot, tmp_path, monkeypatch, ([1, 2],))
    engine = mode.center.engine
    send = advance_to_send(engine, account, items[0]['reference_id'])
    run = send['payload']['run_id']
    identity = {'id': account}
    key = 'scontent.example.fbcdn.net/v/t1.1/first-image.png'
    mode.center.bridge_action('/bridge/result', identity, {'command_id': send['id'], 'result': {
        'outcome': 'ok', 'message_confirmed': True, 'response_complete': True,
        'target_message_id': 'first', 'chat_url': 'https://www.meta.ai/prompt/first', 'output_key': key,
    }})
    save = engine.poll(account)
    assert engine.poll(account)['id'] == save['id']
    result = tmp_path / 'result.png'
    sha = photo(result, 'wheat')
    engine.archive.commit(account, 'edit:' + run, result, sha, run, edit_command_id=save['id'])
    reply = {'command_id': save['id'], 'result': {'outcome': 'ok', 'sha256': sha, 'output_key': key}}
    assert mode.center.bridge_action('/bridge/result', identity, reply)['accepted']
    assert mode.center.bridge_action('/bridge/result', identity, reply)['replayed']
    assert mode.store.one('SELECT state FROM runs WHERE id=?', (run,))['state'] == 'quality'
    cleanup = engine.poll(account)
    assert cleanup['kind'] == 'cleanup_media'
    assert cleanup['payload']['run_id'] == run
    confirmed_cleanup(mode.center, account, cleanup, [key])
    assert engine.poll(account)['payload']['run_id'] == items[1]['run_id']
    assert engine.poll(account)['payload']['run_id'] != run
    assert mode.store.one('SELECT state FROM runs WHERE id=?', (run,))['state'] == 'quality'

    mode.center.engine = Engine(mode.store)
    mode.center.engine.archive = engine.archive
    mode.center.engine.finish_cell_quality(mode.center.engine.next_cell_quality())
    assert mode.store.one('SELECT verdict FROM pilot_quality_attempts WHERE run_id=?', (run,)) == {'verdict': 'pass'}
    assert mode.store.one('SELECT status FROM pilot_items WHERE run_id=?', (run,)) == {'status': 'approved'}


def test_concurrency_drops_on_growing_latency_and_recovers():
    limit = AdaptiveLimit(8, 45)
    limit.observe(30, configured=4)
    limit.observe(62, configured=4)
    limit.observe(63, configured=4)
    assert limit.limit(4) == 3
    limit.observe(1, blocked=True, configured=4)
    assert limit.limit(4) == 2
    for _ in range(8):
        limit.observe(30, configured=4)
    assert limit.limit(4) == 3


def test_concurrent_archive_publish_accepts_verified_existing_bytes(tmp_path, monkeypatch):
    source = tmp_path / 'incoming.png'
    sha = photo(source, 'white')
    destination = tmp_path / 'archive' / 'copy.png'
    replace = os.replace

    def concurrently_published(staging, target):
        replace(staging, target)
        raise PermissionError('The other profile opened the file.')

    monkeypatch.setattr(os, 'replace', concurrently_published)
    Archive._copy_file(source, destination, sha)
    assert file_hash(destination) == sha
