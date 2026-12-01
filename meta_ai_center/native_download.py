"""Match a chat button click to Chromium's completed download in its owned profile."""
from contextlib import closing
import math
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .archive import file_hash, inspect, noticeably_changed


class NativeDownloadPending(ValueError):
    """Chrome has not finished recording this click in its local history."""


def history_rows(profile, chat, started):
    if not re.fullmatch(r'https://(?:www\.)?meta\.ai/(?:chat|prompt)/[\w-]+/?', chat, re.ASCII):
        raise ValueError('Ürünün sohbet adresi geçersiz.')
    if not math.isfinite(started) or started <= 0:
        raise ValueError('İndirme düğmesinin tıklama zamanı eksik.')
    epoch = 11644473600000000
    lower = round(started * 1000) + epoch
    upper = lower + 18000000
    sql = """SELECT d.id,d.start_time,d.end_time,d.state,d.danger_type,d.interrupt_reason,
           d.target_path,d.received_bytes,d.total_bytes,d.hash,d.referrer,d.tab_url,d.by_ext_id,
           u.url FROM downloads d LEFT JOIN downloads_url_chains u ON d.id=u.id
           WHERE d.tab_url=? AND d.start_time BETWEEN ? AND ?"""
    source = (Path(profile) / 'Default' / 'History').resolve(strict=True)

    def read(path):
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.15)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(sql, (chat, lower, upper))]

    try:
        return read(source)
    except sqlite3.OperationalError as exc:
        if 'locked' not in str(exc).lower():
            raise
    # Chrome can hold an exclusive SQLite lock. Read a stable copy of its WAL
    # and database, leaving the live profile and its locking files untouched.
    wal = source.with_name('History-wal')
    with tempfile.TemporaryDirectory(prefix='meta-chat-download-') as tmp:
        for _ in range(3):
            files = [source] + ([wal] if wal.exists() else [])
            before = [(p.stat().st_size,p.stat().st_mtime_ns) for p in files]
            for p in files:
                shutil.copyfile(p, Path(tmp) / p.name)
            if before == [(p.stat().st_size,p.stat().st_mtime_ns) for p in files] and wal.exists() == (wal in files):
                return read(Path(tmp) / 'History')
    raise ValueError('Chrome indirme kaydı değişti. Yeniden kontrol gerekli.')


def native_artifact(profile, chat, started, download_roots, reference, *, reference_sha=None, allow_unchanged=False):
    rows = history_rows(profile, chat, started)
    if not rows or len(rows)==1 and rows[0]['state']==0:
        raise NativeDownloadPending('Chrome bu sohbette tamamlanmış bir indirme kaydetmedi.')
    # More than one download from this exact conversation is ambiguous even
    # when the OS assigned distinct suffixes or one of the downloads failed.
    if len(rows) != 1:
        raise ValueError('Bu sohbette tıklama zamanına ait tek bir indirme doğrulanamadı.')
    row = rows[0]
    origin = 'https://' + urlsplit(chat).netloc
    blob_pattern = 'blob:' + re.escape(origin) + r'/[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}'
    if (row['state'] != 1 or row['interrupt_reason'] or row['danger_type'] or row['by_ext_id']
            or not re.fullmatch(blob_pattern, row['url'] or '') or row['referrer'] not in ('', origin+'/', chat)
            or not row['end_time'] or row['received_bytes'] <= 0
            or row['end_time'] < row['start_time'] or row['end_time'] - row['start_time'] > 120000000):
        raise ValueError('İndirme kaydı, ürün sohbetindeki tamamlanmış dosyayla eşleşmedi.')
    output = Path(row['target_path']).resolve(strict=True)
    if not any(output.is_relative_to(Path(root).resolve()) for root in download_roots):
        raise ValueError('İndirilen dosya merkezin Chrome indirme klasörü dışında.')
    stat = output.stat()
    end = (row['end_time'] - 11644473600000000) / 1000000
    if stat.st_size != row['received_bytes'] or row['total_bytes'] not in (-1,0,stat.st_size) or abs(stat.st_mtime-end)>5:
        raise ValueError('Dosya boyutu veya değişiklik zamanı Chrome kaydıyla uyuşmuyor.')
    width,height,ext = inspect(output)
    sha = file_hash(output)
    if row['hash'] and bytes(row['hash']).hex() != sha:
        raise ValueError('Chrome indirme özeti diskteki dosyadan farklı.')
    source_hash = file_hash(Path(reference))
    if reference_sha is not None and source_hash != reference_sha:
        raise ValueError('Girdi fotoğrafının dosya özeti değişti.')
    if not allow_unchanged and (sha == source_hash or not noticeably_changed(reference, output)):
        raise ValueError('Kaynak ürün fotoğrafı değişmemiş.')
    if output.stat().st_mtime_ns != stat.st_mtime_ns:
        raise ValueError('Doğrulama sırasında indirilen dosya değişti.')
    return dict(download_id=row['id'], filename=str(output), sha256=sha, bytes=stat.st_size,
                width=width,height=height,ext=ext,chat_url=chat,blob_url=row['url'])
