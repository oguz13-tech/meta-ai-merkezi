from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
import uuid
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .mailbox import protect, unprotect

FORMAT = 1
DATABASE_FILE = "center.sqlite3.dpapi"
MANIFEST_FILE = "dosya_listesi.json"
CHUNK_SIZE = 1024 * 1024
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".bmp", ".tif", ".tiff"}
SHA256 = re.compile(r"[0-9a-f]{64}")
EXCEL_CELL = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")


def read_database(path, *, immutable=False):
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        uri += "&immutable=1"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def digest_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def windows_disk_numbers():
    if os.name != "nt":
        return {}
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Get-Partition | Where-Object DriveLetter | Select-Object DriveLetter,DiskNumber | ConvertTo-Json -Compress"],
            capture_output=True, text=True, check=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
        mapping = json.loads(result.stdout or "[]")
        if isinstance(mapping, dict):
            mapping = [mapping]
        return {f'{row["DriveLetter"].upper()}:': row["DiskNumber"] for row in mapping}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        return {}


def backup_root(database, destination):
    configured = destination or os.environ.get("META_AI_BACKUP_ROOT")
    if configured:
        root = Path(configured).expanduser().resolve()
    else:
        root = database.parent.parent / "Yedekler"
        disks = windows_disk_numbers()
        source_disk = disks.get(database.drive.upper())
        if source_disk is not None:
            for drive, disk in sorted(disks.items()):
                if disk == source_disk:
                    continue
                candidate = Path(drive + "/MetaAI_Yedekler")
                try:
                    candidate.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=candidate):
                        pass
                except OSError:
                    continue
                root = candidate
                break
    base = database.parent.parent
    protected = (database.parent, base / 'meta_ai_center', base / 'MetaAI_Toplu_Indirici_v2_1',
                 base / 'Gecici', base / 'Deneme_Sonuclari', base / 'Indirmeler', base / 'Gorsel_Arsivi')
    if any(root.is_relative_to(folder.resolve()) for folder in protected):
        raise ValueError("Yedek için uygulama kodu, veri ve çalışma klasörlerinden ayrı bir hedef seçin.")
    root.mkdir(parents=True, exist_ok=True)
    return root


def tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def read_path_setting(db, key, fallback):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return fallback
    value = json.loads(row[0])
    if not isinstance(value, str) or not Path(value).is_absolute():
        return fallback
    return Path(value).resolve()


def local_files(root, suffixes):
    result = set()
    for folder, folders, filenames in os.walk(root, followlinks=False):
        safe_folders = []
        for name in folders:
            try:
                entry = Path(folder, name).lstat()
            except FileNotFoundError:
                continue
            attributes = getattr(entry, "st_file_attributes", 0)
            if stat.S_ISDIR(entry.st_mode) and not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                safe_folders.append(name)
        folders[:] = safe_folders
        for name in filenames:
            path = Path(folder, name)
            if path.suffix.lower() in suffixes and not path.is_symlink() and path.resolve().is_relative_to(root):
                result.add(path)
    return result


