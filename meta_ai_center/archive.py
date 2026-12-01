from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops, ImageOps, ImageStat

from .storage_space import MAX_IMAGE_BYTES, StorageSpaceUnavailable, is_disk_full, require_space
from .store import Store


def safe_name(value: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).strip(' .')[:70]
    if not value or re.match(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)', value, re.I):
        value = 'Hesap_' + value
    return value


def file_hash(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(block)
    return sha.hexdigest()


def inspect(path: Path):
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_IMAGE_BYTES:
        raise ValueError('Dosya yok, boş veya 128 MB sınırını aşıyor.')
    with Image.open(path) as image:
        image.verify()
    with Image.open(path) as image:
        image.load()
        width, height = image.size
        extension = {'JPEG': 'jpg', 'PNG': 'png', 'WEBP': 'webp', 'GIF': 'gif', 'AVIF': 'avif'}.get(image.format)
    if not extension or min(width, height) < 1:
        raise ValueError('Desteklenen, açılabilir bir görsel gerekli.')
    return width, height, extension


def noticeably_changed(reference, output):
    """Reject a returned original even when it was resized or re-encoded."""
    def thumbnail(path):
        with Image.open(path) as source:
            return ImageOps.exif_transpose(source).convert('RGB').resize((96, 96), Image.Resampling.LANCZOS)
    delta = ImageChops.difference(thumbnail(reference), thumbnail(output))
    return sum(ImageStat.Stat(delta).mean) / 3 > 1


PRODUCT_ORBIT_SHA = '3db3fa9c7542d64c46f548429f5bd473d3917e873109449c3b5d9577c7032355'
PRODUCT_ORBIT_KEY = re.compile(r'(?:(?:https://)?(?:www\.)?meta\.ai)?/images/cot_logo_static/orbit\.png(?:[?#].*)?', re.I)


def verify_product_result(sha, width=None, height=None, output_key=''):
    if (sha == PRODUCT_ORBIT_SHA or PRODUCT_ORBIT_KEY.fullmatch(str(output_key or ''))
            or (width is not None and height is not None and max(width, height) <= 240)):
        raise ValueError('Meta AI durum simgesi veya küçük önizleme ürün fotoğrafı olarak kabul edilmez.')


class Archive:
    def __init__(self, store: Store, root: Path, download_roots=None):
        self.store, self.root = store, root.resolve()
        self.download_roots = [Path(x).resolve() for x in (download_roots or [Path.home() / 'Downloads'])]
        self._verified_copies = {}

    def folder_name(self, account_id, run_id=None, *, remember=True):
        if not run_id:
            return 'Akışsız'
        run = self.store.one('SELECT recipe FROM runs WHERE id=? AND account_id=?', (run_id, account_id))
        if not run:
            raise ValueError('Üretim oturumu hesaba ait değil.')
        recipe = json.loads(run['recipe'])
        flow_id = recipe.get('flow_id')
        flow = self.store.one('SELECT name FROM flows WHERE id=?', (flow_id,)) if flow_id else None
        name = safe_name((flow['name'] if flow else recipe.get('flow_name')) or 'Akışsız')
        if not flow_id:
            return name
        # A category owns its directory even if its display name is later edited.
        # Names which Windows treats as equal must never merge distinct flows.
        key = 'flow_archive_folder_' + flow_id
        with self.store.transaction():
            saved = self.store.setting(key)
            if saved:
                return saved
            peers = self.store.all('SELECT id,name FROM flows ORDER BY created,id')
            owner = next((p['id'] for p in peers if safe_name(p['name']).casefold() == name.casefold()), flow_id)
            used = {json.loads(row['value']).casefold() for row in self.store.all(
                "SELECT value FROM settings WHERE key LIKE 'flow_archive_folder_%'")}
            folder = name if owner == flow_id and name.casefold() not in used else name + '_' + flow_id
            if remember:
                self.store.set_setting(key, folder)
            return folder

    def for_run(self, account_id, sha, run_id=None):
        """Return a verified physical file in this category, reusing local bytes."""
        return self._category_file(sha, self.root / self.folder_name(account_id, run_id))

    def verify_run_files(self, account_id, run_id, shas):
        folder = self.root / self.folder_name(account_id, run_id)
        try:
            return all(self._category_file(sha, folder) for sha in shas)
        except (OSError, ValueError, Image.DecompressionBombError):
            return False

    def download_space(self, size=MAX_IMAGE_BYTES):
        require_space(*((path, size) for path in self.download_roots), (self.root, size))

    def cleanup_copies(self, account_id, run_id, keys):
        """Match this run's media records and recheck the existing archive bytes."""
        if not keys or not run_id:
            return {}
        folder = self.root / self.folder_name(account_id, run_id, remember=False)
        if not folder.resolve().is_relative_to(self.root.resolve()):
            return {}
        marks = ','.join('?' for _ in keys)
        rows = self.store.all(f"""SELECT m.source_key,a.* FROM media m JOIN artifacts a ON a.sha256=m.sha256
            WHERE m.account_id=? AND m.run_id=? AND m.source_key IN ({marks})""", (account_id, run_id, *keys))
        result, verified = {}, {}
        for row in rows:
            sha = row['sha256']
            target = folder / (sha + Path(row['path']).suffix)
            if sha not in verified:
                try:
                    verified[sha] = (target.resolve() == target and target.stat().st_size == row['bytes']
                                     and file_hash(target) == sha)
                except (OSError, ValueError):
                    verified[sha] = False
            if verified[sha]:
                result[row['source_key']] = {**row, 'path': str(target)}
        return result

    def _category_file(self, sha, folder):
        row = self.store.one('SELECT * FROM artifacts WHERE sha256=?', (sha,))
        if not row:
            return None
        target = folder / (sha + Path(row['path']).suffix)
        try:
            stat = target.stat()
            fingerprint = (stat.st_size, stat.st_mtime_ns)
            if stat.st_size == row['bytes'] and (self._verified_copies.get(str(target)) == fingerprint or
                    (inspect(target) and file_hash(target) == sha)):
                self._verified_copies[str(target)] = fingerprint
                return {**row, 'path': str(target), 'mtime': stat.st_mtime_ns}
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
        existing = self.valid(sha)
        if not existing:
            return None
        self._copy_file(Path(existing['path']), target, sha)
        stat = target.stat()
        self._verified_copies[str(target)] = (stat.st_size, stat.st_mtime_ns)
        return {**existing, 'path': str(target), 'mtime': stat.st_mtime_ns}

    @staticmethod
    def _copy_file(source, destination, sha):
        if source == destination:
            return
        if destination.is_file() and file_hash(destination) == sha:
            return
        require_space((destination.parent, source.stat().st_size))
        pending = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, pending = tempfile.mkstemp(prefix='.indiriliyor_', dir=destination.parent)
            with os.fdopen(fd, 'wb') as out, source.open('rb') as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            if file_hash(Path(pending)) != sha:
                raise ValueError('Arşiv kopyası doğrulanamadı.')
            try:
                os.replace(pending, destination)
            except PermissionError:
                # Another profile may have published and opened the same bytes on Windows.
                if not destination.is_file() or file_hash(destination) != sha:
                    raise
        except OSError as exc:
            if is_disk_full(exc):
                raise StorageSpaceUnavailable(f'Disk bekleniyor. {destination.parent} için boş alan açın.') from exc
            raise
        finally:
            if pending is not None:
                Path(pending).unlink(missing_ok=True)

    def valid(self, sha, force=False):
        row = self.store.one('SELECT * FROM artifacts WHERE sha256=?', (sha,))
        if not row:
            return None
        path = Path(row['path'])
        try:
            stat = path.stat()
            if stat.st_size != row['bytes']:
                return None
            if force or stat.st_mtime_ns != row['mtime']:
                inspect(path)
                if file_hash(path) != sha:
                    return None
                with self.store.transaction() as db:
                    db.execute('UPDATE artifacts SET mtime=?,verified=? WHERE sha256=?', (stat.st_mtime_ns, time.time(), sha))
            return row
        except (OSError, ValueError, Image.DecompressionBombError):
            return None

    def receipt(self, sha):
        """Successful download identity, independent of the file's current location."""
        row = self.store.one('SELECT * FROM artifacts WHERE sha256=?', (sha,))
        return {**row, 'downloaded': True} if row else None

    def sources(self, account_id, keys, run_id=None, *, history=False):
        keys = list(dict.fromkeys(str(x)[:6000] for x in keys[:180]))
        if not keys:
            return {}
        marks = ','.join('?' for _ in keys)
        rows = self.store.all(f"""SELECT m.source_key,a.* FROM media m JOIN artifacts a ON a.sha256=m.sha256
                                WHERE m.account_id=? AND m.source_key IN ({marks})""", (account_id,*keys))
        verified, result = {}, {}
        for row in rows:
            sha = row['sha256']
            if sha not in verified:
                artifact = self.for_run(account_id, sha, run_id) if run_id else self.valid(sha)
                verified[sha] = artifact or (row if history else None)
            if artifact := verified[sha]:
                result[row['source_key']] = {key:artifact[key] for key in ('sha256','path','bytes','width','height')}
        return result

    def alias(self, account_id, source_key, sha, run_id=None, *, scoped_series=False):
        if not source_key or len(source_key) > 6000:
            raise ValueError('Görsel kaynak kimliği eksik veya çok uzun.')
        if run_id and not self.store.one('SELECT id FROM runs WHERE id=? AND account_id=?', (run_id, account_id)):
            raise ValueError('Arşiv oturumu bu hesaba ait değil.')
        with self.store.transaction() as db:
            if scoped_series and db.execute("""SELECT 1 FROM media WHERE account_id=? AND source_key=?
                    AND (run_id IS NOT ? OR sha256!=?)""", (account_id,source_key,run_id,sha)).fetchone():
                raise ValueError('Görsel başka kayda veya başka bir dosyaya ait. Medya sahipliği değişmedi.')
            db.execute('INSERT OR REPLACE INTO media VALUES(?,?,?,?,?)',
                       (account_id, source_key, sha, run_id, time.time()))

    @staticmethod
    def _verify_edit_command(db, command_id, account_id, run_id, source_key, sha):
        if not command_id:
            return
        current = db.execute("""SELECT json_extract(r.recipe,'$.mode') AS mode FROM commands c JOIN runs r ON r.id=c.run_id
            WHERE c.id=? AND c.run_id=? AND c.account_id=? AND c.state='dispatched'
            AND c.kind='save_edit' AND r.account_id=c.account_id AND r.state IN ('running','paused')
            AND (r.phase='edit_save' OR (r.phase='single_save' AND json_extract(c.payload,'$.output_key')=?))""",
                             (command_id, run_id, account_id, source_key)).fetchone()
        existing = db.execute('SELECT sha256,run_id FROM media WHERE account_id=? AND source_key=?',
                              (account_id, source_key)).fetchone()
        if not current or (existing and (existing['sha256'] != sha or existing['run_id'] != run_id)):
            raise ValueError('İndirme sırasında etkin komut veya ürünün doğrulanmış dosyası değişti.')
        return current['mode']=='background_edit'

    def commit(self, account_id, source_key, filename, expected_sha, run_id=None, *, edit_command_id=None, scoped_series=False):
        if not re.fullmatch('[0-9a-f]{64}', str(expected_sha)):
            raise ValueError('Geçerli dosya özeti gerekli.')
        product = False
        if edit_command_id:
            with self.store.transaction() as db:
                product = self._verify_edit_command(db, edit_command_id, account_id, run_id, source_key, expected_sha)
        source = Path(filename).resolve()
        if not any(source.is_relative_to(root) for root in self.download_roots):
            raise ValueError('Dosya izin verilen Chrome indirme klasörünün dışında. Ayarlardan doğru klasörü belirtin.')
        width, height, ext = inspect(source)
        if product:
            verify_product_result(expected_sha, width, height)
        if file_hash(source) != expected_sha:
            raise ValueError('Diskteki dosya doğrulanan görselle eşleşmiyor.')
        previous = self.for_run(account_id, expected_sha, run_id)
        if previous:
            with self.store.transaction() as db:
                self._verify_edit_command(db, edit_command_id, account_id, run_id, source_key, expected_sha)
                self.alias(account_id, source_key, expected_sha, run_id, scoped_series=scoped_series)
            return {**previous, 'duplicate': True}
        account = self.store.one('SELECT id FROM accounts WHERE id=?', (account_id,))
        if not account:
            raise ValueError('Hesap bulunamadı.')
        folder = self.root / self.folder_name(account_id, run_id)
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / f'{expected_sha}.{ext}'
        self._copy_file(source, destination, expected_sha)
        stat = destination.stat()
        with self.store.transaction() as db:
            self._verify_edit_command(db, edit_command_id, account_id, run_id, source_key, expected_sha)
            db.execute('INSERT OR REPLACE INTO artifacts VALUES(?,?,?,?,?,?,?)',
                       (expected_sha, str(destination), stat.st_size, width, height, stat.st_mtime_ns, time.time()))
            self.alias(account_id, source_key, expected_sha, run_id, scoped_series=scoped_series)
        self._verified_copies[str(destination)] = (stat.st_size, stat.st_mtime_ns)
        return {'path': str(destination), 'sha256': expected_sha, 'bytes': stat.st_size,
                'width': width, 'height': height, 'duplicate': False}
