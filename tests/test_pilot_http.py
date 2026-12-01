import http.client
import json
import threading
from pathlib import Path
from urllib.parse import quote
from zipfile import ZIP_STORED, ZipFile

from openpyxl import Workbook

from meta_ai_center.server import make_server


def test_large_excel_http_import_stays_local_and_never_starts_work(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(["Barkod", "Görsel 1"])
    for index in range(22):
        sheet.append([str(10000 + index), "https://example.org/source.jpg"])
    filename = "Büyük ürün listesi.xlsx"
    path = tmp_path / filename
    book.save(path)
    with ZipFile(path, "a", compression=ZIP_STORED) as archive:
        archive.writestr("xl/media/unused.dat", bytes(17 * 1024 * 1024))

    center, server = make_server(Path(__file__).resolve().parents[1], tmp_path / "app", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def post(headers, body):
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=15)
        try:
            client.request("POST", "/ui/pilot-workbook", body=body, headers=headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()
    try:
        auth = {"Authorization": "Bearer " + center.ui_key, "X-Workbook-Name": quote(filename)}
        assert post({}, b"small")[0] == 401
        assert post({**auth, "Origin": "https://example.org"}, b"small")[0] == 403
        assert post(auth, b"invalid")[0] == 400
        assert not list(center.pilot.files.glob("*.part"))
        with path.open("rb") as body:
            status, result = post({**auth, "Content-Length": str(path.stat().st_size)}, body)
        assert status == 200, result
        state = center.ui_action("/ui/pilot-state", {"batch_id": result["batch_id"]})
        assert len(state["items"]) == 20
        assert state["batch"]["filename"] == filename
        assert state["items"][-1]["cell"] == "B21"
        assert center.store.all("SELECT id FROM runs") == []
        assert not list(center.pilot.files.glob("*.part"))
    finally:
        server.shutdown()
        server.server_close()
        center.pilot.close()
        center.store.close()
