"""Storage locations shared by the launcher and the application."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path


class StorageLayout:
    def __init__(self, base: Path, data: Path):
        self.base, self.data = base.resolve(), data.resolve()
        siblings = self.data == self.base / 'meta_ai_center_data'
        root = self.base if siblings else self.data.parent
        prefix = '' if siblings else self.data.name + '_'
        self.profiles = self.data / 'profiles'
        self.references = self.data / 'references'
        self.workbooks = self.data / 'product_pilot'
        self.outputs = root / ('Deneme_Sonuclari' if siblings else prefix + 'Ciktilar')
        self.temporary = root / (prefix + 'Gecici')
        self.default_download = root / (prefix + 'Indirmeler')
        self.default_archive = root / (prefix + 'Gorsel_Arsivi')
        self.extension = self.base / 'MetaAI_Toplu_Indirici_v2_1'

    def validate_media_folders(self, download, archive):
        protected = (self.base / 'meta_ai_center', self.extension, self.data,
                     self.outputs, self.temporary, self.base / 'Tasima_Yedekleri', self.base / 'Yedekler')
        for folder in (download, archive):
            original = folder.resolve()
            if any(original.is_relative_to(other.resolve()) or other.resolve().is_relative_to(original)
                   for other in protected):
                raise ValueError('İndirme ve arşiv klasörlerini uygulama, veri, çıktı, geçici dosya ve yedek klasörlerinden ayrı seçin.')
        if download == archive or download.is_relative_to(archive):
            raise ValueError('İndirme ve arşiv için ayrı klasörler seçin.')


class InstallationBusy(OSError):
    pass


@contextmanager
def installation_lock(layout: StorageLayout):
    """Serialize code updates against the serving process."""
    layout.temporary.mkdir(parents=True, exist_ok=True)
    with (layout.temporary / '.uygulama-kilidi').open('a+b') as lock:
        if not lock.seek(0, os.SEEK_END):
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise InstallationBusy('Merkez çalışıyor veya güncelleniyor. Güvenli kapanışı bekleyin.') from exc
        yield  # Closing the file releases the lock on both platforms.
