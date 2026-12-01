import csv
import hashlib
import io
import json
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as SheetImage
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter
from PIL import Image

from meta_ai_center import product_sources
from meta_ai_center.product_workbook import write_linked_workbook, write_skipped_report


def test_all_eleven_image_cells_get_distinct_links_and_untouched_workbook_parts(tmp_path):
    source = tmp_path / "catalog.xlsx"
    dest = tmp_path / "linked.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Ürünler"
    sheet.append(["Stok kodu", "Barkod", *(f"Görsel {n}" for n in range(1, 9)), "Fiyat", "KDV dahil"])
    same = "https://example.com/source.png"
    expected = {"C2", "J2", "F3", *(f"{get_column_letter(col)}4" for col in range(3, 11))}
    for cell in expected:
        sheet[cell] = same
    sheet["A2"] = sheet["A3"] = sheet["A4"] = "AYNI-SKU"
    sheet["B2"] = 73
    sheet["B2"].number_format = "00000"
    sheet["C2"].fill = PatternFill("solid", fgColor="FBCC00")
    sheet["I2"] = None
    sheet["K2"] = 10
    sheet["L2"] = "=K2*1.2"
    sheet["M2"] = "Yardım"
    sheet["M2"].hyperlink = "https://example.com/help"
    sheet.merge_cells("M3:N3")
    hidden = book.create_sheet("Ayarlar")
    hidden["A1"] = "='Ürünler'!L2"
    hidden.sheet_state = "hidden"
    book.save(source)

    original = source.read_bytes()
    jobs = product_sources.select_image_cells(source)
    assert len(jobs) == 11
    assert {job["cell"] for job in jobs} == expected
    assert {job["sku"] for job in jobs} == {"AYNI-SKU"}
    assert {job["url"] for job in jobs} == {same}
    assert {job["barcode"] for job in jobs if job["excel_row"] == 2} == {"00073"}
    urls = {cell: f"https://example.com/{cell}.png?image=1&verified=1" for cell in expected}
    write_linked_workbook(source, dest, ((job["sheet"], job["cell"], urls[job["cell"]]) for job in jobs))

    assert source.read_bytes() == original
    with ZipFile(source) as before, ZipFile(dest) as after:
        assert set(before.namelist()) == set(after.namelist())
        assert [name for name in before.namelist() if before.read(name) != after.read(name)] == ["xl/worksheets/sheet1.xml"]
    copied = load_workbook(dest)
    target = copied["Ürünler"]
    assert {cell: target[cell].value for cell in expected} == urls
    assert target["L2"].value == "=K2*1.2" and target["I2"].value is None
    assert target["C2"].fill.fgColor.rgb.endswith("FBCC00")
    assert target["M2"].hyperlink.target == "https://example.com/help" and "M3:N3" in target.merged_cells
    assert copied["Ayarlar"].sheet_state == "hidden" and copied["Ayarlar"]["A1"].value == "='Ürünler'!L2"
    copied.close()


def test_formula_hyperlink_and_picture_sources_can_be_written_without_erasing_other_cells(tmp_path):
    source, dest = tmp_path / "assets.xlsx", tmp_path / "linked.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["Görsel 1", "Görsel 3", "Görsel 8", "Açıklama"])
    sheet["A2"] = "=HYPERLINK(\"https://example.com/first.png\",\"Aç\")"
    sheet["B2"] = "Fotoğraf"
    sheet["B2"].hyperlink = "https://example.com/other.png"
    for cell in ("C6", "C12"):
        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), "blue").save(buffer, "PNG")
        sheet.add_image(SheetImage(buffer), cell)
    book.save(source)
    found = {job["cell"]: job for job in product_sources.select_image_cells(source)}
    assert set(found) == {"A2", "B2", "C6", "C12"}
    assert found["A2"]["url"] == "https://example.com/first.png"
    assert found["B2"]["url"] == "https://example.com/other.png"
    assert found["C12"]["member"].startswith("xl/media/")
    linked = "https://example.com/result.png"
    write_linked_workbook(source, dest, [(sheet.title, "B2", linked), (sheet.title, "C12", linked)])
    copied = load_workbook(dest)
    updated = copied.active
    assert updated["A2"].value == sheet["A2"].value
    assert updated["B2"].value == linked and updated["B2"].hyperlink is None
    assert updated["C6"].value is None and updated["C12"].value == linked
    assert [(pic.anchor._from.row, pic.anchor._from.col) for pic in updated._images] == [(5, 2)]
    copied.close()
    streaming = load_workbook(dest, read_only=True)
    assert streaming.active["C12"].value == linked
    streaming.close()


def test_skip_report_retains_each_attempt_and_neutralizes_sheet_formulas(tmp_path):
    target = tmp_path / "report.csv"
    write_skipped_report(target, "Ürünler.xlsx", {"successful": 10, "skipped": 1}, [{
        "sheet": "=Hesap", "excel_row": 4, "cell": "J4", "slot": 8, "sku": "SK-50", "barcode": "001",
        "attempts": [{"reason": "Parça eksik"}, {"reason": "Biçim değişti"},
                     {"reason": "Renk değişti"}, {"reason": "Yazılar kayboldu"}],
    }])
    with target.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream, delimiter=";"))
    assert ["Başarılı", "10"] in rows and ["Atlandı", "1"] in rows
    assert rows[-1][:8] == ["Ürünler.xlsx", "'=Hesap", "4", "J4", "8", "SK-50", "001", "4"]
    assert rows[-1][-1].splitlines() == ["1. Parça eksik", "2. Biçim değişti", "3. Renk değişti", "4. Yazılar kayboldu"]


def test_cell_link_receipts_are_distinct_for_duplicate_barcode_and_allow_missing_barcode(tmp_path, monkeypatch):
    path = tmp_path / "result.png"
    Image.new("RGB", (10, 10), "blue").save(path)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    providers = product_sources.catalog_module("link_merkezi.providers")
    binding = product_sources.catalog_module("link_merkezi.image_binding_v1")
    monkeypatch.setattr(providers, "_provider_routes", lambda _: [{"provider": "imagekit", "keys": ["fixture"]}])

    def verified_result(path, routes, identity, runtime_root, pool):
        name = identity["object_name"]
        url = "https://ik.imagekit.io/fixture/" + name
        proof = dict(identity_sha=binding.identity_sha(identity), response_url=url, object_id="fixture",
                     response_name=name, sha256=sha)
        return "imagekit", url, proof, []

    monkeypatch.setattr(providers, "_upload_with_failover", verified_result)
    base = dict(sku="ortak", barcode="001", sheet="Ürünler", excel_row=4, workbook_sha="book",
                reference_id="source", result_sha=sha, cell_jobs=True)
    uploaded = [product_sources.upload_result(dict(base, cell=cell, slot=slot, barcode=barcode), path)
                for cell, slot, barcode in (("C4", 1, "001"), ("D4", 2, "001"), ("J4", 8, ""))]
    identities = [json.loads(receipt)["identity"] for _, receipt in uploaded]
    assert [identity["cell"] for identity in identities] == ["C4", "D4", "J4"]
    assert len({identity["cloud_folder"] for identity in identities}) == 3
    assert len({url for url, _ in uploaded}) == 3
    assert uploaded[-1][0].endswith("_hucre-J4_08.png") and identities[-1]["barcode"] == ""
