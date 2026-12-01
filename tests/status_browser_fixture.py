"""Local UI acceptance fixture. No mail, Meta requests or enrollment workers."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meta_ai_center.engine import Engine
from meta_ai_center.server import make_server
from meta_ai_center.store import uid


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--recovery', action='store_true')
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    (args.data / 'panel.key').write_text('local-status-fixture', encoding='utf8')
    center, server = make_server(Path(__file__).resolve().parents[1], args.data, 0)
    store = center.store

    def seed(label, state, target):
        account = store.add_account(label, 'fixture@example.invalid')
        job = uid()
        with store.transaction() as db:
            command = Engine._command(db, account, None, 'signup', {})
            db.execute('INSERT INTO enrollment(id,target,state,detail,created) VALUES(?,?,?,?,?)',
                       (job, target, state, 'Yerel arayüz testi; gerçek hesap açılmaz.', time.time()))
            store.set_setting('enrollment_' + job, {'current': {'account_id': account, 'command_id': command}})
            if state == 'paused':
                db.execute("UPDATE commands SET state='dispatched' WHERE id=?", (command,))
        center.engine.poll(account)
        return job, account, command

    success_job, success_account, success_command = seed('TEST · Doğrulanmış sonuç', 'paused', 1)
    center.engine.acknowledge(success_account, success_command, {'outcome': 'ok', 'session_confirmed': True})
    waiting_job, waiting_account, waiting_command = seed('TEST · Değişmeyen ekran', 'running', 3)
    diagnostic = {'page': 'https://fixture.invalid/', 'heading': 'Yerel bekleme testi', 'inputs': [], 'buttons': ['Devam']}
    center.enrollments.status.observe(waiting_account, waiting_command, diagnostic, now=time.time() - 120)
    if args.recovery:
        with store.transaction() as db:
            db.execute('UPDATE accounts SET profile=?,seen=? WHERE id=?',
                       (str(args.data / 'fake-profile'), time.time() - 120, waiting_account))

    original_action = center.ui_action

    def only_safe_action(path, data):
        if args.recovery and path == '/ui/profile':
            if data.get('account_id') != waiting_account:
                raise ValueError('Yanlış test profili.')
            with store.transaction() as db:
                db.execute('UPDATE accounts SET seen=? WHERE id=?', (time.time(), waiting_account))
            with (args.data / 'recovery-calls.jsonl').open('a', encoding='utf8') as log:
                log.write(json.dumps(data) + '\n')
            return {'connected': True, 'profile': str(args.data / 'fake-profile')}
        if path == '/ui/enroll-control' and data.get('action') == 'pause':
            return original_action(path, data)
        raise ValueError('Bu yalıtılmış testte yalnız duraklatma kullanılabilir.')

    center.ui_action = only_safe_action
    bootstrap = {'url': center.url, 'success_job': success_job, 'waiting_job': waiting_job, 'waiting_account': waiting_account}
    (args.data / 'bootstrap.json').write_text(json.dumps(bootstrap), encoding='utf8')

    def heartbeat():
        while not (args.data / 'STOP').exists():
            if not args.recovery:
                with store.transaction() as db:
                    db.execute('UPDATE accounts SET seen=? WHERE id=?', (time.time(), waiting_account))
                center.engine.heartbeat(waiting_account, waiting_command)
                center.enrollments.status.observe(waiting_account, waiting_command, diagnostic)
            time.sleep(0.5)
        server.shutdown()

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
        store.close()


if __name__ == '__main__':
    main()
