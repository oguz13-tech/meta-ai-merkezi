from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing

import pytest

from meta_ai_center.maintenance_backup import (
    DATABASE_FILE,
    MANIFEST_FILE,
    create_backup,
    read_database,
    restore_check,
    restore_database,
)


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")


def test_online_backup_includes_uncheckpointed_jobs_and_encrypts_database(tmp_path, monkeypatch):
    data = tmp_path / "live"
    data.mkdir()
    database = data / "center.sqlite3"
    backup_root = tmp_path / "backup"
    monkeypatch.setenv("META_AI_BACKUP_ROOT", str(backup_root))
    marker = "synthetic-private-test-value"
    with closing(sqlite3.connect(database)) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("PRAGMA wal_autocheckpoint=0")
        live.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY,secret TEXT)")
        live.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        original = database.read_bytes()
        live.execute("INSERT INTO jobs VALUES(1,?)", (marker,))
        live.commit()
        assert database.read_bytes() == original
        assert database.with_suffix(".sqlite3-wal").stat().st_size > 0
        package = create_backup(database, reason="before-schema")
        assert database.read_bytes() == original

    assert package.parent == backup_root
    metadata = (package / MANIFEST_FILE).read_text(encoding="utf-8")
    assert marker not in metadata
    assert marker.encode() not in (package / DATABASE_FILE).read_bytes()
    restored = tmp_path / "restored.sqlite3"
    restore_database(package, restored, json.loads(metadata)["veritabani_sha256"])
    with read_database(restored, immutable=True) as db:
        assert tuple(db.execute("SELECT * FROM jobs").fetchone()) == (1, marker)

    with pytest.raises(ValueError, match="canlı klasörlerden ayrı"):
        restore_check(package, data, live_data=data)
    with pytest.raises(ValueError, match="canlı klasörlerden ayrı"):
        restore_check(package, package / "restore", live_data=data)


def test_restore_native_export_uses_only_accepted_job_links(tmp_path):
    from openpyxl import Workbook, load_workbook

    from meta_ai_center.maintenance_backup import verify_export

    source = tmp_path / "source.xlsx"
    output = tmp_path / "output.xlsx"
    workbook = Workbook()
    workbook.active.title = "Ürün"
    workbook.active["C2"] = "source-before-link"
    workbook.active["C4"] = "hold-unverified-cell"
    workbook.save(source)
    workbook.close()

    expected = "https://example.test/image"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE pilot_items (id,batch_id,sheet,cell,link,run_id,status,receipt);
            CREATE TABLE pilot_quality_attempts (item_id,run_id,verdict);
        """)
        db.executemany("INSERT INTO pilot_items VALUES(?,?,?,?,?,?,?,?)", [
            ("1", "batch", "Ürün", "C2", expected, "run-1", "linked", "receipt"),
            ("2", "batch", "Ürün", "C4", expected, "run-2", "linked", ""),
        ])
        db.executemany("INSERT INTO pilot_quality_attempts VALUES(?,?,?)", [
            ("1", "run-1", "pass"),
            ("2", "run-2", "pass"),
        ])
        assert verify_export(db, {"pilot_quality_attempts"}, "batch", source, output) == 1

    workbook = load_workbook(output, read_only=True)
    try:
        assert workbook["Ürün"]["C2"].value == expected
        assert workbook["Ürün"]["C4"].value == "hold-unverified-cell"
    finally:
        workbook.close()
