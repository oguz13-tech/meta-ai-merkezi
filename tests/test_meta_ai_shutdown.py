from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from meta_ai_center.profiles import _owned_profile_pids
from meta_ai_center.engine import Engine
from meta_ai_center.server import make_server
from meta_ai_center.store import encode, uid


@pytest.fixture
def app(tmp_path):
    center, server = make_server(Path(__file__).resolve().parents[1], tmp_path, 0)
    center.lifecycle.profile_closer = lambda: []
    center.lifecycle.drain_timeout = 0.05
    center.lifecycle.profile_timeout = 0.05
    yield center, server
    if center.lifecycle.closing:
        assert center.lifecycle.done.wait(3)
    center.stop.set()
    server.server_close()
    center.store.close()


def job(center):
    account = center.store.add_account('Shutdown fixture')
    center.store.pair(center.store.pairing(account))
    with center.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    recipe = {'reference_id': 'fixture', 'prompts': ['one', 'two', 'three', 'more'], 'batch_size': 20, 'max_cycles': 0}
    run = center.engine.start(recipe, [account])[0]
    return account, run


def test_stop_all_preserves_jobs_and_prevents_next_dispatch(app):
    center, _ = app
    account, run = job(center)
    pending = center.engine.poll(account)
    paused = center.ui_action('/ui/stop-all', {})
    assert paused['runs_paused'] == 1
    # In-flight commands keep the same id, rather than being sent twice.
    assert center.engine.poll(account)['id'] == pending['id']
    center.engine.acknowledge(account, pending['id'], {'outcome':'ok','scan_reason':'end-observed','source_keys':[],'empty_confirmed':True})
    assert center.engine.poll(account) is None
    assert center.store.one('SELECT state,phase FROM runs WHERE id=?', (run,)) == {'state':'paused','phase':'open'}
    assert not center.lifecycle.closing


def test_stopped_enrollment_never_dispatches_its_pending_signup(app):
    center, _ = app
    account, _ = job(center)
    eid = uid()
    with center.store.transaction() as db:
        command = center.engine._command(db, account, None, 'signup', {})
        db.execute("INSERT INTO enrollment(id,target,state,created) VALUES(?,1,'running',?)", (eid,time.time()))
    center.store.set_setting('enrollment_'+eid, {'current': {'command_id':command}})
    center.ui_action('/ui/stop-all', {})
    assert center.engine.poll(account) is None
    assert center.store.one('SELECT state FROM commands WHERE id=?', (command,))['state'] == 'pending'


def test_closing_and_reopening_the_panel_keeps_the_worker_running(app):
    center, _ = app
    account, run = job(center)
    first = center.engine.poll(account)
    center.ui_action('/ui/panel-close', {'draft': {'flow_name': 'Kabul akışı'}})
    center.engine.acknowledge(account, first['id'], {'outcome':'ok','scan_reason':'end-observed',
                                                     'source_keys':[],'empty_confirmed':True})
    next_step = center.engine.poll(account)
    assert next_step['id'] != first['id'] and next_step['payload']['run_id'] == run
    assert center.ui_action('/ui/panel-ping', {})['lifecycle']['closing'] is False
    assert center.store.setting('draft')['flow_name'] == 'Kabul akışı'


def test_worker_dispatches_before_any_panel_connects(app):
    center, server = app
    center.lifecycle.arm(server)
    account, run = job(center)
    assert center.engine.poll(account)['payload']['run_id'] == run
    assert center.lifecycle.state()['closing'] is False


