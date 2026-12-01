"""Real local Chrome/extension bootstrap; all external traffic blocked, no real account."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from meta_ai_center import profiles
from meta_ai_center.server import make_server


def wait_for(predicate, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError('Local profile bootstrap did not complete in time')


def finish_headless_process(process):
    # Headless Chrome can retain its process after chrome.windows.remove()
    # closed every window. The product command must have been acknowledged
    # first; fixture cleanup then stops only the Popen handle created here.
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        process.terminate()
        process.wait(timeout=10)


def main():
    proof = ROOT / 'Merkez_test_kanitlari/otonom10_20261123'
    data = proof / ('local-state-' + str(time.time_ns()))
    center, server = make_server(ROOT, data, port=0)
    original_handler = server.RequestHandlerClass
    counts = {'connect_documents': 0, 'paths': []}

    class SlowFirstDocument(original_handler):
        def do_GET(self):
            counts['paths'].append(urlsplit(self.path).path)
            if urlsplit(self.path).path == '/connect':
                counts['connect_documents'] += 1
                if counts['connect_documents'] == 1:
                    # Simulate an initial document where the extension receiver
                    # cannot start. Only the product's own retry script runs.
                    return self.reply(b'<html><script src="/profile-connect.js" defer></script><body>Local delayed receiver fixture</body></html>', content_type='text/html; charset=utf-8')
            return super().do_GET()

    server.RequestHandlerClass = SlowFirstDocument
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    real_launch, managed, cases = profiles.launch_profile, [], []
    real_popen = subprocess.Popen

    def track_process(args, **kwargs):
        process = real_popen(args, **kwargs)
        if Path(str(args[0])).name.lower() == 'chrome.exe':
            managed.append(process)
        return process

    def isolated_launch(*args):
        return real_launch(*args, browser_args=(
            '--headless=new', '--disable-background-networking',
            '--proxy-bypass-list=127.0.0.1;localhost',
            '--proxy-server=http://127.0.0.1:9',
            '--host-resolver-rules=MAP *.meta.ai ~NOTFOUND,MAP auth.meta.com ~NOTFOUND'))

    try:
        with patch('meta_ai_center.server.launch_profile', isolated_launch), patch.object(profiles.subprocess, 'Popen', track_process):
            first_account = None
            for number in range(2):
                account = center.store.add_account(f'LOCAL FIXTURE {number + 1}', f'local-{number}@example.invalid')
                first_account = first_account or account
                before = counts['connect_documents']
                started = time.monotonic()
                before_processes = len(managed)
                center.profile(account)
                process = managed[before_processes]
                wait_for(lambda: center.store.one('SELECT token_hash,seen FROM accounts WHERE id=?', (account,))['seen'])
                row = center.store.one('SELECT token_hash,profile FROM accounts WHERE id=?', (account,))
                metadata = json.loads((Path(row['profile']) / 'meta-ai-profile.json').read_text(encoding='utf-8'))
                assert row['token_hash'] and metadata['developer_mode'] is True
                assert metadata['method'] == 'chrome_profile_configuration_api'
                cases.append({'kind': 'fresh-profile', 'automatic': True,
                              'connect_documents': counts['connect_documents'] - before,
                              'preparation_ms': metadata['preparation_ms'],
                              'connected_ms': round((time.monotonic() - started) * 1000)})
                with center.store.transaction() as db:
                    close = center.engine._command(db, account, None, 'close_profile', {})
                wait_for(lambda: center.store.one('SELECT state FROM commands WHERE id=?', (close,))['state'] == 'finished')
                finish_headless_process(process)
            assert cases[0]['connect_documents'] >= 2, 'Delayed first receiver was not recovered by the product'
            assert cases[1]['connect_documents'] == 1, 'Warm preparation should pair on its first document'

            # A saved profile reopens with its existing extension token and keeps
            # the original preparation timestamp; it is not rebuilt or reset.
            saved = Path(center.store.one('SELECT profile FROM accounts WHERE id=?', (first_account,))['profile'])
            before_metadata = json.loads((saved / 'meta-ai-profile.json').read_text(encoding='utf-8'))
            before_seen = center.store.one('SELECT seen FROM accounts WHERE id=?', (first_account,))['seen']
            before_processes = len(managed)
            center.profile(first_account)
            process = managed[before_processes]
            wait_for(lambda: center.store.one('SELECT seen FROM accounts WHERE id=?', (first_account,))['seen'] > before_seen)
            after_metadata = json.loads((saved / 'meta-ai-profile.json').read_text(encoding='utf-8'))
            assert before_metadata['prepared'] == after_metadata['prepared']
            with center.store.transaction() as db:
                close = center.engine._command(db, first_account, None, 'close_profile', {})
            wait_for(lambda: center.store.one('SELECT state FROM commands WHERE id=?', (close,))['state'] == 'finished')
            finish_headless_process(process)
            cases.append({'kind': 'saved-profile-reopen', 'preparation_reused': True})
        result = {'passed': True, 'kind': 'local real Chromium and extension; external traffic blocked; no real signup', 'cases': cases, 'counts': counts}
    except Exception as error:
        result = {'passed': False, 'error': str(error), 'cases': cases, 'counts': counts}
        raise
    finally:
        for process in managed:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
        center.stop.set()
        server.shutdown()
        server.server_close()
        center.store.close()
        (proof / 'profile-browser-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
