import csv
import io
import threading

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from meta_ai_center import product_pilot
from meta_ai_center.archive import Archive
from meta_ai_center.engine import Engine
from meta_ai_center.media_cleanup import MediaCleanup
from meta_ai_center.server import Center

from test_background_edit_engine import advance_to_send
from test_product_pilot import pilot, step
from test_product_quality import photo, saved_turn
from test_series_mode import command, confirmed_cleanup


def begin_cells(pilot, tmp_path, monkeypatch, slots):
    mode, account, tasks = pilot
    book = Workbook()
    sheet = book.active
    sheet.title = 'Katalog'
    sheet.append(['Stok Kodu', 'Barkod', *[f'Görsel {slot}' for slot in range(1, 9)], 'Fiyat'])
    coordinates = []
    for row, slots_in_row in enumerate(slots, start=2):
        sheet[f'A{row}'] = 'AYNI-STOK'
        sheet[f'B{row}'] = '00027'
        sheet[f'K{row}'] = '=1+2'
        for slot in slots_in_row:
            cell = f'{get_column_letter(slot + 2)}{row}'
            coordinates.append(cell)
            sheet[cell] = 'https://source.example.test/original.png'
            sheet[cell].font = Font(bold=True)
    book.create_sheet('Ek Bilgi')['A1'] = 'Koru'
    source = tmp_path / 'orijinal.xlsx'
    book.save(source)
    book.close()
    original = source.read_bytes()
    ref = tmp_path / 'source.png'
    photo(ref, 'white')
    monkeypatch.setattr(product_pilot, 'fetch_public_image', lambda url: ref.read_bytes())
    mode.center.archive = mode.center.engine.archive = Archive(mode.store, tmp_path / 'archive', [tmp_path])
    batch = mode.import_path(source.name, source, cell_jobs=True)
    assert batch['count'] == len(coordinates)
    mode.start(batch['batch_id'], account, 'Fon değiştir')
    step(tasks)
    items = mode.store.all('SELECT * FROM pilot_items ORDER BY rowid')
    assert [item['cell'] for item in items] == coordinates
    assert len({item['id'] for item in items}) == len(coordinates)
    assert len({item['reference_id'] for item in items}) == 1
    return mode, account, tasks, batch['batch_id'], source, original, items


def make_link(row, path):
    assert path.is_file() and row['cell_jobs'] == 1
    return f"https://links.example.test/{row['cell']}.png", 'verified-receipt'


def save_cell(mode, account, ref, tmp_path, turn, defect, *, queue_quality=False):
    source = f'scontent.example.fbcdn.net/v/t1.1/cell-result-{turn}.png'
    run, sha = saved_turn(mode.center.engine, account, ref, tmp_path, turn, defect,
                          output_key=source, queue_quality=queue_quality)
    return run, sha, source


def test_eleven_populated_cells_get_independent_chats_and_exact_exports(pilot, tmp_path, monkeypatch):
    mode, account, tasks, batch, source, original, items = begin_cells(
        pilot, tmp_path, monkeypatch, ([1, 8], [4], range(1, 9)))
    monkeypatch.setattr(product_pilot, 'upload_result', make_link)
    ref = items[0]['reference_id']
    for turn, item in enumerate(items, start=1):
        run, sha, key = save_cell(mode, account, ref, tmp_path, turn, None)
        assert run == item['run_id']
        cleanup = command(mode.center, account, 'cleanup_media')
        assert cleanup['payload']['run_id'] == run
        confirmed_cleanup(mode.center, account, cleanup, [key])
        assert mode.center.archive.for_run(account, sha, run)['sha256'] == sha
        mode.link_approved()
        step(tasks)
        if turn == 1:
            mode.write_pending_excel()
            assert not tasks
            assert not mode.output_paths(batch)[0].exists()
    assert mode.center.engine.poll(account) is None
    assert mode.store.one('SELECT count(DISTINCT chat_id) AS n FROM image_chats')['n'] == 11
    mode.write_pending_excel()
    step(tasks)
    workbook, report = mode.output_paths(batch)
    assert workbook.is_file() and report.is_file()
    result, name, _ = mode.export(batch, 'excel')
    assert name == 'orijinal_sonuc.xlsx'
    assert result.read_bytes() == workbook.read_bytes()
    with io.BytesIO(result.read_bytes()) as stream:
        book = load_workbook(stream)
        for item in items:
            cell = book[item['sheet']][item['cell']]
            assert cell.value == f"https://links.example.test/{item['cell']}.png"
            assert cell.font.bold
        assert book['Katalog']['K2'].value == '=1+2'
        assert book['Ek Bilgi']['A1'].value == 'Koru'
        book.close()
    assert source.read_bytes() == original
    mode.write_pending_excel()
    assert not tasks
    snapshot = mode.snapshot(batch)
    assert snapshot['stats']['successful'] == 11
    assert tuple(snapshot['stats'][key] for key in ('media_downloaded', 'media_deleted', 'media_pending')) == (11,11,0)
    assert snapshot['batch']['finished']


