from contextlib import closing, nullcontext

import pytest

from meta_ai_center import maintenance_backup, maintenance_update
from meta_ai_center.product_pilot import ProductPilot, SCHEMA
from meta_ai_center.store import Store


def make_package(root):
    files = {
        "META_AI_MERKEZ.bat": "@echo off",
        "meta_ai_center/server.py": "release = 2",
        "meta_ai_center/launcher.py": "release = 2",
        "meta_ai_center/web/index.html": "<title>New</title>",
        "MetaAI_Toplu_Indirici_v2_1/manifest.json": '{"version":"2"}',
        "MetaAI_Toplu_Indirici_v2_1/background.js": "const release = 2;",
    }
    for name, contents in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")


def test_source_update_backs_up_before_replacement_and_rolls_back(tmp_path, monkeypatch):
    base, source = tmp_path / "live", tmp_path / "source"
    make_package(source)
    make_package(base)
    data = base / "meta_ai_center_data"
    with closing(Store(data / "center.sqlite3")) as store:
        account = store.add_account("Preserved")
    saved = {}
    for filename in ("meta_ai_center_data/profiles/user.state", "Gorsel_Arsivi/result.png",
                     "Deneme_Sonuclari/old.xlsx", "Indirmeler/old.png", "Gecici/incoming.part"):
        path = base / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"keep")
        saved[path] = path.read_bytes()
    (source / "Gorsel_Arsivi").mkdir()
    (source / "Gorsel_Arsivi/result.png").write_bytes(b"ignore")
    server = base / "meta_ai_center/server.py"
    server.write_text("release = 1", encoding="utf-8")
    worker = base / "MetaAI_Toplu_Indirici_v2_1/background.js"
    worker.write_text("const release = 1;", encoding="utf-8")
    calls = []

    def backup(database, *, reason):
        with maintenance_backup.read_database(database) as db:
            assert db.execute("SELECT id FROM accounts").fetchone()[0] == account
        assert server.read_text(encoding="utf-8") == "release = 1"
        calls.append(reason)
        return tmp_path / "snapshot"

    original_replace = maintenance_update.os.replace

    def fail_after_one_change(origin, target):
        if target == worker and "yeni" in origin.parts:
            assert server.read_text(encoding="utf-8") == "release = 2"
            raise PermissionError("simulated write failure")
        original_replace(origin, target)

    monkeypatch.setattr(maintenance_update, "create_backup", backup)
    monkeypatch.setattr(maintenance_update, "reserve_default_port", nullcontext)
    with monkeypatch.context() as failure:
        failure.setattr(maintenance_update.os, "replace", fail_after_one_change)
        with pytest.raises(PermissionError):
            maintenance_update.apply_update(base, data, source)
    assert worker.read_text(encoding="utf-8") == "const release = 1;"
    assert server.read_text(encoding="utf-8") == "release = 1"
    assert maintenance_update.apply_update(base, data, source) == tmp_path / "snapshot"
    assert server.read_text(encoding="utf-8") == "release = 2"
    assert calls == ["before-update", "before-update"]
    assert {path: path.read_bytes() for path in saved} == saved


def test_existing_pilot_schema_is_untouched_if_backup_fails(tmp_path, monkeypatch):
    from types import SimpleNamespace

    with closing(Store(tmp_path / "center.sqlite3")) as store:
        with store.transaction() as db:
            db.execute(SCHEMA[0].replace(", cell_jobs INTEGER NOT NULL DEFAULT 0", ""))
            db.execute("INSERT INTO pilot_batches(id,filename,workbook_sha,created,prompt) "
                       "VALUES('legacy','source.xlsx','legacy',0,'prompt')")
        pilot = ProductPilot(SimpleNamespace(store=store, data=tmp_path))

        def failed_backup(database, *, reason):
            assert reason == "before-schema"
            with maintenance_backup.read_database(database) as db:
                assert "cell_jobs" not in {item["name"] for item in db.execute("PRAGMA table_info(pilot_batches)")}
            raise PermissionError("unavailable destination")

        monkeypatch.setattr(maintenance_backup, "create_backup", failed_backup)
        with pytest.raises(PermissionError):
            pilot.setup()
        assert store.one("SELECT id FROM pilot_batches") == {"id": "legacy"}
        assert "cell_jobs" not in {item["name"] for item in store.all("PRAGMA table_info(pilot_batches)")}
        assert not store.db.in_transaction
