"""Optional startup in the current Windows user's interactive session."""
from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
ENTRY_NAME = 'MetaAIUretimMerkezi'


def command(base):
    from .launcher import windowless_python

    # Always quote the script and executable for a logon with a different cwd.
    return f'"{windowless_python()}" "{base / "meta_ai_center" / "startup.py"}"'


def supported(base, data):
    return os.name == 'nt' and data == (base / 'meta_ai_center_data').resolve()


def enabled(base):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, ENTRY_NAME) == (command(base), winreg.REG_SZ)
    except FileNotFoundError:
        return False


def set_enabled(base, value):
    import winreg

    if value:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, access=winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, ENTRY_NAME, 0, winreg.REG_SZ, command(base))
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, access=winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, ENTRY_NAME)
        except FileNotFoundError:
            pass


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from meta_ai_center.launcher import main

    raise SystemExit(main(['--background']))