def test_retries_ends_only_failed_cell_and_relinks_without_sending(pilot, tmp_path, monkeypatch):
    mode, account, tasks, batch, source, original, items = begin_cells(
        pilot, tmp_path, monkeypatch, ([1, 2, 3],))
    uploads = []

    def link_once_fails(row, path):
        uploads.append((row['cell'], row['run_id'], row['result_sha']))
        if row['cell'] == 'C2' and sum(cell == 'C2' for cell, *_ in uploads) == 1:
            raise ValueError('Test bağlantısı doğrulanamadı.')
        return make_link(row, path)

    monkeypatch.setattr(product_pilot, 'upload_result', link_once_fails)
    ref = items[0]['reference_id']
    defects = {'C2':iter(('colour',None)), 'D2':iter(('colour','shape','part','absent')), 'E2':iter((None,))}
    for turn in range(1,8):
        upcoming = mode.store.one('''SELECT i.cell FROM pilot_items i JOIN runs r ON r.id=i.run_id
            WHERE i.batch_id=? AND r.account_id=? AND r.state='queued' ORDER BY r.created,r.rowid LIMIT 1''',
            (batch,account))
        defect = next(defects[upcoming['cell']])
        mode.center.engine = Engine(mode.store)
        mode.center.engine.archive = mode.center.archive
        mode.center.engine.media_cleanup = MediaCleanup(mode.center.engine)
        run, sha, key = save_cell(mode, account, ref, tmp_path, turn, defect)
        cleanup = command(mode.center, account, 'cleanup_media')
        confirmed_cleanup(mode.center, account, cleanup, [key])
        assert mode.center.archive.for_run(account, sha, run)['sha256'] == sha
        mode.link_approved()
        if tasks:
            step(tasks)
    assert mode.center.engine.poll(account) is None
    after = mode.snapshot(batch)
    assert [(i['status'], i['quality_attempt_count']) for i in after['items']] == [
        ('link_error', 2), ('quality_skipped', 4), ('linked', 1)]
    assert after['stats']['link_error'] == 1 and after['stats']['skipped'] == 1
    mode.write_pending_excel()
    step(tasks)
    workbook, report = mode.output_paths(batch)
    assert mode.snapshot(batch)['batch']['finished']
    assert 'Test bağlantısı doğrulanamadı.' in report.read_text(encoding='utf-8-sig')
    interim = load_workbook(workbook)
    assert interim['Katalog']['E2'].value == 'https://links.example.test/E2.png'
    interim.close()
    mode.queue_link(items[0]['id'])
    step(tasks)
    mode.write_pending_excel()
    step(tasks)
    assert mode.center.engine.poll(account) is None
    [first_link_c2, retried_link_c2] = [entry for entry in uploads if entry[0] == 'C2']
    assert first_link_c2 == retried_link_c2
    assert mode.store.one("SELECT count(*) AS n FROM commands WHERE kind='send_edit'")['n'] == 7
    assert mode.store.one('SELECT count(DISTINCT chat_id) AS n FROM image_chats')['n'] == 7
    result, _, _ = mode.export(batch, 'excel')
    book = load_workbook(result)
    assert book['Katalog']['D2'].value == 'https://source.example.test/original.png'
    assert book['Katalog']['C2'].value == 'https://links.example.test/C2.png'
    assert book['Katalog']['E2'].value == 'https://links.example.test/E2.png'
    book.close()
    report, _, _ = mode.export(batch, 'report')
    with report.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.reader(stream, delimiter=';'))
    assert rows[1:3] == [['Başarılı', '2'], ['Atlandı', '1']]
    assert rows[-1][:8] == ['orijinal.xlsx', 'Katalog', '2', 'D2', '2', 'AYNI-STOK', '00027', '4']
    assert all(f'{attempt}.' in rows[-1][9] for attempt in range(1, 5))
    assert source.read_bytes() == original


