import base64
import hashlib
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image

from meta_ai_center import product_pilot, product_sources
from meta_ai_center.product_sources import select_products
from meta_ai_center.server import Center


def photo(color, size=(24,36)):
    with io.BytesIO() as buf:
        Image.new("RGB", size, color).save(buf,"PNG")
        return buf.getvalue()


def workbook(rows, embedded=None):
    book = Workbook()
    sheet = book.active
    sheet.title = "Katalog"
    sheet.append(["Stok Kodu","Barkod","Görsel 8","Görsel 2","Görsel 1"])
    for item in rows:
        sheet.append(item)
    if embedded:
        img = SheetImage(io.BytesIO(photo("red")))
        sheet.add_image(img, embedded)
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    return buf.getvalue()


def test_catalog_identity_and_limit():
    rows = [[None, "x", None, None, "https://example.com/orphan"],
            ["brand", "brand", "https://example.com/proof", None, None],
            ["A","01",None,"https://example.com/a2","invalid"],
            ["A","01",None,None,"https://example.com/repeat"],
            ["B","02",None,None,None]]
    rows += [[str(n),"0"+str(n),None,None,"https://example.com/"+str(n)] for n in range(30)]
    raw = workbook(rows, embedded="E6")
    result = select_products(raw)
    assert len(result) == 20
    assert len({r["sku"] for r in result}) == 20
    assert (result[0]["sku"],result[0]["barcode"],result[0]["slot"],result[0]["cell"]) == ("A","01",2,"D4")
    assert result[1]["sku"] == "B" and result[1]["member"].startswith("xl/media/") and result[1]["cell"] == "E6"
    assert [r["sku"] for r in result][-1] == "17"


def test_hyperlink_and_custom_numeric_barcode():
    book = Workbook()
    sheet = book.active
    sheet.append(["Barkod","Fotoğraf 3"])
    sheet.append([73,"Fotoğrafı aç"])
    sheet["A2"].number_format = "00000"
    sheet["B2"].hyperlink = "https://example.com/photo.jpg"
    buf = io.BytesIO()
    book.save(buf)
    book.close()
    [p] = select_products(buf.getvalue())
    assert (p["sku"],p["barcode"],p["cell"],p["url"]) == ("00073","00073","B2","https://example.com/photo.jpg")


@pytest.mark.parametrize("url",["http://127.0.0.1/img","https://[::1]/img","https://user@foo.com/a","file:///c:/image.jpg"])
def test_public_sources_only(url):
    with pytest.raises(ValueError):
        product_sources.fetch_public_image(url)


@pytest.fixture
def pilot(tmp_path,monkeypatch):
    center = Center(tmp_path, tmp_path/"data")
    pilot = center.pilot
    pilot.setup()
    account = center.store.add_account("Yerel test")
    center.store.pair(center.store.pairing(account))
    with center.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    tasks = []
    monkeypatch.setattr(pilot, "spawn", lambda fn,*a: tasks.append((fn,a)))
    yield pilot,account,tasks
    pilot.close()
    center.store.close()


def step(tasks):
    fn,args = tasks.pop(0)
    fn(*args)


def imported(pilot, rows, embedded=None):
    raw = workbook(rows, embedded)
    return pilot.action("/ui/pilot-import", {"filename":"Ürünler.xlsx", "data":base64.b64encode(raw).decode()})["batch_id"]


def test_retry_after_seconds_date_and_bounded_shared_waits(monkeypatch):
    from email.utils import formatdate
    now=1_900_000_000
    monkeypatch.setattr(product_sources.time,"time",lambda:now)
    parse=product_sources.retry_after_until
    assert parse("120",now)==now+120 and parse(formatdate(now+180,usegmt=True),now)==now+180
    assert parse("0",now)==now+1 and parse("bad",now)==now+60 and parse(None,now)==now+60
    waits=product_sources.SourceWaits(limit=2)
    waits.record("CDN.Example.",now+30);waits.record("cdn.example",now+1)
    with pytest.raises(product_sources.SourceDeferred) as held:
        waits.check("cdn.example")
    assert held.value.until==now+30
    waits.check("other.example")
    waits.record("another.example",now+45);waits.record("third.example",now+60)
    assert len(waits.hosts)==2
    with pytest.raises(product_sources.SourceDeferred):
        waits.check("cdn.example")
    now+=90
    waits.check("cdn.example");waits.check("third.example")


