from __future__ import annotations

import errno
import shutil
from pathlib import Path


DEFAULT_RESERVE_BYTES = 512 * 1024 * 1024
MAX_IMAGE_BYTES = 128 * 1024 * 1024


class StorageSpaceUnavailable(OSError):
    """An operation can wait for disk space without losing its job or source file."""


def existing_directory(path):
    path = Path(path).resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    if not path.is_dir():
        raise OSError('Depolama klasörü erişilebilir değil.')
    return path


def require_space(*destinations):
    """Each destination is (path, pending bytes); sum writes to the same disk."""
    volumes = {}
    for path, pending in destinations:
        try:
            directory = existing_directory(path)
            volume = directory.stat().st_dev
            free = shutil.disk_usage(directory).free
        except OSError as exc:
            raise StorageSpaceUnavailable(f'Disk bekleniyor. {path} klasörüne erişimi kontrol edin.') from exc
        first, total, lowest = volumes.get(volume, (path, 0, free))
        volumes[volume] = (first, total + pending, min(lowest, free))
    for path, pending, free in volumes.values():
        if free < DEFAULT_RESERVE_BYTES + pending:
            required = (DEFAULT_RESERVE_BYTES + pending + 1048575) // 1048576
            raise StorageSpaceUnavailable(f'Disk bekleniyor. {path} için en az {required} MiB boş alan açın.')


def is_disk_full(error):
    return error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', -1)) or getattr(error, 'winerror', None) in (39, 112)