def test_cell_worker_saves_outputs_without_review_or_download(pilot, tmp_path, monkeypatch):
    mode, account, _, batch, _, _, items = begin_cells(pilot, tmp_path, monkeypatch, ([1, 2],))
    engine = mode.center.engine
    reference = items[0]['reference_id']
    first, _, first_key = save_cell(mode, account, reference, tmp_path, 1, None)
    confirmed_cleanup(mode.center, account, command(mode.center, account, 'cleanup_media'), [first_key])
    _, _, second_key = save_cell(mode, account, reference, tmp_path, 2, None)
    confirmed_cleanup(mode.center, account, command(mode.center, account, 'cleanup_media'), [second_key])
    with mode.store.transaction() as db:
        db.execute('DELETE FROM pilot_quality_attempts WHERE run_id=?', (first,))
    with pytest.raises(ValueError, match='kalite kararı otomatik'):
        mode.review({'item_id': items[1]['id'], 'decision': 'approve'})
    monkeypatch.setattr(product_pilot, 'upload_result', make_link)
    monkeypatch.setattr(mode, 'spawn', product_pilot.ProductPilot.spawn)
    monkeypatch.setattr(mode.center, 'component_available', lambda component: component == 'link_center')
    saved = threading.Event()
    save_outputs = mode.save_cell_outputs

    def capture_outputs(batch):
        save_outputs(batch)
        saved.set()

    monkeypatch.setattr(mode, 'save_cell_outputs', capture_outputs)
    worker = threading.Thread(target=mode.center.direct_profiles, daemon=True)
    worker.start()
    try:
        assert saved.wait(15), mode.snapshot(batch)
    finally:
        mode.center.stop.set()
        worker.join(3)
    assert [item['status'] for item in mode.snapshot(batch)['items']] == ['link_error', 'linked']
    workbook, report = mode.output_paths(batch)
    book = load_workbook(workbook)
    assert book['Katalog']['C2'].value == 'https://source.example.test/original.png'
    assert book['Katalog']['D2'].value == 'https://links.example.test/D2.png'
    book.close()
    assert 'Bağlantı hatası' in report.read_text(encoding='utf-8-sig')


@pytest.mark.parametrize('confirmed', [False, True])
def test_quota_does_not_consume_quality_or_replay_uncertain_send(pilot, tmp_path, monkeypatch, confirmed):
    mode, account, _, _, _, _, [item] = begin_cells(pilot, tmp_path, monkeypatch, ([1],))
    engine = mode.center.engine
    send = advance_to_send(engine, account, item['reference_id'])
    result = {'outcome': 'quota', 'message_confirmed': True, 'response_complete': True,
              'chat_url': 'https://www.meta.ai/prompt/quota', 'reply_text': 'Görsel üretim kotam doldu.'}
    if confirmed:
        result['target_message_id'] = 'quota-turn'
    engine.acknowledge(account, send['id'], result)
    row = mode.item(item['id'])
    assert row['quality_attempt_count'] == 0
    assert (row['run_id'] != item['run_id']) is confirmed
    assert row['run_state'] == ('queued' if confirmed else 'review')
    assert engine.poll(account) is None