@pytest.mark.parametrize("status,as_date",[(429,False),(503,True)])
def test_15000_sources_respect_same_host_retry_after_with_four_workers(monkeypatch,status,as_date):
    import concurrent.futures
    import threading
    from email.utils import formatdate
    now=1_900_000_000
    monkeypatch.setattr(product_sources.time,"time",lambda:now)
    monkeypatch.setattr(product_sources,"source_waits",product_sources.SourceWaits())
    lookups=[];connections=[];calls=[];gate=threading.Barrier(4)
    def resolve(host,port,**kwargs):
        lookups.append(host)
        ip="127.0.0.1" if host=="private.example" else "8.8.8.8"
        return [(2,1,6,"",(ip,port))]
    monkeypatch.setattr(product_sources.socket,"getaddrinfo",resolve)
    monkeypatch.setattr(product_sources.socket,"create_connection",lambda addr,timeout: connections.append(addr) or object())
    class Conn:
        def __init__(self,host,port,timeout):
            self.host=host;self.sent=False
        def request(self,method,path,headers):
            calls.append(self.host)
        def getresponse(self):
            self.status=200
            if self.host=="slow.example" and now==1_900_000_000:
                gate.wait(timeout=10);self.status=status
            if self.host=="redirect.example":
                self.status=302
            return self
        def getheader(self,name):
            if name=="Retry-After":return formatdate(now+65,usegmt=True) if as_date else "65"
            if name=="Location":return "http://private.example/file"
        def read1(self,limit):
            if self.sent:return b""
            self.sent=True;return b"verified-fixture-bytes"
        def close(self):pass
    monkeypatch.setattr(product_sources.http.client,"HTTPConnection",Conn)
    def load(n):
        with pytest.raises(product_sources.SourceDeferred) as err:
            product_sources.fetch_public_image(f"http://slow.example/{n}.jpg")
        return err.value.until
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(load,range(15000)))=={now+65}
    assert lookups==["slow.example"]*4 and calls==["slow.example"]*4
    assert product_sources.fetch_public_image("http://other.example/file")==b"verified-fixture-bytes"
    with pytest.raises(ValueError,match="Yerel"):
        product_sources.fetch_public_image("http://redirect.example/file")
    assert all(address[0]=="8.8.8.8" for address in connections)
    now+=65
    assert product_sources.fetch_public_image("http://slow.example/retry")==b"verified-fixture-bytes"
    assert calls.count("slow.example")==5


def test_deferred_sources_survive_restart_skip_until_due_and_keep_original_account(pilot,monkeypatch):
    import time
    mode,account,tasks=pilot
    now=time.time()
    monkeypatch.setattr(product_sources.time,"time",lambda:now)
    waits=product_sources.SourceWaits()
    monkeypatch.setattr(product_sources,"source_waits",waits)
    monkeypatch.setattr(product_pilot,"source_waits",waits)
    calls=[]
    def fetch(url):
        calls.append(url)
        if url.endswith("/held") and now<release_time:
            raise product_sources.SourceDeferred("vendor-cdn.example",release_time)
        return photo("red")
    release_time=now+120
    monkeypatch.setattr(product_pilot,"fetch_public_image",fetch)
    batch=imported(mode,[["A","1",None,None,"https://example.com/held"],
                         ["B","2",None,None,"https://example.com/good"],
                         ["C","3",None,None,"https://example.com/held"]])
    mode.start(batch,account,None);step(tasks)
    snapshot=mode.snapshot(batch)
    assert [r["status"] for r in snapshot["items"]]==["source_wait","queued","source_wait"]
    assert snapshot["batch"]["next_source_retry"]==release_time and not snapshot["batch"]["can_retry_sources"]
    before=list(calls);mode.start(batch,account,None)
    assert not tasks and calls==before
    with pytest.raises(product_sources.SourceDeferred):
        mode.source_reference(mode.item(snapshot["items"][0]["id"]),snapshot["batch"]["workbook_sha"])
    assert calls==before
    restored=product_sources.SourceWaits()
    monkeypatch.setattr(product_pilot,"source_waits",restored)
    reopened=product_pilot.ProductPilot(mode.center);reopened.setup()
    with pytest.raises(product_sources.SourceDeferred):
        restored.check("vendor-cdn.example")
    now=release_time+1
    assert mode.snapshot(batch)["batch"]["can_retry_sources"]
    mode.start(batch,account,None);step(tasks)
    items=mode.snapshot(batch)["items"]
    assert len({r["run_id"] for r in items})==3
    assert all(r["assigned_account"]==account and r["status"]=="queued" for r in items)
    assert calls.count("https://example.com/held")==2


def bulk_import(mode, count=7):
    rows = [[f"A{n}",str(n),None,None,"https://example.com/shared.jpg"] for n in range(count)]
    return mode.import_book("Bulk.xlsx",base64.b64encode(workbook(rows)).decode(),limit=15000)["batch_id"]


def additional_account(mode):
    account = mode.store.add_account("İkinci yerel test")
    mode.store.pair(mode.store.pairing(account))
    with mode.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?",(account,))
    return account


