from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import threading
import time
import uuid
from pathlib import Path


_locks_guard = threading.Lock()
_profile_locks: dict[str, threading.Lock] = {}
PREPARATION_VERSION = 1


def _profile_lock(profile: Path):
    with _locks_guard:
        return _profile_locks.setdefault(str(profile), threading.Lock())


def _reject_link(path: Path):
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
            raise ValueError('Uygulama profili bağlantı veya junction olamaz: ' + str(path))


def owned_profile(data_dir: Path, account_id: str) -> Path:
    if not re.fullmatch(r'[a-f0-9]{32}', account_id):
        raise ValueError('Uygulama profil kimliği geçersiz.')
    root = data_dir.resolve() / 'profiles'
    _reject_link(root)
    root.mkdir(parents=True, exist_ok=True)
    profile = root / account_id
    _reject_link(profile)
    if profile.resolve().parent != root.resolve():
        raise ValueError('Profil uygulama klasörünün dışında.')
    profile.mkdir(exist_ok=True)
    _reject_link(profile / 'Default')
    for path in (profile / 'Local State', profile / 'Default/Preferences', profile / 'Default/Secure Preferences'):
        _reject_link(path)
    return profile.resolve()


def _developer_mode(profile: Path) -> bool:
    path = profile / 'Default' / 'Secure Preferences'
    _reject_link(path)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return False
    except (ValueError, OSError) as exc:
        raise ValueError('Profil ayarları okunamadı; mevcut dosya korunuyor.') from exc
    return data.get('extensions', {}).get('ui', {}).get('developer_mode') is True