def test_a_verified_returned_original_is_retried_without_linking(pilot, tmp_path, monkeypatch):
    mode, account, _, _, _, _, [item] = begin_cells(pilot, tmp_path, monkeypatch, ([1],))
    center = mode.center
    engine = center.engine
    ref = item['reference_id']
    send = advance_to_send(engine, account, ref)
    chat = 'https://www.meta.ai/prompt/returned_original'
    result_key = 'scontent.example.fbcdn.net/v/t1.1/referenced-image.png'
    engine.acknowledge(account, send['id'], {'outcome': 'ok', 'chat_url': chat, 'message_confirmed': True,
        'response_complete': True, 'target_message_id': 'first', 'output_key': result_key})
    save = engine.poll(account)
    assert save['kind'] == 'save_edit' and save['payload']['cell_jobs'] == 1
    center.bridge_action('/bridge/commit', {'id': account}, {
        'run_id': item['run_id'], 'command_id': save['id'], 'sha256': ref,
        'source_key': 'edit:' + item['run_id'], 'filename': str(tmp_path / 'source.png')})
    engine.acknowledge(account, save['id'], {'outcome': 'ok', 'sha256': ref, 'output_key': result_key})
    row = mode.item(item['id'])
    assert row['quality_attempt_count'] == 1
    assert row['run_id'] != item['run_id'] and row['status'] == 'submitted' and row['run_state'] == 'queued'
    assert row['link'] == ''
    assert engine.poll(account) is None
    assert mode.snapshot(item['batch_id'])['stats']['media_pending'] == 1


@pytest.mark.parametrize('wrong_binding', ['old_room_on_other_account', 'different_message_room'])
def test_outputs_stay_bound_to_their_own_fresh_room_and_message(pilot, tmp_path, monkeypatch, wrong_binding):
    mode, account, _, _, _, _, [item] = begin_cells(pilot, tmp_path, monkeypatch, ([1],))
    engine = mode.center.engine
    send = advance_to_send(engine, account, item['reference_id'])
    target = 'fresh_1_user'
    if wrong_binding == 'old_room_on_other_account':
        previous = mode.store.add_account('Önceki hesap')
        with mode.store.transaction() as db:
            db.execute("INSERT INTO image_chats VALUES(?,'fresh','old-run',1)", (previous,))
    else:
        target = 'another_room_1_user'
    engine.acknowledge(account, send['id'], {'outcome': 'ok', 'message_confirmed': True, 'response_complete': True,
        'chat_url': 'https://www.meta.ai/prompt/fresh', 'target_message_id': target, 'output_key': 'the-reply'})
    assert mode.item(item['id'])['run_state'] == 'review'
    assert mode.item(item['id'])['quality_attempt_count'] == 0
    assert engine.poll(account) is None


def test_stop_all_keeps_saved_approval_until_explicit_resume(pilot, tmp_path, monkeypatch):
    mode, account, tasks, batch, _, _, [item] = begin_cells(pilot, tmp_path, monkeypatch, ([1],))
    monkeypatch.setattr(product_pilot, 'upload_result', make_link)
    _, _, key = save_cell(mode, account, item['reference_id'], tmp_path, 1, None)
    cleanup = command(mode.center, account, 'cleanup_media')
    confirmed_cleanup(mode.center, account, cleanup, [key])
    mode.center.lifecycle.pause_all()
    mode.link_approved()
    assert mode.item(item['id'])['status'] == 'approved' and not tasks
    mode.start(batch, account, 'Fon değiştir')
    mode.link_approved()
    step(tasks)
    assert mode.item(item['id'])['status'] == 'linked'
    assert mode.center.engine.poll(account) is None


def test_verified_product_does_not_look_finished_without_scoped_receipt(pilot, tmp_path, monkeypatch):
    mode, account, tasks, batch, _, _, [item] = begin_cells(pilot, tmp_path, monkeypatch, ([1],))
    monkeypatch.setattr(product_pilot, 'upload_result', make_link)
    run, sha, key = save_cell(mode, account, item['reference_id'], tmp_path, 1, None)
    cleanup = command(mode.center, account, 'cleanup_media')
    mode.link_approved()
    if tasks:
        step(tasks)
    mode.write_pending_excel()
    assert not tasks
    current = mode.snapshot(batch)
    assert not current['batch']['outputs_saved'] and not current['batch']['finished']
    interim, _, _ = mode.export(batch, 'excel')
    try:
        book = load_workbook(interim)
        try:
            assert book['Katalog']['C2'].value == 'https://links.example.test/C2.png'
        finally:
            book.close()
    finally:
        interim.unlink()
    assert current['stats']['successful'] == 0
    assert tuple(current['stats'][key] for key in ('media_downloaded', 'media_deleted', 'media_pending')) == (1,0,1)
    assert current['items'][0]['media_pending'] == 1

    confirmed_cleanup(mode.center, account, cleanup, [key])
    mode.link_approved()
    if tasks:
        step(tasks)
    mode.write_pending_excel()
    step(tasks)
    current = mode.snapshot(batch)
    assert current['batch']['finished']
    assert current['stats']['successful'] == 1
    assert tuple(current['stats'][key] for key in ('media_downloaded', 'media_deleted', 'media_pending')) == (1,1,0)
    assert mode.center.archive.for_run(account, sha, run)['sha256'] == sha


