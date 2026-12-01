"""Apply a source-only update after protecting the active database."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import stat
from pathlib import Path
from uuid import UUID, uuid4

from .maintenance_backup import create_backup, read_database, read_path_setting, tables
from .storage_layout import StorageLayout, installation_lock


CENTER_DIR = "meta_ai_center"
EXTENSION_DIR = "MetaAI_Toplu_Indirici_v2_1"
ROOT_FILES = {"META_AI_MERKEZ.bat", "BASLATMA_BILGISI.txt", "requirements.txt"}
EXTENSION_SUFFIXES = {".js", ".json", ".html", ".css", ".bat", ".txt", ".png", ".svg"}
REQUIRED = {
    "META_AI_MERKEZ.bat", f"{CENTER_DIR}/server.py", f"{CENTER_DIR}/launcher.py",
    f"{EXTENSION_DIR}/manifest.json", f"{EXTENSION_DIR}/background.js",
}


def managed(path):
    parts = path.parts
    if len(parts) == 1:
        return parts[0] in ROOT_FILES
    if len(parts) == 2 and parts[0] == CENTER_DIR:
        return path.suffix == '.py' or path.name in {'README.md', 'PLAN.md'}
    if len(parts) == 3 and parts[:2] == (CENTER_DIR, 'web'):
        return path.suffix in {'.js', '.css', '.html'}
    if len(parts) == 3 and parts[:2] == (EXTENSION_DIR, 'tests'):
        return path.suffix == '.cjs'
    if len(parts) == 2 and parts[0] == 'tests':
        return path.suffix == '.py'
    return len(parts) == 2 and parts[0] == EXTENSION_DIR and path.suffix in EXTENSION_SUFFIXES


def safe_path(root, relative):
    path = root
    for part in relative.parts:
        path /= part
        try:
            details = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or getattr(details, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Güncelleme uygulama simgesel bağlantısına yazamaz: ' + relative.as_posix())
    return path


def source_files(source):
    dirs = (source, *(safe_path(source, Path(name)) for name in
                      (CENTER_DIR, CENTER_DIR + '/web', EXTENSION_DIR)))
    optional_dirs = tuple(safe_path(source, Path(name)) for name in ('tests', EXTENSION_DIR + '/tests'))
    files = {}
    for directory in (*dirs, *(folder for folder in optional_dirs if folder.exists())):
        if not directory.is_dir():
            raise ValueError('Güncelleme kaynak klasörü eksik: ' + directory.name)
        for item in sorted(directory.iterdir()):
            relative = item.relative_to(source)
            if not managed(relative):
                continue
            path = safe_path(source, relative)
            if not path.is_file():
                raise ValueError('Güncelleme kaynağında beklenen dosya eksik: ' + relative.as_posix())
            files[relative] = path
    if REQUIRED - {path.as_posix() for path in files}:
        raise ValueError('Merkez, eklenti veya tek başlatıcı güncelleme paketinde eksik.')
    return files


def reserve_default_port():
    # The previous release did not use the installation lock.
    port = socket.socket()
    try:
        if os.name == 'nt':
            port.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        port.bind(('127.0.0.1', 8766))
    except OSError as exc:
        port.close()
        raise ValueError('Merkez bağlantısı kullanımda. Güncelleme için Merkezi güvenle kapatın.') from exc
    return port


def atomic_json(path, value):
    pending = path.with_suffix('.part')
    with pending.open('w', encoding='utf-8') as output:
        json.dump(value, output)
        output.flush()
        os.fsync(output.fileno())
    os.replace(pending, path)


def restore_sources(layout, journal):
    info = json.loads(journal.read_text(encoding='utf-8'))
    workspace = safe_path(layout.temporary, Path('surum-' + UUID(info['id']).hex))
    for name, existed in info['targets']:
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or not managed(relative):
            raise ValueError('Güncelleme dönüş kaydı geçersiz.')
        target = safe_path(layout.base, relative)
        if existed:
            previous = safe_path(workspace / 'onceki', relative)
            scratch = workspace / 'geri.part'
            shutil.copyfile(previous, scratch)
            os.replace(scratch, target)
        else:
            target.unlink(missing_ok=True)
    journal.unlink()
    shutil.rmtree(workspace, ignore_errors=True)


def recover_pending_update(layout):
    journal = layout.temporary / 'surum-islemi.json'
    if journal.is_file():
        with installation_lock(layout), reserve_default_port():
            if journal.is_file():
                restore_sources(layout, journal)


def apply_update(base: Path, data: Path, source: Path) -> Path:
    layout = StorageLayout(base, data)
    source = source.resolve(strict=True)
    if layout.data != layout.base / 'meta_ai_center_data':
        raise ValueError('Kod güncellemesi, kurulu merkezin varsayılan veri konumunu gerektirir.')
    if source == layout.base:
        raise ValueError('Güncelleme kaynağı ayrı bir klasör olmalı.')
    safe_path(layout.base, layout.temporary.relative_to(layout.base))
    with installation_lock(layout), reserve_default_port():
        journal = layout.temporary / 'surum-islemi.json'
        if journal.is_file():
            restore_sources(layout, journal)
        paths = source_files(source)
        db = layout.data / 'center.sqlite3'
        with read_database(db) as current:
            if 'settings' in tables(current):
                for key, fallback in (('download_root', layout.default_download), ('archive_root', layout.default_archive)):
                    folder = read_path_setting(current, key, fallback)
                    for directory in (layout.base / CENTER_DIR, layout.base / EXTENSION_DIR):
                        if folder.is_relative_to(directory) or directory.is_relative_to(folder):
                            raise ValueError('Güncelleme durdu. İndirme ve arşiv klasörleri uygulama kodundan ayrı olmalı.')
        backup = create_backup(db, reason='before-update')
        update_id = uuid4().hex
        workspace = layout.temporary / ('surum-' + update_id)
        workspace.mkdir()
        entries = []
        try:
            for relative, origin in paths.items():
                target = safe_path(layout.base, relative)
                payload = origin.read_bytes()
                exists = target.is_file()
                if exists and hashlib.sha256(payload).digest() == hashlib.sha256(target.read_bytes()).digest():
                    continue
                if relative.suffix == '.py':
                    compile(payload, relative.as_posix(), 'exec')
                if relative.as_posix() == f"{EXTENSION_DIR}/manifest.json":
                    json.loads(payload)
                staged = workspace / 'yeni' / relative
                staged.parent.mkdir(parents=True, exist_ok=True)
                with staged.open('xb') as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                if exists:
                    previous = workspace / 'onceki' / relative
                    previous.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(target, previous)
                entries.append((relative.as_posix(), exists))
            atomic_json(journal, {'id': update_id, 'targets': entries})
            # New dependencies must exist before the launcher can be replaced.
            for name, _ in sorted(entries, key=lambda item: item[1]):
                relative = Path(name)
                target = layout.base / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(workspace / 'yeni' / relative, target)
            journal.unlink()
        except BaseException:
            if journal.exists():
                restore_sources(layout, journal)
            raise
        finally:
            if not journal.exists():
                shutil.rmtree(workspace, ignore_errors=True)
        return backup