def test_bulk_pins_each_product_and_reserves_all_selected_accounts_across_resume(pilot,monkeypatch):
    mode, first, tasks = pilot
    second = additional_account(mode)
    mode.store.set_setting("production_profiles",2)
    monkeypatch.setattr(product_pilot,"fetch_public_image",lambda _url:photo("red"))
    batch = bulk_import(mode)
    other = bulk_import(mode,1)
    assert set(mode.snapshot(batch)["available_account_ids"]) == {first,second}
    arg = {"batch_id":batch,"account_ids":[first,second]}
    mode.action("/ui/pilot-start",arg)
    before = mode.snapshot(batch)
    assert before["batch"]["scope_limit"] == 15000 and before["batch"]["account_ids"] == [first,second]
    expected = [first,second,first,second,first,second,first]
    assert [i["assigned_account"] for i in before["items"]] == expected
    assert not mode.snapshot(other)["available_account_ids"]
    with pytest.raises(ValueError,match="hazırlıyor"):
        mode.action("/ui/pilot-start",{"batch_id":other,"account_ids":[second]})
    with mode.store.transaction() as db:
        with pytest.raises(ValueError,match="hazırlıyor"):
            mode.center.engine.ensure_pilot_account_available(db,second)
        mode.pause_preparation(db)
    step(tasks)
    with pytest.raises(ValueError,match="aynı hesap"):
        mode.action("/ui/pilot-start",{"batch_id":batch,"account_ids":[first]})
    mode.store.set_setting("production_profiles",1)
    mode.action("/ui/pilot-start",{"batch_id":batch,"account_ids":[second,first]})
    step(tasks)
    after = mode.snapshot(batch)
    assert after["batch"]["account_ids"] == [first,second]
    assert [i["assigned_account"] for i in after["items"]] == expected
    assert [mode.store.one("SELECT account_id FROM runs WHERE id=?",(i["run_id"],))["account_id"] for i in after["items"]] == expected
    mode.store.set_setting("production_profiles",2)
    commands = [mode.center.engine.poll(a) for a in (first,second)]
    assert all(c["kind"]=="open_chat" for c in commands) and commands[0]["id"]!=commands[1]["id"]
    assert [mode.center.engine.poll(a)["id"] for a in (first,second)] == [c["id"] for c in commands]
    assert all(r["n"]==1 for r in mode.store.all("SELECT count(*) AS n FROM runs WHERE state='running' GROUP BY account_id"))


def test_bulk_rejects_duplicate_busy_or_excess_members_atomically_and_first20_remains_single(pilot):
    mode,first,_ = pilot
    second = additional_account(mode)
    batch = bulk_import(mode,1)
    with pytest.raises(ValueError):
        mode.action("/ui/pilot-start",{"batch_id":batch,"account_ids":[first,second]})
    mode.store.set_setting("production_profiles",2)
    small = imported(mode,[["A","1",None,None,None]],embedded="E2")
    for selected in [[first,first],[],[first,"missing"],[first,second]]:
        target = small if selected==[first,second] else batch
        with pytest.raises(ValueError):
            mode.action("/ui/pilot-start",{"batch_id":target,"account_ids":selected})
    assert not mode.store.all("SELECT * FROM pilot_batch_accounts")
    assert not mode.store.all("SELECT * FROM pilot_items WHERE assigned_account!=''")


def test_bulk_setup_retry_is_bound_to_the_original_member_for_each_item(pilot,monkeypatch):
    mode,first,tasks = pilot
    second = additional_account(mode)
    mode.store.set_setting("production_profiles",2)
    monkeypatch.setattr(product_pilot,"fetch_public_image",lambda _url:photo("red"))
    batch = bulk_import(mode,2)
    mode.action("/ui/pilot-start",{"batch_id":batch,"account_ids":[first,second]});step(tasks)
    item = mode.snapshot(batch)["items"][1]
    engine = mode.center.engine
    cmd = engine.poll(second);engine.acknowledge(second,cmd["id"],{"outcome":"error"})
    assert {i["id"] for i in mode.setup_recovery(batch)[1]}=={item["id"]}
    with pytest.raises(ValueError):
        mode.start(batch,first,None,retry_setup=True,retry_item_id=item["id"])
    with mode.store.transaction() as db:
        db.execute("UPDATE runs SET account_id=? WHERE id=?",(first,item["run_id"]))
    assert not mode.setup_recovery(batch)[1]
    with mode.store.transaction() as db:
        db.execute("UPDATE runs SET account_id=? WHERE id=?",(second,item["run_id"]))
        db.execute("UPDATE accounts SET state='session_required' WHERE id=?",(first,))
    assert mode.start(batch,second,None,retry_setup=True,retry_item_id=item["id"])["retried_setup"]==1



def test_bulk_reply_recovery_checks_item_membership_and_original_sender(pilot,monkeypatch):
    mode,first,tasks=pilot
    second=additional_account(mode)
    mode.store.set_setting("production_profiles",2)
    monkeypatch.setattr(product_pilot,"fetch_public_image",lambda _url:photo("red"))
    batch=bulk_import(mode,2)
    mode.action("/ui/pilot-start",{"batch_id":batch,"account_ids":[first,second]});step(tasks)
    item=mode.snapshot(batch)["items"][1]
    engine=mode.center.engine
    for kind,fields in (("open_chat",{"empty_chat":True}),("upload_reference",{"attached_sha256":mode.item(item["id"])["reference_id"]})):
        cmd=engine.poll(second);assert cmd["kind"]==kind
        engine.acknowledge(second,cmd["id"],{"outcome":"ok",**fields})
    sent=engine.poll(second)
    chat="https://www.meta.ai/prompt/bulk-second"
    engine.acknowledge(second,sent["id"],{"outcome":"uncertain","message_confirmed":True,"chat_url":chat})
    assert item["id"] in mode.recoverable_replies(batch)
    with mode.store.transaction() as db:
        db.execute("UPDATE pilot_items SET assigned_account=? WHERE id=?",(first,item["id"]))
    with pytest.raises(ValueError):
        mode.recover_reply(item["id"])
    with mode.store.transaction() as db:
        db.execute("UPDATE pilot_items SET assigned_account=? WHERE id=?",(second,item["id"]))
        db.execute("UPDATE accounts SET state='session_required' WHERE id=?",(first,))
    assert mode.recover_reply(item["id"])["run_id"]==item["run_id"]
    observed=engine.poll(second)
    assert observed["kind"]=="observe_edit" and observed["payload"]["chat_url"]==chat
    assert not mode.store.all("SELECT id FROM commands WHERE run_id=? AND account_id!=?",(item["run_id"],second))



