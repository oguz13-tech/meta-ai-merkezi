from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from meta_ai_center.engine import Engine
from meta_ai_center.enrollment import Enrollment
from meta_ai_center.enrollment_status import EnrollmentStatus
from meta_ai_center.store import Store, encode, uid


def seed(store, state='running', target=1):
    account_id = store.add_account('Durum testi')
    enrollment_id = uid()
    with store.transaction() as db:
        command_id = Engine._command(db, account_id, None, 'signup', {})
        db.execute('INSERT INTO enrollment(id,target,state,created) VALUES(?,?,?,?)',
                   (enrollment_id, target, state, time.time()))
        store.set_setting('enrollment_' + enrollment_id, {'current': {'account_id': account_id, 'command_id': command_id}})
        if state == 'paused':
            # This fixture represents a result from a request sent before pause.
            db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (command_id,))
    return enrollment_id, account_id, command_id


def confirm(store, account_id, command_id):
    engine = Engine(store)
    assert engine.poll(account_id)['id'] == command_id
    engine.acknowledge(account_id, command_id, {'outcome': 'ok', 'session_confirmed': True})


def test_success_after_pause_is_counted_once_and_survives_restart(tmp_path):
    path = tmp_path / 'state.sqlite3'
    store = Store(path)
    job, account, command = seed(store, state='paused')
    confirm(store, account, command)
    status = EnrollmentStatus(store)
    for _ in range(3):
        row = status.snapshots()[0]
        assert (row['state'], row['created_count']) == ('completed', 1)
    assert store.one('SELECT COUNT(*) AS n FROM enrollment_receipts')['n'] == 1
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    store.close()
    reopened = Store(path)
    try:
        assert EnrollmentStatus(reopened).snapshots()[0]['created_count'] == 1
    finally:
        reopened.close()


def test_partial_success_preserves_pause_without_dispatching_another_account(tmp_path):
    store = Store(tmp_path / 'partial.sqlite3')
    job, account, command = seed(store, state='paused', target=5)
    confirm(store, account, command)
    row = EnrollmentStatus(store).snapshots()[0]
    assert (row['state'], row['created_count']) == ('paused', 1)
    assert store.one('SELECT COUNT(*) AS n FROM accounts')['n'] == 1
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    store.close()


@pytest.mark.parametrize('result', [None, {'outcome': 'ok'}, {'outcome': 'challenge', 'session_confirmed': True}, {'outcome': 'ok', 'session_confirmed': 'yes'}])
def test_account_label_ready_cannot_substitute_for_confirmed_result(tmp_path, result):
    store = Store(tmp_path / 'unconfirmed.sqlite3')
    job, account, command = seed(store, state='paused')
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
        db.execute("UPDATE commands SET state='finished',result=? WHERE id=?", (encode(result), command))
    assert EnrollmentStatus(store).snapshots()[0]['created_count'] == 0
    store.close()


def test_simultaneous_state_reads_and_result_recording_do_not_double_count(tmp_path):
    store = Store(tmp_path / 'race.sqlite3')
    job, account, command = seed(store)
    confirm(store, account, command)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: EnrollmentStatus(store).reconcile(), range(40)))
    assert store.one('SELECT created_count FROM enrollment WHERE id=?', (job,))['created_count'] == 1
    assert store.one("SELECT COUNT(*) AS n FROM events WHERE kind='enrollment_counted'")['n'] == 1
    store.close()


def test_heartbeat_without_screen_change_is_waiting_not_progress(tmp_path):
    store = Store(tmp_path / 'waiting.sqlite3')
    job, account, command = seed(store)
    Engine(store).poll(account)
    status = EnrollmentStatus(store)
    now = time.time()
    diagnostic = {'page': 'https://auth.meta.com/', 'heading': '', 'inputs': [], 'buttons': ['Devam']}
    status.observe(account, command, diagnostic, now=now)
    for delta in (20, 60, 120):
        Engine(store).heartbeat(account, command)
        with store.transaction() as db:
            db.execute('UPDATE accounts SET seen=? WHERE id=?', (now + delta, account))
        status.observe(account, command, diagnostic, now=now + delta)
    row = status.snapshots(now=now + 120)[0]
    assert row['display_state'] == 'waiting'
    assert row['last_progress_at'] == now
    assert '120 saniye' in row['progress_detail']
    assert store.one('SELECT state FROM commands WHERE id=?', (command,))['state'] == 'dispatched'
    status.observe(account, command, {**diagnostic, 'heading': 'Hesabını onayla'}, now=now + 121)
    assert status.snapshots(now=now + 121)[0]['display_state'] == 'running'
    assert status.snapshots(now=now + 160)[0]['display_state'] == 'offline'
    store.close()


def test_delayed_result_after_worker_pause_is_reconciled_without_resuming(tmp_path):
    store = Store(tmp_path / 'late.sqlite3')
    engine = Engine(store)
    opened = threading.Event()

    class Mail:
        def create(self, domain):
            return 'local-fixture@' + domain

    manager = Enrollment(store, engine, Mail(), lambda _: opened.set(), threading.Event())
    manager.poll_seconds = 0.005
    job = manager.start(1, 'grabmail.io', auto_identity=True)
    assert opened.wait(2)
    current = store.setting('enrollment_' + job)['current']
    assert engine.poll(current['account_id'])['id'] == current['command_id']
    manager.pause(job)
    deadline = time.time() + 2
    while manager.lock.locked() and time.time() < deadline:
        time.sleep(0.005)
    assert not manager.lock.locked()
    confirm(store, current['account_id'], current['command_id'])
    row = manager.status.snapshots()[0]
    assert row['state'] == 'completed' and row['created_count'] == 1
    assert store.one('SELECT COUNT(*) AS n FROM accounts')['n'] == 1
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    store.close()
