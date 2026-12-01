"""Local Excel throughput measurements. External replies and uploads in this runner are synthetic."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
import psutil

from meta_ai_center.archive import Archive, file_hash
from meta_ai_center.product_pipeline import PREFETCH_PER_PROFILE
from meta_ai_center.server import Center
from meta_ai_center.store import encode
from test_product_quality import photo


URL = 'https://sentetik.example.test'
BASE = Path(__file__).resolve().parents[1]


class Measurements:
    def __init__(self, folder, extra_memory=lambda: 0):
        self.start = time.time()
        self.folder = folder
        self.extra_memory = extra_memory
        self.stages = defaultdict(lambda: dict(samples=0, cells=0, queue_s=0, active_s=0, max_queue_s=0))
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.peak_ram = self.peak_disk = 0
        self.process = psutil.Process()
        self.thread = threading.Thread(target=self.sample, daemon=True)
        self.thread.start()

    def sample(self):
        while not self.stop.is_set():
            self.peak_ram = max(self.peak_ram, self.process.memory_info().rss + self.extra_memory())
            sizes = []
            for path in self.folder.rglob('*'):
                try:
                    if path.is_file():
                        sizes.append(path.stat().st_size)
                except FileNotFoundError:
                    continue
            self.peak_disk = max(self.peak_disk, sum(sizes))
            self.stop.wait(0.2)

    def stage(self, stage, queued, started, finished, count=1):
        with self.lock:
            row = self.stages[stage]
            row['samples'] += 1
            row['cells'] += count
            wait = max(0, started - queued)
            row['queue_s'] += wait
            row['active_s'] += max(0, finished - started)
            row['max_queue_s'] = max(row['max_queue_s'], wait)

    def finish(self):
        self.stop.set()
        self.thread.join()
        return {
            'peak_ram_bytes': self.peak_ram, 'peak_test_disk_bytes': self.peak_disk,
            'stages': {stage: {**row, 'mean_queue_s': row['queue_s']/row['samples'],
                                'mean_active_s': row['active_s']/row['samples']}
                       for stage, row in self.stages.items()},
        }


def wait_for(predicate, seconds=120):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise TimeoutError("Yerel ölçümün beklediği aşama tamamlanmadı.")


def workbook(path, rows):
    book = Workbook(write_only=True)
    sheet = book.create_sheet('Katalog')
    sheet.append(['Stok Kodu', 'Barkod', *[f'Görsel {slot}' for slot in range(1, 9)], 'Fiyat'])
    for number in range(rows):
        sheet.append([f'SKU-{number:05}', f'{number:08}', *[f'{URL}/kaynak/{slot % 2}.png' for slot in range(8)], 27])
    book.save(path)
    book.close()


def link_for(cell):
    return f'{URL}/sonuc/{cell}.png'


def fake_link(item, path):
    assert item['cell_jobs'] and path.is_file()
    return link_for(item['cell']), encode({'test': True, 'hucre': item['cell'], 'sha256': item['result_sha']})


def new_center(folder, profiles):
    center = Center(BASE, folder / 'data')
    center.pilot.setup()
    center.download_root = folder / 'downloads'
    center.download_root.mkdir()
    center.archive = center.engine.archive = Archive(center.store, folder / 'archive', [center.download_root])
    center.store.set_setting('production_profiles', profiles)
    accounts = [center.store.add_account(f'Sentetik profil {index+1}') for index in range(profiles)]
    with center.store.transaction() as db:
        db.executemany("UPDATE accounts SET state='ready',token_hash=? WHERE id=?", ((account, account) for account in accounts))
    return center, accounts


def close_center(center, queues):
    center.stop.set()
    center.pilot.wake.set()
    queues.join(5)
    wait_for(lambda: not center.pilot.busy(), 30)
    center.pilot.close()
    center.store.close()


def synthetic_browser(center, account, output, result_sha, count, measurement, provider_delay):
    """Exercise the bridge, including upload proof, save receipt and the background quality queue."""
    identity = {'id': account}
    processed = 0
    browser_start = {}
    while processed < count:
        command = wait_for(lambda: center.bridge_action('/bridge/poll', identity, {})['command'])
        kind, payload = command['kind'], command['payload']
        run = payload['run_id']
        result = {'outcome': 'ok'}
        if kind == 'open_chat':
            queued = center.store.one('SELECT created FROM runs WHERE id=?', (run,))['created']
            browser_start[run] = (queued, time.time())
            result.update(empty_chat=True)
        elif kind == 'upload_reference':
            result.update(attached_sha256=payload['reference_id'])
        elif kind == 'send_edit':
            started = time.time()
            time.sleep(provider_delay)
            finished = time.time()
            result.update(message_confirmed=True, response_complete=True, provider_wait_ms=round((finished-started)*1000),
                          target_message_id=run + '_1_user', chat_url='https://www.meta.ai/prompt/' + run, output_key=run)
            measurement.stage('synthetic_provider', started, started, finished)
        else:
            assert kind == 'save_edit', command
            artifact = center.bridge_action('/bridge/commit', identity, {
                'filename': str(output), 'source_key': 'edit:' + run, 'run_id': run,
                'command_id': command['id'], 'sha256': result_sha,
            })['artifact']
            assert artifact['sha256'] == result_sha
            result.update(output_key=payload['output_key'], sha256=result_sha)
            processed += 1
        assert center.bridge_action('/bridge/result', identity, {'command_id': command['id'], 'result': result})['accepted']
        if kind == 'save_edit':
            measurement.stage('browser', *browser_start.pop(run), time.time())


def first_link(center, batch):
    return center.store.one("SELECT 1 FROM pilot_items WHERE batch_id=? AND status='linked' LIMIT 1", (batch,))


def seed_verified_links(center, batch, account):
    """Supply synthetic provider receipts to the SQLite-to-workbook load scenario."""
    start = time.time()
    position = 0
    saved = 0
    while (rows := center.store.all("""SELECT rowid,id,cell,run_id,assigned_account FROM pilot_items
        WHERE batch_id=? AND status!='linked' AND rowid>? ORDER BY rowid LIMIT 1024""", (batch, position))):
        position = rows[-1]['rowid']
        with center.store.transaction() as db:
            for item in rows:
                run_id = item['run_id'] or item['id']
                if item['run_id']:
                    db.execute("UPDATE runs SET state='completed',updated=? WHERE id=?", (time.time(), run_id))
                else:
                    db.execute("""INSERT INTO runs(id,account_id,recipe,state,phase,created,updated)
                        VALUES(?,?,?,'completed','edit_save',?,?)""",
                        (run_id, item['assigned_account'] or account, '{}', start, start))
                db.execute("""INSERT INTO pilot_quality_attempts(item_id,attempt,run_id,verdict,reason)
                    VALUES(?,1,?,'pass','Sentetik sağlayıcı kaydı')""", (item['id'], run_id))
                db.execute("""UPDATE pilot_items SET run_id=?,status='linked',link=?,receipt=? WHERE id=?""",
                           (run_id, link_for(item['cell']), encode({'test': True, 'hucre': item['cell']}), item['id']))
                saved += 1
    return saved, time.time() - start


def verify_workbook(path, rows):
    with path.open('rb') as stream:
        book = load_workbook(stream, read_only=True)
        try:
            count = 0
            for row, cells in enumerate(book['Katalog'].iter_rows(min_row=2, values_only=True), 2):
                assert cells[0] == f'SKU-{row-2:05}' and cells[1] == f'{row-2:08}' and cells[10] == 27
                for column, link in zip('CDEFGHIJ', cells[2:10]):
                    assert link == link_for(column + str(row)), (column, row, link)
                    count += 1
            assert count == rows * 8, count
        finally:
            book.close()
    return count


def scenario(folder, rows, profiles, *, load=False):
    folder.mkdir(parents=True)
    source = folder / 'kaynak.xlsx'
    workbook(source, rows)
    before = file_hash(source)
    center, accounts = new_center(folder, profiles)
    source_photo = folder / 'kaynak.png'
    photo(source_photo, 'white')
    output = center.download_root / 'saglayici.png'
    result_sha = photo(output, 'wheat')
    fetches = []
    first_source_release = threading.Event()
    fast_dispatched_before_slow = None

    def fetch(url):
        fetches.append(url)
        if load and url.endswith('/0.png') and not first_source_release.wait(60):
            raise TimeoutError('Sentetik yavaş kaynak zamanında serbest bırakılmadı.')
        return source_photo.read_bytes()

    measurements = Measurements(folder)
    center.pilot.measure = measurements.stage
    queues = threading.Thread(target=center.pilot.run_queues, daemon=True)
    with (
        patch('meta_ai_center.product_pilot.fetch_public_image', fetch),
        patch('meta_ai_center.product_pilot.upload_result', fake_link),
        patch.object(center, 'component_available', return_value=True),
    ):
        queues.start()
        try:
            batch_data = center.pilot.import_path(source.name, source, cell_jobs=True)
            imported = time.time()
            batch = batch_data['batch_id']
            assert batch_data['count'] == 8 * rows
            facts = center.store.one("""SELECT COUNT(*) AS cells,COUNT(DISTINCT sku) AS listings,
                COUNT(DISTINCT id) AS distinct_jobs FROM pilot_items WHERE batch_id=?""", (batch,))
            assert (facts['listings'], facts['distinct_jobs']) == (rows, 8 * rows)
            center.pilot.start(batch, accounts[0], 'Fon değiştir', account_ids=accounts)
            if load:
                fast = wait_for(lambda: center.store.one("""SELECT assigned_account FROM pilot_items
                    WHERE status='submitted' AND url LIKE '%/1.png' ORDER BY rowid LIMIT 1"""))
                first = wait_for(lambda: center.bridge_action('/bridge/poll', {'id': fast['assigned_account']}, {})['command'])
                assert first['kind'] == 'open_chat'
                first_source = center.store.one("SELECT url FROM pilot_items WHERE run_id=?", (first['payload']['run_id'],))
                fast_dispatched_before_slow = first_source['url'].endswith('/1.png') and center.store.one(
                    "SELECT COUNT(*) AS n FROM pilot_items WHERE status='submitted' AND url LIKE '%/0.png'")['n'] == 0
                assert fast_dispatched_before_slow
                first_source_release.set()
                expected_prefetch = PREFETCH_PER_PROFILE * profiles
                active = "SELECT COUNT(*) AS n FROM runs WHERE state IN ('queued','running')"
                wait_for(lambda: center.store.one(active)['n'] >= expected_prefetch)
                ready = center.store.one(active)['n']
                assert ready == expected_prefetch
            else:
                ready = None
            sample_cells = profiles * 8 if load else 8 * rows
            with ThreadPoolExecutor(max_workers=profiles) as pool:
                workers = [pool.submit(synthetic_browser, center, account, output, result_sha, sample_cells // profiles,
                                       measurements, .08) for account in accounts]
                wait_for(lambda: first_link(center, batch))
                first_link_seconds = time.time() - measurements.start
                immediate, _, _ = center.pilot.export(batch, 'excel')
                first_excel_seconds = time.time() - measurements.start
                assert immediate.is_file()
                for worker in workers:
                    worker.result()
            wait_for(lambda: center.store.one("SELECT COUNT(*) AS n FROM pilot_items WHERE status='linked'")['n'] >= sample_cells)
            assert center.store.one('SELECT COUNT(DISTINCT chat_id) AS n FROM image_chats')['n'] == sample_cells
            linked_time = time.time()
            bulk_count, bulk_seconds = (0, 0)
            if load:
                # The remaining cells exercise the full durable result/output volume without a model simulation per cell.
                center.stop.set()
                center.pilot.wake.set()
                queues.join(5)
                wait_for(lambda: center.store.one("SELECT status FROM pilot_batches WHERE id=?", (batch,))['status'] == 'started')
                bulk_count, bulk_seconds = seed_verified_links(center, batch, accounts[0])
                center.pilot.write_pending_excel()
            final, _ = center.pilot.output_paths(batch)
            wait_for(lambda: center.store.one("""SELECT 1 FROM pilot_cell_outputs
                WHERE batch_id=? AND saved_version=version AND saved_version>0 AND error=''""", (batch,)))
            final_time = time.time()
            checked = verify_workbook(final, rows)
            assert file_hash(source) == before
            assert center.store.one("SELECT count(*) AS n FROM pilot_items WHERE status='linked'")['n'] == checked
            return {**facts, **measurements.finish(), 'profiles': profiles, 'simulated_browser_cells': sample_cells,
                    'synthetic_ledger_cells': bulk_count, 'ledger_seconds': bulk_seconds,
                    'import_seconds': imported - measurements.start, 'first_link_seconds': first_link_seconds,
                    'first_excel_seconds': first_excel_seconds, 'final_excel_seconds': final_time - measurements.start,
                    'browser_to_link_cells_per_hour': sample_cells*3600/(linked_time-imported),
                    'verified_excel_cells_per_hour': checked*3600/(final_time-measurements.start),
                    'prefetch_jobs': ready, 'ready_before_slow_source': fast_dispatched_before_slow,
                    'source_fetches': len(fetches), 'verified_cells': checked,
                    'original_unchanged': True, 'final_workbook': str(final)}
        finally:
            first_source_release.set()
            measurements.finish()
            close_center(center, queues)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('folder', type=Path)
    parser.add_argument('--scale', action='store_true')
    parser.add_argument('--profiles', type=int, nargs='+', default=[1, 2, 4])
    args = parser.parse_args()
    root = args.folder.resolve()
    root.mkdir(parents=True, exist_ok=True)
    rows = 15000 if args.scale else 6
    for profiles in args.profiles:
        result = scenario(root / f'{rows}_ilan_{profiles}_profil', rows, profiles, load=args.scale)
        report = root / f'{rows}_ilan_{profiles}_profil.json'
        report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(report, flush=True)


if __name__ == '__main__':
    main()