def test_existing_single_account_batch_migrates_without_changing_run_ownership(pilot):
    mode,first,tasks=pilot
    batch=imported(mode,[["A","1",None,None,None]],embedded="E2")
    mode.start(batch,first,None);step(tasks)
    with mode.store.transaction() as db:
        db.execute("DROP TABLE pilot_batch_accounts")
        db.execute("DROP INDEX pilot_account_stage")
        db.execute("DROP INDEX pilot_cell_inputs")
        db.execute("ALTER TABLE pilot_batches DROP COLUMN scope_limit")
        db.execute("ALTER TABLE pilot_items DROP COLUMN assigned_account")
    migrated=product_pilot.ProductPilot(mode.center)
    migrated.setup()
    again=migrated.snapshot(batch)
    assert again["batch"]["account_ids"]==[first] and again["batch"]["scope_limit"]==20
    assert again["items"][0]["assigned_account"]==first
    assert len(mode.store.all("SELECT id FROM runs"))==1



def test_large_streamed_excel_only_reads_selected_photo_on_start(pilot, monkeypatch):
    mode, account, tasks = pilot
    mode.files.mkdir()
    incoming = mode.files / "large-upload.part"
    rows = [["embedded","01",None,None,None]] + [
        [str(n),str(n),None,None,"https://example.com/"+str(n)] for n in range(25)]
    incoming.write_bytes(workbook(rows, embedded="E2"))
    with ZipFile(incoming, "a") as book, book.open("xl/media/unused.png", "w") as padding:
        chunk = bytes(1024 * 1024)
        for _ in range(17):
            padding.write(chunk)
    assert incoming.stat().st_size > 16 * 1024 * 1024
    opened = []
    real_open = ZipFile.open
    def watch(archive, member, *args, **kwargs):
        name = member.filename if hasattr(member, "filename") else member
        if name.startswith("xl/media/"):
            opened.append(name)
        return real_open(archive, member, *args, **kwargs)
    monkeypatch.setattr(ZipFile, "open", watch)
    result = mode.import_path("Büyük.xlsx", incoming, owned=True)
    assert result["count"] == 20 and opened == [] and not incoming.exists()
    state = mode.snapshot(result["batch_id"])
    assert state["items"][0]["cell"] == "E2" and state["items"][-1]["sku"] == "18"
    assert (mode.files / (state["batch"]["workbook_sha"] + ".xlsx")).is_file()
    monkeypatch.setattr(product_pilot,"fetch_public_image", lambda _url: photo("red"))
    mode.start(result["batch_id"], account, None)
    step(tasks)
    assert opened == ["xl/media/image1.png"]
    assert all(i["status"] == "queued" for i in mode.snapshot()["items"])


def test_stale_preparation_never_runs_after_stop_and_can_resume(pilot):
    mode,account,tasks = pilot
    batch = imported(mode,[["A","01",None,None,None]],embedded="E2")
    mode.start(batch,account,"Düzenle")
    with mode.store.transaction() as db:
        mode.pause_preparation(db)
    step(tasks)
    assert not mode.store.all("SELECT id FROM runs")
    mode.resume()
    assert not tasks and mode.snapshot()["batch"]["can_start"]
    mode.start(batch,account,"Düzenle")
    step(tasks)
    snap = mode.snapshot()
    assert snap["items"][0]["status"] == "queued" and snap["items"][0]["has_source"]
    mode.start(batch,account,"Düzenle")
    assert len(mode.store.all("SELECT id FROM runs")) == 1 and not tasks