def test_archived_result_can_be_cleaned_while_quality_worker_is_pending(pilot, tmp_path, monkeypatch):
    mode, account, tasks, batch, _, _, [first,second] = begin_cells(pilot, tmp_path, monkeypatch, ([1,2],))
    monkeypatch.setattr(product_pilot, 'upload_result', make_link)
    run, sha, key = save_cell(mode, account, first['reference_id'], tmp_path, 1, None, queue_quality=True)
    quality = mode.center.engine.next_cell_quality()
    assert quality['run_id'] == run == first['run_id']
    assert mode.snapshot(batch)['stats']['successful'] == 0
    cleanup = command(mode.center, account, 'cleanup_media')
    confirmed_cleanup(mode.center, account, cleanup, [key])
    mode.center.engine.finish_cell_quality(quality)
    assert not mode.center.engine.next_cell_quality()
    assert mode.center.archive.for_run(account, sha, run)['sha256'] == sha
    mode.link_approved()
    step(tasks)
    snapshot = mode.snapshot(batch)
    assert snapshot['stats']['media_pending'] == 0 and snapshot['stats']['successful'] == 1
    assert command(mode.center, account, 'open_chat')['payload']['run_id'] == second['run_id']


def test_unowned_product_gallery_identity_stays_pending_without_second_send(pilot, tmp_path, monkeypatch):
    mode, account, _, batch, _, _, items = begin_cells(pilot, tmp_path, monkeypatch, ([1,2],))
    ref = items[0]['reference_id']
    expected = photo(tmp_path / 'blob-fixture.png', 'wheat')
    run, sha = saved_turn(mode.center.engine, account, ref, tmp_path, 1, None,
                          output_key='chat-image:' + expected)
    assert sha == expected
    assert mode.center.engine.poll(account) is None
    assert mode.snapshot(batch)['stats']['media_pending'] == 1
    assert not mode.snapshot(batch)['batch']['finished']
    assert mode.store.one("SELECT COUNT(*) AS n FROM commands WHERE kind='send_edit'")['n'] == 1
    assert mode.center.archive.for_run(account, sha, run)['sha256'] == sha


def test_preserves_older_rows_and_releases_unique_sku_constraint(tmp_path):
    center = Center(tmp_path, tmp_path / 'old-data')
    with center.store.transaction() as db:
        db.execute(product_pilot.SCHEMA[0].replace(', cell_jobs INTEGER NOT NULL DEFAULT 0', ''))
        db.execute(product_pilot.SCHEMA[1])
        db.execute(product_pilot.SCHEMA[2].replace('UNIQUE(batch_id,sheet,cell)',
                                                  'UNIQUE(batch_id,sku), UNIQUE(batch_id,sheet,cell)'))
        db.execute("INSERT INTO pilot_batches(id,filename,workbook_sha,created,prompt) VALUES('old','old.xlsx','sha',0,'prompt')")
        db.execute("""INSERT INTO pilot_items(rowid,id,batch_id,sku,barcode,sheet,excel_row,slot,cell,url,member,status,detail,
                         reference_id,link,receipt) VALUES(19,'old-item','old','sku','001','page',2,1,'C2','source','','linked',
                         'old detail','hash','old link','old receipt')""")
    old = center.store.one('SELECT rowid,* FROM pilot_items')
    try:
        center.pilot.setup()
        assert center.store.one('SELECT cell_jobs FROM pilot_batches')['cell_jobs'] == 0
        assert center.store.one('SELECT rowid,* FROM pilot_items') == old
        with center.store.transaction() as db:
            db.execute("""INSERT INTO pilot_items(id,batch_id,sku,barcode,sheet,excel_row,slot,cell,url,member)
                VALUES('another','old','sku','001','page',2,2,'D2','source','')""")
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
    finally:
        center.pilot.close()
        center.store.close()
