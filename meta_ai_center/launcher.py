"""Open the panel without leaving a separate terminal window to close."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from .preflight import Preflight, core_checks, read_settings


def windowless_python():
    interpreter = Path(sys.executable)
    windowless = interpreter.with_name('pythonw.exe')
    return windowless if os.name == 'nt' and windowless.is_file() else interpreter


def main(argv=None):
    root = Path(__file__).resolve().parents[1]
    installation_data = (root / 'meta_ai_center_data').resolve()
    parser = argparse.ArgumentParser(description='Meta AI Merkezi')
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument('--check', action='store_true', help='Merkezi açmadan başlangıç kontrollerini göster.')
    commands.add_argument('--backup', action='store_true', help='Canlı iş kayıtlarının yedeğini al.')
    commands.add_argument('--restore-check', nargs=2, metavar=('YEDEK', 'TEST_KLASÖRÜ'), help='Yedeği ayrı bir klasörde sına.')
    commands.add_argument('--update-source', type=Path, help='Yedek alıp hazırlanan kod güncellemesini uygula.')
    commands.add_argument('--background', action='store_true', help='Panel açmadan üretim işçisini başlat.')
    parser.add_argument('--destination', type=Path, help='Yedek hedef klasörü.')
    parser.add_argument('--batch', help='Geri yükleme testinde kullanılacak Excel iş kaydı.')
    parser.add_argument('--data-dir', type=Path, default=installation_data)
    parser.add_argument('--port', type=int, default=8766)
    args = parser.parse_args(argv)
    data = args.data_dir.resolve()
    if args.destination and not args.backup:
        parser.error('--destination yalnızca --backup ile kullanılabilir.')
    if args.batch and not args.restore_check:
        parser.error('--batch yalnızca --restore-check ile kullanılabilir.')
    if args.backup or args.restore_check:
        maintenance = [sys.executable, '-m', 'meta_ai_center.maintenance_backup', '--data', str(data)]
        if args.backup:
            maintenance += ['backup']
            if args.destination:
                maintenance += ['--destination', str(args.destination)]
        else:
            maintenance += ['restore-check', *args.restore_check]
            if args.batch:
                maintenance += ['--batch', args.batch]
        return subprocess.call(maintenance, cwd=root)
    if args.update_source:
        from .maintenance_update import apply_update

        if data != installation_data:
            parser.error('Kod güncellemesi için kurulumun kalıcı veri klasörü kullanılmalı.')
        try:
            backup = apply_update(root, installation_data, args.update_source)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f'Güncelleme durdu. {exc}', file=sys.stderr)
            return 1
        print(f'Güncelleme uygulandı. Yedek klasörü {backup}')
        return 0

    errors = core_checks(data)
    for result in errors:
        print_result(result, stream=sys.stderr)
    if args.check:
        from .storage_layout import StorageLayout

        try:
            settings = read_settings(data)
        except (OSError, sqlite3.Error, json.JSONDecodeError):
            print('Veritabanı ayarları okunamadı. Veri klasörünü ve veritabanı erişimini kontrol edin.', file=sys.stderr)
            return 1
        layout = StorageLayout(root, data)
        checks = Preflight(root, data, settings.get, outputs=layout.outputs, temporary=layout.temporary,
                           default_download=layout.default_download, default_archive=layout.default_archive).check()
        for result in checks:
            print_result(result)
        return int(bool(errors or any(result['status'] == 'eksik' for result in checks)))
    if errors:
        return 1

    from .maintenance_update import recover_pending_update
    from .storage_layout import StorageLayout

    try:
        recover_pending_update(StorageLayout(root, installation_data))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'Yarım kalan güncelleme geri alınamadı ({type(exc).__name__}). '
              'Merkezi güvenle kapatıp tekrar açın ve geçici dosya klasörünün yazma iznini kontrol edin.',
              file=sys.stderr)
        return 1

    command = [str(windowless_python()), '-m', 'meta_ai_center.server', '--port', str(args.port),
               '--data-dir', str(data)]
    if args.background:
        command.append('--no-open')
    try:
        data.mkdir(parents=True, exist_ok=True)
        with (data / 'server.log').open('a', encoding='utf-8') as output:
            child = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL,
                                     stdout=output, stderr=subprocess.STDOUT,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        print('Merkez başlatılamadı. Python kurulumunu ve kalıcı veri klasörü yazma iznini kontrol edin.', file=sys.stderr)
        return 1
    try:
        status = child.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return 0
    if status:
        print(f'Merkez başlatılamadı. Hata günlüğü {data / "server.log"}', file=sys.stderr)
    return status


def print_result(result, *, stream=None):
    print(f"{result['name']} — {result['status']}\n{result['detail']}", file=stream)
    if result['remedy']:
        print(result['remedy'], file=stream)


if __name__ == '__main__':
    raise SystemExit(main())