def inventory(db, data, package, names):
    files = []
    downloads = read_path_setting(db, "download_root", Path.home() / "Downloads") if "settings" in names else Path.home() / "Downloads"
    archive = read_path_setting(db, "archive_root", downloads / "MetaAI_Arsiv") if "settings" in names else downloads / "MetaAI_Arsiv"
    paths = {"kaynak_excel": {}, "referans": {}, "arsiv": {}}
    book_root = (data / "product_pilot").resolve()
    reference_root = (data / "references").resolve()
    for label, root, suffixes in (("kaynak_excel", book_root, {".xlsx"}),
                                  ("referans", reference_root, IMAGE_SUFFIXES),
                                  ("arsiv", archive, IMAGE_SUFFIXES)):
        for path in local_files(root, suffixes):
            if label == "kaynak_excel" and not SHA256.fullmatch(path.stem):
                continue
            paths[label][path] = path.stem if SHA256.fullmatch(path.stem) else None
    if "pilot_batches" in names:
        for row in db.execute("SELECT DISTINCT workbook_sha FROM pilot_batches"):
            sha = row[0]
            if SHA256.fullmatch(sha):
                paths["kaynak_excel"][book_root / f"{sha}.xlsx"] = sha
    if "artifacts" in names:
        for sha, filename in db.execute("SELECT sha256,path FROM artifacts"):
            path = Path(filename)
            if path.is_absolute() and path.suffix.lower() in IMAGE_SUFFIXES:
                paths["arsiv"][path] = sha
    if "settings" in names:
        for key, value in db.execute("SELECT key,value FROM settings WHERE key GLOB 'reference_*'"):
            sha = key.removeprefix("reference_")
            if not SHA256.fullmatch(sha):
                continue
            path = Path(json.loads(value).get("path", ""))
            if path.is_absolute() and path.suffix.lower() in IMAGE_SUFFIXES:
                paths["referans"][path] = sha
    for kind, entries in paths.items():
        for path, sha in sorted(entries.items()):
            item = {"tur": kind, "yol": str(path), "sha256": sha}
            try:
                stat = path.stat()
            except FileNotFoundError:
                item["durum"] = "eksik"
            else:
                item.update(durum="mevcut", bayt=stat.st_size, mtime_ns=stat.st_mtime_ns)
                if (kind == "kaynak_excel" and not path.is_symlink()
                        and path.resolve().is_relative_to(book_root) and stat.st_size > 0):
                    relative = Path("product_pilot", path.name)
                    target = package / relative
                    target.parent.mkdir(exist_ok=True)
                    shutil.copyfile(path, target)
                    if digest_file(target) == sha:
                        item["yedek_yolu"] = relative.as_posix()
                    else:
                        target.unlink()
                        item["durum"] = "ozet_eslesmedi"
            files.append(item)
    return files, {"arsiv": str(archive), "indirme": str(downloads)}


def assert_database(db):
    if [row[0] for row in db.execute("PRAGMA quick_check")] != ["ok"]:
        raise ValueError("SQLite bütünlük kontrolü başarısız.")


