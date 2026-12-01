from __future__ import annotations

import threading
import time
import pytest

from meta_ai_center.engine import Engine
from meta_ai_center.enrollment import Enrollment
from meta_ai_center.store import Store
from meta_ai_center.grabmail import GrabMail
from datetime import datetime, timezone


def wait_until(predicate, timeout=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError('Hazırlama işi beklenen duruma gelmedi.')


def test_grabmail_reads_confirmation_when_mime_header_splits_turkish_words(tmp_path):
    store = Store(tmp_path / 'mail.sqlite3')
    now = time.time()
    received = datetime.fromtimestamp(now, timezone.utc).isoformat()
    summary = {'id': 'confirmation', 'from': 'notification@email.meta.com',
               'date': received, 'subject': 'Yeni Meta hesab ınız için e-pos ta adresinizi o naylayın',
               'preview': 'Lütfen aşağıdaki onay kodunu girerek e-posta adresinizi onaylayın.'}
    calls = []
    def transport(url):
        calls.append(url)
        if '/mailbox?' in url:
            return {'messages': [summary]}, {}
        return {'from': summary['from'], 'to': 'ours@grabmail.io', 'date': received,
                'subject': summary['subject'], 'text': 'Onay kodu: 123456'}, {}
    mail = GrabMail(store, transport)
    assert mail.candidate_code('ours@grabmail.io', now) is None
    assert store.setting('grabmail_candidate_ours@grabmail.io')['id'] == 'confirmation'
    mail.next_request = 0
    assert mail.candidate_code('ours@grabmail.io', now) == '123456'
    assert len(calls) == 2
    store.close()


def test_enrollment_resume_keeps_same_account_and_command(tmp_path):
    store = Store(tmp_path / 'pool.sqlite3')
    engine = Engine(store)
    stop = threading.Event()
    opened = []
    class Mail:
        calls = 0
        def create(self, domain):
            self.calls += 1
            return 'test' + str(self.calls) + '@' + domain
    mail = Mail()
    manager = Enrollment(store, engine, mail, opened.append, stop)
    manager.poll_seconds = 0.01
    enrollment_id = manager.start(1, 'grabmail.io', auto_identity=True)
    wait_until(lambda: len(opened) == 1)
    current = store.setting('enrollment_' + enrollment_id)['current']
    stop.set()
    wait_until(lambda: not manager.lock.locked())
    assert store.one('SELECT state FROM enrollment')['state'] == 'paused'
    next_stop = threading.Event()
    def resume_profile(account_id):
        assert account_id == current['account_id']
        command = engine.poll(account_id)
        assert command['id'] == current['command_id']
        engine.acknowledge(account_id, command['id'], {'outcome': 'ok', 'session_confirmed': True})
    resumed = Enrollment(store, engine, mail, resume_profile, next_stop)
    resumed.poll_seconds = 0.01
    resumed.resume(enrollment_id)
    wait_until(lambda: not resumed.lock.locked())
    row = store.one('SELECT * FROM enrollment')
    assert row['state'] == 'completed'
    assert row['created_count'] == 1
    assert mail.calls == 1
    assert store.one('SELECT COUNT(*) AS n FROM accounts')['n'] == 1
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    store.close()


def test_identity_is_adult_and_persistent_in_command(tmp_path):
    from datetime import date
    for _ in range(20):
        name, birthday = Enrollment.identity({'auto_identity': True})
        assert len(name.split()) == 2
        assert date.fromisoformat(birthday) < date(2000, 1, 1)


@pytest.mark.parametrize('outcome', ['error', 'challenge'])
def test_explicit_resume_retries_signup_in_same_profile(tmp_path, outcome):
    store = Store(tmp_path / 'pool.sqlite3')
    engine = Engine(store)
    class Mail:
        calls = 0
        def create(self, domain):
            self.calls += 1
            return 'same@' + domain
    mail = Mail()
    manager = Enrollment(store, engine, mail, lambda account_id: None, threading.Event())
    manager.poll_seconds = 0.01
    enrollment_id = manager.start(1, 'grabmail.io', auto_identity=True)
    wait_until(lambda: bool(store.setting('enrollment_' + enrollment_id)['current']))
    current = store.setting('enrollment_' + enrollment_id)['current'].copy()
    command = engine.poll(current['account_id'])
    engine.acknowledge(current['account_id'], command['id'], {'outcome': outcome, 'detail': 'fixture stopped'})
    wait_until(lambda: not manager.lock.locked())
    assert store.one('SELECT state FROM enrollment')['state'] == 'review'
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    manager.resume(enrollment_id)
    wait_until(lambda: store.setting('enrollment_' + enrollment_id)['current']['command_id'] != command['id'])
    retried = engine.poll(current['account_id'])
    assert retried['payload']['resume_from'] == command['id']
    engine.acknowledge(current['account_id'], retried['id'], {'outcome': 'ok', 'session_confirmed': True})
    wait_until(lambda: not manager.lock.locked())
    assert store.one('SELECT state FROM enrollment')['state'] == 'completed'
    assert mail.calls == 1
    assert store.one('SELECT COUNT(*) AS n FROM accounts')['n'] == 1
    store.close()


def test_unpaired_profile_reconnect_reuses_account_email_and_command(tmp_path):
    store = Store(tmp_path / 'reconnect.sqlite3')
    engine = Engine(store)
    class Mail:
        calls = 0
        def create(self, domain):
            self.calls += 1
            return 'one@' + domain
    mail, opened = Mail(), []
    def open_profile(account_id):
        opened.append(account_id)
        if len(opened) == 2:
            command = engine.poll(account_id)
            engine.acknowledge(account_id, command['id'], {'outcome': 'ok', 'session_confirmed': True})
    manager = Enrollment(store, engine, mail, open_profile, threading.Event())
    manager.poll_seconds = 0.005
    manager.profile_retry_seconds = 0.01
    manager.profile_connect_timeout = 0.3
    manager.start(1, 'grabmail.io', auto_identity=True)
    wait_until(lambda: not manager.lock.locked())
    assert len(opened) == 2 and len(set(opened)) == 1 and mail.calls == 1
    assert store.one('SELECT COUNT(*) AS n FROM accounts')['n'] == 1
    assert store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    assert store.one('SELECT state,created_count FROM enrollment') == {'state': 'completed', 'created_count': 1}
    store.close()


def test_dispatched_registration_is_not_reopened_by_connection_retry(tmp_path):
    store = Store(tmp_path / 'dispatched.sqlite3')
    engine = Engine(store)
    class Mail:
        def create(self, domain): return 'one@' + domain
    opened, dispatched = [], []
    def open_profile(account_id):
        opened.append(account_id)
        dispatched.append(engine.poll(account_id))
    manager = Enrollment(store, engine, Mail(), open_profile, threading.Event())
    manager.poll_seconds = 0.005
    manager.profile_retry_seconds = 0.01
    manager.profile_connect_timeout = 0.02
    manager.start(1, 'grabmail.io', auto_identity=True)
    wait_until(lambda: bool(dispatched))
    time.sleep(0.06)
    assert len(opened) == 1
    engine.acknowledge(opened[0], dispatched[0]['id'], {'outcome': 'ok', 'session_confirmed': True})
    wait_until(lambda: not manager.lock.locked())
    assert store.one('SELECT state FROM enrollment')['state'] == 'completed'
    store.close()

def test_pause_before_worker_does_not_start_registration(tmp_path):
    store = Store(tmp_path / 'pause-first.sqlite3')
    manager = Enrollment(store, Engine(store), None, None, threading.Event())
    pending = []
    manager._spawn = pending.append
    identifier = manager.start(1, 'grabmail.io', auto_identity=True)
    manager.pause(identifier)
    manager._work(pending.pop())
    assert store.one('SELECT state FROM enrollment')['state'] == 'paused'
    assert not store.all('SELECT id FROM accounts')
    assert not store.all('SELECT id FROM commands')
    store.close()


def test_resume_unknown_signup_checks_existing_profile_without_creating_again(tmp_path):
    store = Store(tmp_path / 'uncertain.sqlite3')
    engine = Engine(store)
    opened = []
    manager = Enrollment(store, engine, None, opened.append, threading.Event())
    pending = []
    manager._spawn = pending.append
    identifier = manager.start(1, 'grabmail.io', auto_identity=True)
    account = store.add_account('Mevcut test hesabı')
    with store.transaction() as db:
        old = engine._command(db, account, None, 'signup', {})
        db.execute("UPDATE commands SET state='uncertain' WHERE id=?", (old,))
        cfg = store.setting('enrollment_' + identifier)
        cfg['current'] = {'account_id':account,'command_id':old}
        store.set_setting('enrollment_' + identifier, cfg)
    manager._work(pending.pop())
    result = store.one('SELECT state,detail FROM enrollment')
    assert result['state'] == 'review' and 'oturumu kontrol' in result['detail']
    assert not opened and len(store.all('SELECT id FROM commands')) == 1
    store.close()