@pytest.mark.parametrize('kind', ['send_prompt','observe_prompt','archive'])
def test_shutdown_preserves_unresolved_command_for_the_same_browser_journal(app, kind):
    center, _ = app
    account, run = job(center)
    with center.store.transaction() as db:
        command = center.engine._command(db, account, run, kind, {'text':'more'})
        db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (command,))
        db.execute("UPDATE runs SET state='running',phase=? WHERE id=?", ('repeat' if kind!='archive' else 'archive',run))
    center.lifecycle.request_shutdown()
    assert center.lifecycle.done.wait(3)
    assert center.store.one('SELECT state FROM commands WHERE id=?', (command,))['state'] == 'dispatched'
    assert center.engine.poll(account) is None
    row = center.store.one('SELECT state FROM runs WHERE id=?', (run,))
    assert row['state'] == 'running'
    assert center.store.one('SELECT COUNT(*) AS n FROM commands')['n'] == 1
    with pytest.raises(ValueError, match='kapanıyor'):
        center.ui_action('/ui/start', {'recipe':{},'account_ids':[]})
    reopened = Engine(center.store)
    reopened.resume()
    if kind == 'send_prompt':
        assert reopened.poll(account, recovery_protocol=False) is None
    assert reopened.poll(account, recovery_protocol=True)['id'] == command


def test_shutdown_waits_for_acknowledgement_then_preserves_next_phase(app):
    center, _ = app
    account, run = job(center)
    command = center.engine.poll(account)
    center.lifecycle.drain_timeout = 1
    center.lifecycle.request_shutdown()
    assert center.engine.poll(account)['id'] == command['id']
    center.engine.acknowledge(account,command['id'],{'outcome':'ok','scan_reason':'end-observed','source_keys':[],'empty_confirmed':True})
    assert center.lifecycle.done.wait(3)
    assert center.store.one('SELECT state,phase FROM runs WHERE id=?',(run,)) == {'state':'running','phase':'open'}
    assert center.engine.poll(account) is None


def test_shutdown_endpoint_requires_auth_and_local_origin(app):
    center, server = app
    center.lifecycle.arm(server)
    worker = threading.Thread(target=server.serve_forever,daemon=True)
    worker.start()
    def request(headers):
        req=Request(center.url+'/ui/shutdown',data=b'{}',headers={'Content-Type':'application/json',**headers})
        with urlopen(req,timeout=3) as response:return json.load(response)
    try:
        with pytest.raises(HTTPError) as denied:
            request({})
        assert denied.value.code == 401 and not center.lifecycle.closing
        with pytest.raises(HTTPError) as denied:
            request({'Authorization':'Bearer '+center.ui_key,'Origin':'https://foreign.invalid'})
        assert denied.value.code == 403 and not center.lifecycle.closing
        assert request({'Authorization':'Bearer '+center.ui_key})['lifecycle']['closing']
        worker.join(3)
        assert not worker.is_alive()
    finally:
        if worker.is_alive():
            server.shutdown()


def test_repeated_shutdown_is_idempotent(app):
    center, _ = app
    calls = []
    center.lifecycle.profile_closer = lambda: calls.append(True)
    for _ in range(3):
        center.ui_action('/ui/shutdown', {})
    assert center.lifecycle.done.wait(3)
    assert calls == [True]
    assert len(center.store.all("SELECT seq FROM events WHERE kind='shutdown'")) == 1
    with pytest.raises(ValueError, match='kapanıyor'):
        center.ui_action('/ui/panel-ping', {})


def test_profile_closure_never_selects_personal_chrome_or_other_apps(tmp_path):
    executable = tmp_path/'chrome.exe'
    owned = tmp_path/'data'
    profile = owned/'profiles'/('a'*32)
    rows = [
        {'ProcessId':1,'ExecutablePath':str(executable),'CommandLine':f'chrome "--user-data-dir={profile}"'},
        {'ProcessId':2,'ExecutablePath':str(executable),'CommandLine':f'chrome --user-data-dir="{tmp_path / "Personal Chrome"}"'},
        {'ProcessId':3,'ExecutablePath':str(executable),'CommandLine':f'chrome --type=renderer --user-data-dir="{profile}"'},
        {'ProcessId':4,'ExecutablePath':str(tmp_path/'other.exe'),'CommandLine':f'other --user-data-dir="{profile}"'},
        {'ProcessId':5,'ExecutablePath':str(executable),'CommandLine':f'chrome --user-data-dir="{owned / "profiles/not-an-account"}"'},
    ]
    assert _owned_profile_pids(rows,owned,executable) == [1]