def create_backup(database: Path, *, destination: Path | None = None, reason: str = "manual") -> Path:
    database = database.resolve(strict=True)
    if reason not in {"manual", "before-schema", "before-update", "before-recovery"}:
        raise ValueError("Yedekleme nedeni geçersiz.")
    root = backup_root(database, destination)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = root / f"{stamp}-{reason}-{uuid.uuid4().hex[:8]}"
    pending = Path(tempfile.mkdtemp(prefix=".tamamlanmamis-", dir=root))
    deadline = time.monotonic() + 45

    def keep_snapshot_bounded(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite yedeği zaman aşımına uğradı. Diğer bakım işleminin bitmesini bekleyip yeniden deneyin.")

    try:
        with read_database(database) as live, closing(sqlite3.connect(":memory:")) as snapshot:
            live.backup(snapshot, pages=256, progress=keep_snapshot_bounded, sleep=0.05)
            assert_database(snapshot)
            names = tables(snapshot)
            data = snapshot.serialize()
            files, roots = inventory(snapshot, database.parent, pending, names)
        with (pending / DATABASE_FILE).open("x", encoding="ascii", newline="\n") as secure:
            for position in range(0, len(data), CHUNK_SIZE):
                text = base64.b64encode(data[position:position + CHUNK_SIZE]).decode("ascii")
                secure.write(protect(text) + "\n")
        manifest = {"bicim": FORMAT, "neden": reason, "utc": stamp, "kaynak_veri": str(database.parent),
                    "kaynak_klasorler": roots, "veritabani_sha256": hashlib.sha256(data).hexdigest(), "dosyalar": files}
        (pending / MANIFEST_FILE).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.rename(backup)
        return backup
    finally:
        if pending.exists():
            shutil.rmtree(pending)


def restore_database(package, database, expected_sha):
    digest = hashlib.sha256()
    with (package / DATABASE_FILE).open(encoding="ascii") as secure, database.open("xb") as output:
        for line in secure:
            raw = base64.b64decode(unprotect(line.rstrip("\r\n")), validate=True)
            digest.update(raw)
            output.write(raw)
    if digest.hexdigest() != expected_sha:
        raise ValueError("Geri açılan SQLite özeti yedekle eşleşmedi.")


def restore_workbooks(package, target, manifest):
    sources = {}
    for item in manifest["dosyalar"]:
        sha = item.get("sha256")
        if not isinstance(sha, str) or not SHA256.fullmatch(sha):
            continue
        expected = f"product_pilot/{sha}.xlsx"
        if item.get("tur") != "kaynak_excel" or item.get("yedek_yolu") != expected:
            continue
        restored = target / expected
        restored.parent.mkdir(exist_ok=True)
        shutil.copyfile(package / expected, restored)
        if digest_file(restored) != sha:
            raise ValueError("Geri açılan kaynak Excel özeti eşleşmedi.")
        sources[sha] = restored
    return sources


def sample_pilot(db, sources, batch_id):
    candidates = db.execute("""SELECT b.id,b.workbook_sha,count(i.id) AS jobs
        FROM pilot_batches b JOIN pilot_items i ON i.batch_id=b.id
        WHERE (? IS NULL OR b.id=?) GROUP BY b.id ORDER BY jobs DESC,b.created DESC""", (batch_id, batch_id))
    for batch, sha, _ in candidates:
        if sha in sources:
            return batch, sources[sha]
    raise ValueError("Yedekte kaynak Excel'i ve gerçek işi bulunan bir grup seçilemedi.")


def verify_export(db, names, batch, source, output):
    from openpyxl import load_workbook
    from openpyxl.utils.cell import coordinate_to_tuple

    links = []
    if "pilot_quality_attempts" in names:
        links = db.execute("""SELECT i.sheet,i.cell,i.link FROM pilot_items i
            JOIN pilot_quality_attempts q ON q.item_id=i.id AND q.run_id=i.run_id AND q.verdict='pass'
            WHERE i.batch_id=? AND i.status='linked' AND i.link!='' AND i.receipt!='' ORDER BY i.rowid""", (batch,)).fetchall()
    if links:
        from .product_workbook import write_linked_workbook

        write_linked_workbook(source, output, links)
        book = load_workbook(output, read_only=True)
        try:
            sheet_cells = defaultdict(dict)
            for sheet, cell, url in links:
                sheet_cells[sheet][coordinate_to_tuple(cell)] = url
            for sheet, expected in sheet_cells.items():
                min_row = min(row for row, _ in expected)
                max_row = max(row for row, _ in expected)
                min_col = min(col for _, col in expected)
                max_col = max(col for _, col in expected)
                rows = book[sheet].iter_rows(min_row=min_row, max_row=max_row, min_col=min_col,
                                             max_col=max_col, values_only=True)
                for row_number, row in enumerate(rows, min_row):
                    for col_number, value in enumerate(row, min_col):
                        position = row_number, col_number
                        if position in expected and expected.pop(position) != value:
                            raise ValueError("Çıktı Excel'inde doğrulanmış bağlantı eşleşmedi.")
                if expected:
                    raise ValueError("Çıktı Excel'inde doğrulanmış bağlantı eksik.")
        finally:
            book.close()
    return len(links)


def verify_job_workbook(db, batch, source, target):
    from openpyxl import Workbook, load_workbook

    rows = db.execute("""SELECT i.id,i.sku,i.sheet,i.cell,coalesce(r.state,i.status),a.sha256,a.path
        FROM pilot_items i LEFT JOIN runs r ON r.id=i.run_id
        LEFT JOIN artifacts a ON a.sha256=json_extract(r.recipe,'$.result_sha256')
        WHERE i.batch_id=? ORDER BY i.rowid""", (batch,)).fetchall()
    source_book = load_workbook(source, read_only=True)
    try:
        if any(row[2] not in source_book.sheetnames or not EXCEL_CELL.fullmatch(row[3]) for row in rows):
            raise ValueError("Gerçek iş kaydı kaynak Excel sayfasıyla eşleşmedi.")
    finally:
        source_book.close()
    output = target / "Geri_Yukleme_Is_Kayitlari.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "İş kayıtları"
    sheet.append(["İş", "SKU", "Sayfa", "Hücre", "Durum", "Doğrulanmış yerel görsel"])
    expected_links = []
    for item, sku, tab, cell, status, sha, filename in rows:
        link = None
        path = Path(filename) if filename else None
        if (status == "completed" and sha and SHA256.fullmatch(sha) and path
                and path.suffix.lower() in IMAGE_SUFFIXES and path.is_file() and digest_file(path) == sha):
            archive = target / "Dogrulanan_Gorseller"
            archive.mkdir(exist_ok=True)
            copy = archive / (sha + path.suffix.lower())
            if not copy.exists():
                shutil.copyfile(path, copy)
            if digest_file(copy) != sha:
                raise ValueError("Kopyalanan çıktı görseli değişti.")
            link = copy.relative_to(target).as_posix()
        expected_links.append(link)
        sheet.append([item, sku, tab, cell, status, link])
        if link:
            sheet.cell(sheet.max_row, 6).hyperlink = link
        for column in (1, 2, 3, 4, 5, 6):
            if sheet.cell(sheet.max_row, column).value is not None:
                sheet.cell(sheet.max_row, column).data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in {"A": 35, "B": 21, "C": 24, "D": 12, "E": 18, "F": 88}.items():
        sheet.column_dimensions[column].width = width
    book.save(output)
    book.close()
    checked = load_workbook(output)
    try:
        actual = list(checked.active.iter_rows(min_row=2))
        if len(actual) != len(rows) or any(tuple(cell.value for cell in row[:5]) != tuple(value or None for value in expected[:5])
                                           for row, expected in zip(actual, rows)):
            raise ValueError("Çıktı Excel'indeki iş kayıtları geri açılan veritabanıyla eşleşmedi.")
        actual_links = [row[5].hyperlink.target if row[5].hyperlink else None for row in actual]
        if actual_links != expected_links:
            raise ValueError("Çıktı Excel'indeki yerel görsel bağlantıları eksik veya farklı.")
    finally:
        checked.close()
    return len(rows), sum(link is not None for link in expected_links)


def restore_check(package: Path, target: Path, *, live_data: Path, batch_id: str | None = None) -> dict:
    package = package.resolve(strict=True)
    target = target.resolve()
    manifest = json.loads((package / MANIFEST_FILE).read_text(encoding="utf-8"))
    if manifest["bicim"] != FORMAT:
        raise ValueError("Desteklenmeyen yedek biçimi.")
    excluded = [package, live_data.resolve(), Path(manifest["kaynak_veri"]).resolve()]
    excluded.extend(Path(path).resolve() for path in manifest["kaynak_klasorler"].values())
    if any(target.is_relative_to(path) for path in excluded) or (target.exists() and any(target.iterdir())):
        raise ValueError("Geri yükleme denemesi için canlı klasörlerden ayrı, boş bir klasör seçin.")
    target.mkdir(parents=True, exist_ok=True)
    database = target / "center.sqlite3"
    with tempfile.TemporaryDirectory(prefix=".geri-yukleme-", dir=target) as staging:
        restored = Path(staging) / database.name
        restore_database(package, restored, manifest["veritabani_sha256"])
        restored.rename(database)
    sources = restore_workbooks(package, target, manifest)
    with read_database(database, immutable=True) as db:
        assert_database(db)
        names = tables(db)
        runs = db.execute("SELECT count(*) FROM runs").fetchone()[0]
        batch, source = sample_pilot(db, sources, batch_id)
        jobs, images = verify_job_workbook(db, batch, source, target)
        links = verify_export(db, names, batch, source, target / "Geri_Yukleme_Link_Merkezi.xlsx")
    summary = {"sqlite_butunluk": "ok", "is_kaydi": runs, "excel_is_satiri": jobs, "yerel_gorsel": images,
               "link_merkezi_hucresi": links, "geri_acilan_kaynak_excel": len(sources), "hedef": str(target)}
    (target / "SONUC.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--destination", type=Path)
    restore = commands.add_parser("restore-check")
    restore.add_argument("package", type=Path)
    restore.add_argument("target", type=Path)
    restore.add_argument("--batch")
    args = parser.parse_args()
    try:
        if args.command == "backup":
            print(create_backup(args.data / "center.sqlite3", destination=args.destination))
        else:
            print(json.dumps(restore_check(args.package, args.target, live_data=args.data, batch_id=args.batch),
                             ensure_ascii=False))
    except (AttributeError, KeyError, OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Bakım işlemi tamamlanamadı. {error}\n")


if __name__ == "__main__":
    main()