def test_edit_photo_prompts_then_dispatch_exact_saved_text(pilot, monkeypatch):
    mode, account, tasks = pilot
    rows = [[code, code, None, None, "https://example.com/" + code] for code in ("A", "B", "C")]
    batch = imported(mode, rows)
    a, b, c = [i["id"] for i in mode.snapshot(batch)["items"]]
    common = "Ürünü koru.\nArka planı açık gri yap."
    specific = "Kutu ve yazıları koru.\nAhşap zemin kullan."
    mode.action("/ui/pilot-prompts", {"batch_id": batch, "prompt": common,
                                      "item_prompts": {b: specific, c: "İlk taslak"}})
    assert not tasks
    reopened = product_pilot.ProductPilot(mode.center)
    draft = reopened.action("/ui/pilot-state", {"batch_id": batch})
    assert [i["effective_prompt"] for i in draft["items"]] == [common, specific, "İlk taslak"]
    assert [i["prompt_override"] for i in draft["items"]] == ["", specific, "İlk taslak"]

    with pytest.raises(ValueError, match="bu listeye"):
        mode.action("/ui/pilot-prompts", {"batch_id": batch, "item_prompts": {a: "Geçersiz taslak", "foreign": ""}})
    assert mode.snapshot(batch)["items"][0]["prompt_override"] == ""
    with pytest.raises(ValueError, match="8000"):
        mode.action("/ui/pilot-start", {"batch_id": batch, "account_id": account, "item_prompts": {a: "x" * 8001}})
    assert not tasks

    monkeypatch.setattr(product_pilot, "fetch_public_image", lambda url: photo("red"))
    start = {"batch_id": batch, "account_id": account, "item_prompts": {c: " "}}
    mode.action("/ui/pilot-start", start)
    with pytest.raises(ValueError, match="kilitli"):
        mode.action("/ui/pilot-prompts", {"batch_id": batch, "item_prompts": {b: common}})
    with pytest.raises(ValueError, match="değiştirilemez"):
        mode.action("/ui/pilot-start", {**start, "item_prompts": {b: common}})
    mode.action("/ui/pilot-start", start)
    assert len(tasks) == 1
    step(tasks)
    items = mode.snapshot(batch)["items"]
    for item, expected in zip(items, [common, specific, common]):
        run = mode.store.one("SELECT recipe FROM runs WHERE id=?", (item["run_id"],))
        assert json.loads(run["recipe"])["prompt"] == item["effective_prompt"] == expected
    mode.action("/ui/pilot-start", start)
    assert len(mode.store.all("SELECT id FROM runs")) == 3 and not tasks


def test_existing_pilot_migrates_and_uses_original_prompt(pilot):
    mode, account, tasks = pilot
    batch = imported(mode, [["A", "01", None, None, None]], embedded="E2")
    mode.start(batch, account, "Başlangıç talimatı")
    step(tasks)
    with mode.store.transaction() as db:
        db.execute("ALTER TABLE pilot_items DROP COLUMN prompt_override")
    reopened = product_pilot.ProductPilot(mode.center)
    reopened.resume()
    entry = reopened.snapshot(batch)["items"][0]
    assert entry["prompt_override"] == "" and entry["effective_prompt"] == "Başlangıç talimatı"
    assert len(mode.store.all("SELECT id FROM runs")) == 1


def test_preview_is_lazy_and_start_pins_the_same_source(pilot, monkeypatch):
    mode, account, tasks = pilot
    rows = [[code, code, None, None, "https://example.com/" + code] for code in ("A", "B")]
    batch = imported(mode, rows)
    first, second = mode.snapshot(batch)["items"]
    calls = []
    def fetch(url):
        calls.append(url)
        return photo("blue" if url.endswith("B") else "red")
    monkeypatch.setattr(product_pilot, "fetch_public_image", fetch)
    assert not first["has_source"] and not second["has_source"] and not calls
    for _ in range(2):
        preview = mode.action("/ui/pilot-preview", {"item_id": second["id"], "kind": "source"})
        assert preview["data"].startswith("data:image/")
    assert calls == ["https://example.com/B"] and not tasks and not mode.store.all("SELECT id FROM runs")
    assert mode.snapshot(batch)["batch"]["status"] == "imported"
    mode.start(batch, account, None)
    step(tasks)
    assert calls == ["https://example.com/B", "https://example.com/A"]
    item = mode.item(second["id"])
    assert item["reference_id"] == json.loads(item["recipe"])["reference_id"] == hashlib.sha256(photo("blue")).hexdigest()