def _write_metadata(path: Path, data: dict):
    _reject_link(path)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _configure_developer_mode(profile: Path, executable: Path):
    """Let Chrome persist its protected preference; no copied hashes or GUI clicks."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ValueError('Otomatik profil hazırlığı için Python Playwright paketi gerekli.') from exc
    with sync_playwright() as playwright:
        # Preparation is offline and extensions are disabled. Existing account
        # commands and session pages cannot run during this configuration phase.
        context = playwright.chromium.launch_persistent_context(
            str(profile), executable_path=str(executable), headless=True,
            args=['--disable-extensions'], timeout=30000)
        try:
            context.set_offline(True)
            context.route('**/*', lambda route: route.abort())
            page = context.new_page()
            page.goto('chrome://extensions/', timeout=15000)
            page.wait_for_function('Boolean(chrome.developerPrivate?.getProfileConfiguration)', timeout=15000)
            result = page.evaluate('''async () => {
                await chrome.developerPrivate.updateProfileConfiguration({inDeveloperMode:true});
                return (await chrome.developerPrivate.getProfileConfiguration()).inDeveloperMode;
            }''')
            if result is not True:
                raise ValueError('Chrome geliştirici modu doğrulanamadı.')
        finally:
            context.close()


def _prepare_profile(profile: Path, account_id: str, extension: Path, executable: Path) -> dict:
    metadata_path = profile / 'meta-ai-profile.json'
    _reject_link(metadata_path)
    try:
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        metadata = {'account_id': account_id, 'created': time.time()}
    if not isinstance(metadata, dict) or metadata.get('account_id') != account_id:
        raise ValueError('Profil sahiplik bilgisi eşleşmiyor; profil değiştirilmedi.')
    started = time.monotonic()
    method = 'existing_configuration'
    if not _developer_mode(profile):
        _configure_developer_mode(profile, executable)
        method = 'chrome_profile_configuration_api'
    if not _developer_mode(profile):
        raise ValueError('Chrome profil iznini diske kaydetmedi; kayıt başlatılmadı.')
    if metadata.get('preparation_version') != PREPARATION_VERSION or method != 'existing_configuration':
        metadata.update(preparation_version=PREPARATION_VERSION, prepared=time.time(),
                        method=method, developer_mode=True, extension=str(extension),
                        preparation_ms=round((time.monotonic() - started) * 1000))
        _write_metadata(metadata_path, metadata)
    return metadata

def chromium_executable() -> Path:
    """Yalnız uygulamaya özel profil açar; kullanıcının açık Chrome'una bağlanmaz."""
    root = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'ms-playwright'
    candidates = sorted(root.glob('chromium-*/chrome-win*/chrome.exe'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise ValueError('Eklenti destekli uygulama Chromium’u bulunamadı. Mevcut Chrome profilinde eklentiyi elle eşleştirebilirsiniz.')
    return candidates[0]


def configure_download_directory(profile: Path, download_root: Path):
    """Configure only the app-owned profile's normal download preferences."""
    download_root = Path(download_root).resolve()
    download_root.mkdir(parents=True, exist_ok=True)
    path = profile / 'Default' / 'Preferences'
    _reject_link(path)
    try:
        prefs = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except (OSError, ValueError) as exc:
        raise ValueError('Profil indirme ayarları okunamadı; mevcut dosya korunuyor.') from exc
    desired = {**prefs.get('download', {}), 'default_directory': str(download_root), 'prompt_for_download': False}
    if prefs.get('download') != desired:
        path.parent.mkdir(parents=True, exist_ok=True)
        prefs['download'] = desired
        _write_metadata(path, prefs)


def launch_profile(data_dir: Path, extension: Path, account_id: str, connect_url: str, *, browser_args=(), download_root=None):
    profile = owned_profile(data_dir, account_id)
    # Preserve the registered unpacked-extension path through a relocation
    # junction; changing that path can select a different extension identity.
    extension = extension.absolute()
    if not (extension / 'manifest.json').is_file():
        raise ValueError('Uygulama eklentisi bulunamadı.')
    executable = chromium_executable()
    with _profile_lock(profile):
        metadata = _prepare_profile(profile, account_id, extension, executable)
        if download_root is not None:
            configure_download_directory(profile, download_root)
        process = subprocess.Popen([str(executable), '--user-data-dir=' + str(profile),
                          '--disable-extensions-except=' + str(extension), '--load-extension=' + str(extension),
                          '--no-first-run', '--no-default-browser-check', *browser_args, connect_url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        metadata.update(last_launch=time.time(), last_pid=process.pid)
        _write_metadata(profile / 'meta-ai-profile.json', metadata)
    return str(profile)


def _owned_profile_pids(rows, data_dir, executable):
    """Select only primary Chrome processes with an exact app-owned profile."""
    root = data_dir.resolve() / 'profiles'
    result = []
    for row in rows:
        command = row.get('CommandLine') or ''
        if '--type=' in command or not row.get('ExecutablePath'):
            continue
        if Path(row['ExecutablePath']).resolve() != executable.resolve():
            continue
        match = re.search(r'"--user-data-dir=([^"]+)"|--user-data-dir="([^"]+)"|--user-data-dir=([^\s"]+)', command)
        if not match:
            continue
        profile = Path(next(value for value in match.groups() if value)).resolve()
        if profile.parent == root and re.fullmatch(r'[a-f0-9]{32}', profile.name):
            result.append(int(row['ProcessId']))
    return result


def close_owned_profiles(data_dir: Path):
    """Close only this app's Chromium windows, including unpaired profiles."""
    if os.name != 'nt':
        return []
    import ctypes
    from ctypes import wintypes

    executable = chromium_executable()
    def snapshot():
        script = "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); @(Get-CimInstance Win32_Process -Filter \"name='chrome.exe'\" | Select-Object ProcessId,ExecutablePath,CommandLine) | ConvertTo-Json -Compress"
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                                capture_output=True, text=True, encoding='utf-8-sig', errors='replace',
                                timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise ValueError('Uygulamaya ait tarayıcı işlemleri doğrulanamadı.')
        rows = json.loads(result.stdout or '[]') or []
        return _owned_profile_pids(rows if isinstance(rows, list) else [rows], data_dir, executable)

    pids = snapshot()
    if not pids:
        return []
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    handles = {pid: kernel32.OpenProcess(0x100000 | 0x1000, False, pid) for pid in pids}
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    @callback_type
    def close_window(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in handles:
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE lets Chrome flush its profile.
        return True
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows(close_window, 0)
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and any(handle and kernel32.WaitForSingleObject(handle, 0) == 258 for handle in handles.values()):
            time.sleep(0.1)
        still_owned = set(snapshot())
        blocked = [pid for pid, handle in handles.items() if handle and kernel32.WaitForSingleObject(handle, 0) == 258 and pid in still_owned]
        if blocked:
            # Bound the close of all owned profiles together, even for a large pool.
            command = ['taskkill.exe', '/T', '/F']
            for pid in blocked:
                command.extend(['/PID', str(pid)])
            subprocess.run(command, capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    finally:
        for handle in handles.values():
            if handle:
                kernel32.CloseHandle(handle)
    if snapshot():
        raise ValueError('Uygulamaya ait bir tarayıcı işlemi kapanmadı.')
    return pids