def test_preview_racing_start_uses_one_immutable_source(pilot, monkeypatch):
    mode, account, tasks = pilot
    batch = imported(mode, [["A", "01", None, None, "https://example.com/A"]])
    item = mode.snapshot(batch)["items"][0]
    fetching, release = threading.Event(), threading.Event()
    def fetch(url):
        if not fetching.is_set():
            fetching.set()
            assert release.wait(8)
            return photo("red")
        return photo("green")
    monkeypatch.setattr(product_pilot, "fetch_public_image", fetch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        preview = pool.submit(mode.preview, item["id"], "source")
        try:
            assert fetching.wait(8)
            mode.start(batch, account, None)
            step(tasks)
        finally:
            release.set()
        displayed = preview.result()["data"]
    row = mode.item(item["id"])
    sha = hashlib.sha256(photo("green")).hexdigest()
    assert row["reference_id"] == json.loads(row["recipe"])["reference_id"] == sha
    assert displayed == mode.preview(item["id"], "source")["data"]


def test_explicit_setup_retry_same_product_and_bounded_by_extension(pilot, monkeypatch, tmp_path):
    mode, account, tasks = pilot
    ext = tmp_path / "extension"
    ext.mkdir()
    manifest = ext / "manifest.json"
    manifest.write_text('{"version":"4.0"}')
    mode.store.set_setting("extension_path", str(ext))
    monkeypatch.setattr(product_pilot, "fetch_public_image", lambda url: photo("red"))
    batch = imported(mode, [[s, s, None, None, "https://example.com/" + s] for s in ("A","B")])
    a, b = mode.snapshot(batch)["items"]
    args = {"batch_id": batch, "account_id": account}
    mode.action("/ui/pilot-start", {**args, "item_prompts": {a["id"]: "A talimatı"}})
    step(tasks)
    engine = mode.center.engine
    def fail_setup(reference=False):
        command = engine.poll(account)
        assert command["kind"] == "open_chat"
        if reference:
            engine.acknowledge(account, command["id"], {"outcome":"ok", "empty_chat":True})
            command = engine.poll(account)
            assert command["kind"] == "upload_reference"
        engine.acknowledge(account, command["id"], {"outcome":"error", "detail":"Fotoğraf alanı bulunamadı."})
    fail_setup(reference=True)
    fail_setup()
    before = mode.snapshot(batch)
    assert before["batch"]["can_retry_setup"] and before["batch"]["can_start"]
    mode.action("/ui/pilot-start", args)  # replay of start never retries failed setup
    assert engine.poll(account) is None
    single = {**args, "retry_setup":True, "retry_item_id":a["id"]}
    with pytest.raises(ValueError):
        mode.action("/ui/pilot-start", {**single, "retry_item_id":"foreign"})
    for _ in range(2):
        assert mode.action("/ui/pilot-start", single)["retried_setup"] == 1
        assert [i["status"] for i in mode.snapshot(batch)["items"]] == ["queued", "review"]
        fail_setup()
    with pytest.raises(ValueError, match="güvenle"):
        mode.action("/ui/pilot-start", single)
    manifest.write_text('{"version":"4.1"}')
    mode.action("/ui/pilot-start", {**args, "retry_setup":True})
    after = mode.snapshot(batch)
    assert [(i["id"],i["run_id"],i["effective_prompt"]) for i in before["items"]] == [
        (i["id"],i["run_id"],i["effective_prompt"]) for i in after["items"]]
    assert [i["status"] for i in after["items"]] == ["queued","queued"] and not tasks
    assert not mode.store.all("SELECT id FROM commands WHERE kind='send_edit'")


@pytest.mark.parametrize("kind,state,outcome", [
    ("open_chat","uncertain","error"), ("upload_reference","dispatched",None),
    ("open_chat","finished","uncertain"), ("send_edit","finished","error")
])
def test_setup_retry_refuses_unsettled_or_previous_send(pilot, kind, state, outcome):
    mode, account, tasks = pilot
    batch = imported(mode, [["A","01",None,None,None]], embedded="E2")
    mode.start(batch, account, None)
    step(tasks)
    cmd = mode.center.engine.poll(account)
    mode.center.engine.acknowledge(account, cmd["id"], {"outcome":"error"})
    item = mode.snapshot(batch)["items"][0]
    with mode.store.transaction() as db:
        other = mode.center.engine._command(db,account,item["run_id"],kind,{})
        db.execute("UPDATE commands SET state=?,result=? WHERE id=?",
                   (state,json.dumps({"outcome":outcome}) if outcome else None,other))
    assert mode.snapshot(batch)["batch"]["can_retry_setup"] is False
    with pytest.raises(ValueError, match="güvenle"):
        mode.start(batch,account,None,retry_setup=True,retry_item_id=item["id"])
    assert mode.item(item["id"])["run_state"] == "review"


@pytest.mark.parametrize("confirmed,url,eligible", [
    (True, "https://www.meta.ai/prompt/one", True),
    (True, "https://www.meta.ai/prompt/refused", True),
    (False, "https://www.meta.ai/prompt/one", False),
    (True, "https://www.meta.ai/create", False),
    (True, "https://www.meta.ai.evil.test/chat/one", False),
])
def test_recover_only_confirmed_unique_chat_and_never_send_again(pilot, confirmed, url, eligible):
    mode, account, tasks = pilot
    batch = imported(mode, [["A","01",None,None,None]], embedded="E2")
    mode.start(batch, account, "Özel deneme talimatı")
    step(tasks)
    item = mode.snapshot(batch)["items"][0]
    engine = mode.center.engine
    for kind, fields in (("open_chat", {"empty_chat":True}), ("upload_reference", {"attached_sha256":mode.item(item["id"])["reference_id"]})):
        command = engine.poll(account)
        assert command["kind"] == kind
        engine.acknowledge(account, command["id"], {"outcome":"ok", **fields})
    send = engine.poll(account)
    assert send["kind"] == "send_edit"
    engine.acknowledge(account, send["id"], {"outcome":"uncertain","message_confirmed":confirmed,"chat_url":url})
    assert mode.snapshot(batch)["items"][0]["can_recover_reply"] == eligible
    args = {"item_id":item["id"]}
    if not eligible:
        with pytest.raises(ValueError):
            mode.action("/ui/pilot-recover-reply", args)
        assert engine.poll(account) is None
        return
    assert mode.action("/ui/pilot-recover-reply", args)["run_id"] == item["run_id"]
    with pytest.raises(ValueError):
        mode.action("/ui/pilot-recover-reply", args)
    observation = engine.poll(account)
    assert observation["kind"] == "observe_edit"
    # A confirmed provider refusal is final for this chat. Read-only observation
    # records the actual reason and cannot start another production or download.
    if url.endswith('/refused'):
        detail="Meta AI görsel üretme isteğini reddetti. Bu görseli tam istediğin şekilde oluşturamıyorum."
        engine.acknowledge(account,observation['id'],{'outcome':'error','provider_refusal':True,'message_confirmed':True,
                           'response_complete':True,'chat_url':url,'target_message_id':'turn','detail':detail})
        row=mode.snapshot(batch)['items'][0]
        assert row['detail']==detail and not row['can_recover_reply'] and row['status']=='review'
        assert engine.poll(account) is None
        return
    assert observation["payload"]["text"] == send["payload"]["text"]
    assert observation["payload"]["chat_url"] == url
    assert not observation["payload"]["target_message_id"]
    turn = {"chat_url":url,"message_confirmed":True,"response_complete":True,"target_message_id":"turn1","output_key":"image1","outcome":"ok"}
    engine.acknowledge(account, observation["id"], turn)
    save = engine.poll(account)
    assert save["kind"] == "save_edit"
    assert save["payload"]["target_message_id"] == "turn1" and save["payload"]["output_key"] == "image1"
    engine.acknowledge(account, save["id"], {"outcome":"error","detail":"indirme kesildi"})
    mode.action("/ui/pilot-recover-reply", args)
    next_read = engine.poll(account)
    assert next_read["kind"] == "observe_edit" and next_read["payload"]["output_key"] == "image1"
    engine.acknowledge(account, next_read["id"], {**turn,"output_key":"wrong"})
    assert mode.item(item["id"])["run_state"] == "review" and engine.poll(account) is None
    assert len(mode.store.all("SELECT id FROM commands WHERE kind='send_edit'")) == 1


@pytest.mark.parametrize("last_kind", ["send_edit", "observe_edit"])
def test_confirmed_quota_closes_reply_recovery_for_legacy_rows(pilot, last_kind):
    mode, account, tasks = pilot
    batch = imported(mode, [["A", "01", None, None, None]], embedded="E2")
    mode.start(batch, account, "Ürün fotoğrafını düzenle")
    step(tasks)
    engine = mode.center.engine
    item = mode.snapshot(batch)["items"][0]
    for kind, fields in (("open_chat", {"empty_chat": True}),
                         ("upload_reference", {"attached_sha256": mode.item(item["id"])["reference_id"]})):
        command = engine.poll(account)
        assert command["kind"] == kind
        engine.acknowledge(account, command["id"], {"outcome": "ok", **fields})
    command = engine.poll(account)
    chat = "https://www.meta.ai/chat/product"
    turn = {"outcome": "uncertain", "message_confirmed": True, "chat_url": chat}
    if last_kind == "observe_edit":
        engine.acknowledge(account, command["id"], turn)
        mode.recover_reply(item["id"])
        command = engine.poll(account)
    assert command["kind"] == last_kind
    turn.update(target_message_id="turn-1", observed_text_only=True, reply_text="Görsel üretim kotam doldu.")
    engine.acknowledge(account, command["id"], turn)
    # Previous versions kept the raw uncertain outcome on disk.
    with mode.store.transaction() as db:
        db.execute("UPDATE commands SET result=? WHERE id=?", (json.dumps(turn), command["id"]))
    row = mode.snapshot(batch)["items"][0]
    assert row["status"] == "quota" and not row["can_recover_reply"]
    assert item["id"] not in mode.recoverable_replies(batch)
    with pytest.raises(ValueError):
        mode.recover_reply(item["id"])
    assert not engine.poll(account)
    assert len(mode.store.all("SELECT id FROM commands WHERE kind='send_edit'")) == 1


def test_bad_photo_isolated_and_review_links_exact_download(tmp_path,pilot,monkeypatch):
    mode,account,tasks = pilot
    rows = [["A","01",None,None,None],["B","02",None,None,"https://example.com/not-a-photo"]]
    batch = imported(mode,rows,embedded="E2")
    monkeypatch.setattr(product_pilot,"fetch_public_image",lambda u: b"invalid image")
    mode.start(batch,account,None)
    step(tasks)
    current = mode.snapshot(batch)
    assert [r["status"] for r in current["items"]] == ["queued","failed"]
    selected = current["items"][0]
    assert mode.preview(selected["id"],"source")["data"].startswith("data:image/")
    raw = photo("blue",(320,480))
    path = tmp_path/"edited.png"
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    with mode.store.transaction() as db:
        original = db.execute("SELECT recipe FROM runs WHERE id=?", (selected["run_id"],)).fetchone()
        recipe = dict(json.loads(original["recipe"]), result_sha256=sha,result_path=str(path))
        db.execute("UPDATE runs SET recipe=?,state='completed' WHERE id=?", (json.dumps(recipe),selected["run_id"]))
    assert mode.snapshot()["items"][0]["status"] == "quality_review"
    assert mode.preview(selected["id"],"result")["data"].startswith("data:image/")
    assert mode.review(dict(item_id=selected["id"],decision="approve",send_link=False))["status"] == "approved"
    assert not tasks
    recorded = []
    def upload(item, source):
        recorded.append((item["sku"],item["cell"],item["result_sha"],source))
        return "https://example.com/result.png", "{}"
    monkeypatch.setattr(product_pilot,"upload_result",upload)
    mode.queue_link(selected["id"])
    mode.queue_link(selected["id"])
    step(tasks)
    assert not tasks
    assert recorded == [("A","E2",sha,path)]
    assert mode.snapshot()["items"][0]["status"] == "linked"
    mode.queue_link(selected["id"])
    assert not tasks
    path.write_bytes(photo("green"))
    with pytest.raises(ValueError, match="değişti"):
        mode.preview(selected["id"],"result")


@pytest.mark.parametrize("evidence",["known_hash","orbit_key","indexed_tiny","uncatalogued_tiny"])
def test_historical_placeholder_cannot_be_previewed_approved_or_sent(tmp_path,pilot,monkeypatch,evidence):
    mode,account,tasks=pilot
    batch=imported(mode,[["A","01",None,None,None]],embedded="E2")
    mode.start(batch,account,None)
    step(tasks)
    item=mode.snapshot(batch)["items"][0]
    path=tmp_path/"old.png"
    path.write_bytes(photo("blue",(240,240) if evidence.endswith("tiny") else (320,480)))
    sha=product_pilot.PRODUCT_ORBIT_SHA if evidence=="known_hash" else hashlib.sha256(path.read_bytes()).hexdigest()
    key="https://www.meta.ai/images/cot_logo_static/orbit.png?version=1" if evidence=="orbit_key" else "image-one"
    with mode.store.transaction() as db:
        run=item["run_id"]
        rec=json.loads(db.execute("SELECT recipe FROM runs WHERE id=?",(run,)).fetchone()[0])
        rec.update(result_sha256=sha,result_path=str(path),output_key=key)
        db.execute("UPDATE runs SET recipe=?,state='completed' WHERE id=?",(json.dumps(rec),run))
        if evidence in ("known_hash","indexed_tiny"):
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",(sha,str(path),path.stat().st_size,240,240,0,0))
            db.execute("INSERT INTO media VALUES(?,?,?,?,?)",(account,"edit:"+run,sha,run,0))
    with monkeypatch.context() as fast:
        def forbid_file_io(*args,**kwargs):
            pytest.fail("The list must not read archived files")
        fast.setattr(product_pilot,"inspect",forbid_file_io)
        fast.setattr(product_pilot,"file_hash",forbid_file_io)
        snapshot=mode.snapshot(batch)
        listed=snapshot["items"][0]
        assert listed["has_result"]==(evidence=="uncatalogued_tiny")
        if evidence=="known_hash":
            assert snapshot["stats"]["downloaded"]==0
    with pytest.raises(ValueError):
        mode.preview(item["id"],"result")
    with pytest.raises(ValueError):
        mode.review({"item_id":item["id"],"decision":"approve","send_link":False})
    with mode.store.transaction() as db:
        db.execute("UPDATE pilot_items SET status='approved' WHERE id=?",(item["id"],))
    uploads=[]
    monkeypatch.setattr(product_pilot,"upload_result",lambda *args: uploads.append(args))
    if evidence=="uncatalogued_tiny":
        mode.queue_link(item["id"])
        step(tasks)
        assert mode.item(item["id"])["status"]=="link_error"
    else:
        with pytest.raises(ValueError):
            mode.queue_link(item["id"])
    assert not uploads and path.exists()


def test_link_merkezi_verifies_sha_and_barcode(tmp_path,monkeypatch):
    path = tmp_path/"test.png"
    path.write_bytes(photo("blue"))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    item = dict(barcode="001", sku="A", sheet="Katalog", excel_row=7, slot=2, workbook_sha="workbook",
                result_sha=sha,reference_id="source")
    providers = product_sources.catalog_module("link_merkezi.providers")
    binding = product_sources.catalog_module("link_merkezi.image_binding_v1")
    monkeypatch.setattr(providers,"_provider_routes",lambda _: [{"provider":"imagekit","keys":["dummy"]}])
    def fake(path,routes,identity,runtime_root,pool):
        assert identity["source_sha"] == "source" and identity["sequence"] == 2
        name = identity["object_name"]
        assert name.endswith("_001_02.png")
        url = "https://ik.imagekit.io/sample/"+name
        return "imagekit", url, dict(identity_sha=binding.identity_sha(identity),response_url=url,
                                     object_id="1",response_name=name,sha256=sha), []
    monkeypatch.setattr(providers,"_upload_with_failover",fake)
    url,receipt = product_sources.upload_result(item,path)
    assert json.loads(receipt)["identity"]["row"] == 7 and url.endswith("_001_02.png")
    with pytest.raises(ValueError,match="SHA"):
        product_sources.upload_result(dict(item,result_sha="wrong"),path)

