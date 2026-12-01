"""Local checks for the startup panel. Do not expose provider configuration values."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

from .storage_space import DEFAULT_RESERVE_BYTES, existing_directory


CENTER_PROTOCOL = 1
_VERSION = re.compile(r"(?:0|[1-9]\d{0,4})(?:\.(?:0|[1-9]\d{0,4})){0,3}")
_SETTINGS = ("extension_path", "download_root", "archive_root")


def check_result(component, name, scope, detail, remedy="", *, waiting=False):
    return {"component": component, "name": name, "scope": scope,
            "status": "bekliyor" if waiting else "eksik" if remedy else "hazır",
            "detail": detail, "remedy": remedy}


def core_checks(data: Path):
    checks = []
    try:
        from PIL import Image
        sample = io.BytesIO()
        Image.new("RGB", (2, 2)).save(sample, "PNG")
        sample.seek(0)
        with Image.open(sample) as image:
            image.verify()
    except (ImportError, OSError, ValueError):
        checks.append(check_result("image_reader", "Görsel okuyucu (Pillow)", "ortak",
                     "Yerel görsel okuyucu yüklenemedi.", "Uygulamanın Python bağımlılıklarını requirements.txt ile yeniden kurun."))
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("SELECT json_extract('{\"test\":true}','$.test')").fetchone()
    except sqlite3.Error:
        checks.append(check_result("sqlite", "SQLite", "ortak", "SQLite veritabanı desteği kullanılamıyor.",
                     "SQLite desteği olan uygulama Python kurulumunu yeniden kurun."))
    result = folder_check("data_folder", "Kalıcı veri klasörü", "ortak", data)
    if result["status"] == "eksik":
        checks.append(result)
    return checks


def read_settings(data: Path):
    database = data / "center.sqlite3"
    if not database.is_file():
        return {}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='settings' AND type='table'").fetchone():
            return {}
        rows = db.execute("SELECT key,value FROM settings WHERE key IN (?,?,?)", _SETTINGS)
        return {key: json.loads(value) for key, value in rows}


def folder_check(component, name, scope, path: Path):
    try:
        root = existing_directory(path)
        with tempfile.TemporaryFile(dir=root) as probe:
            probe.write(b"meta-ai")
            probe.flush()
    except OSError:
        return check_result(component, name, scope, f"Klasöre yazılamıyor ({path}).",
                            "Klasörü yeniden erişilebilir yapın veya yazma izni olan bir klasör seçin.")
    detail = f"Yazma izni var ({path})."
    if root != path.resolve():
        detail = f"Klasör yazılabilir konumda ve ilk kullanımda oluşturulabilir ({path})."
    return check_result(component, name, scope, detail)


def disk_check(folders):
    low = []
    unavailable = []
    available = []
    for _, name, _, path in folders:
        try:
            free = shutil.disk_usage(existing_directory(path)).free
        except OSError:
            unavailable.append(name)
            continue
        available.append(free)
        if free < DEFAULT_RESERVE_BYTES:
            low.append(name)
    if low or unavailable:
        detail = []
        if low:
            limit = DEFAULT_RESERVE_BYTES // (1024 ** 2)
            detail.append(f"{', '.join(low)} için boş alan {limit} MiB sınırının altında.")
        if unavailable:
            detail.append(f"{', '.join(unavailable)} için boş alan ölçülemedi.")
        return check_result("disk_space", "Boş disk alanı", "ortak", " ".join(detail),
                            "Diskte yer açın veya ilgili klasörü boş alanı olan diske alın.")
    gibibytes = min(available) / 1024 ** 3
    return check_result("disk_space", "Boş disk alanı", "ortak", f"Kontrol edilen disklerde en az {gibibytes:.1f} GB boş alan var.")


def extension_package(path: Path):
    remedy = "Merkezle birlikte gelen Meta AI Toplu İndirici paketini geri yükleyin, ardından ilgili profili yeniden açın."
    try:
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8-sig"))
        worker = (path / "bridge.js").read_text(encoding="utf-8")
        version = manifest["version"]
        worker_version = re.search(r"\bconst centerWorkerVersion\s*=\s*['\"]([^'\"]+)['\"]", worker)
        protocol = re.search(r"\bconst centerProtocolVersion\s*=\s*(\d+)\b", worker)
        script_files = (script for item in manifest["content_scripts"] for script in item["js"])
        if (manifest["manifest_version"] != 3 or not valid_version(version)
                or manifest["background"]["service_worker"] != "background.js"
                or not (path / "background.js").is_file()
                or not {"production.js", "connect.js"}.issubset(script_files)
                or not all((path / name).is_file() for name in ("production.js", "connect.js"))
                or not worker_version or worker_version[1] != version
                or not protocol or int(protocol[1]) != CENTER_PROTOCOL):
            raise ValueError("Sürüm uyuşmuyor.")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return check_result("extension_package", "Merkez ve eklenti paketi", "ortak",
                            "Eklenti paketi bulunamadı, eksik veya merkezle uyumsuz.", remedy), ""
    return check_result("extension_package", "Merkez ve eklenti paketi", "ortak", f"Eklenti {version}, bağlantı protokolü {CENTER_PROTOCOL}."), version


def valid_version(value):
    return isinstance(value, str) and len(value) <= 23 and _VERSION.fullmatch(value) is not None


def excel_reader():
    try:
        from openpyxl import Workbook, load_workbook
        from . import product_workbook
        from .product_sources import catalog_module

        catalog_reader = catalog_module("katalog_excel")
        if not callable(catalog_reader.load_workbook):
            raise ValueError("Katalog Excel okuyucusu doğrulanamadı.")

        with io.BytesIO() as sample:
            workbook = Workbook()
            workbook.active["A1"] = "Meta AI"
            workbook.save(sample)
            sample.seek(0)
            with closing(load_workbook(sample, read_only=True)) as loaded:
                if loaded.active["A1"].value != "Meta AI" or not callable(product_workbook.write_linked_workbook):
                    raise ValueError("Excel okuyucu doğrulanamadı.")
    except Exception:
        return check_result("excel_reader", "Excel okuyucu (openpyxl)", "mod2",
                            "Excel okuma ve çıktı bileşeni kullanılamıyor.",
                            "Python bağımlılıklarını ve Görsel Orjinleştirme Excel bileşenini kontrol edin.")
    return check_result("excel_reader", "Excel okuyucu (openpyxl)", "mod2", "Excel okuma ve çıktı bileşeni hazır.")


def quality_model():
    try:
        from . import product_quality

        product_quality.cv2.SIFT_create()
        model = product_quality.catalog_module("sahne_maske_modeli")
        installed = model._installed()
        if not installed or model._network(installed) is None:
            raise ValueError("Maske modeli yüklenemedi.")
    except Exception:
        return check_result("quality_model", "Kalite modeli (U²-NetP)", "mod2",
                            "OpenCV veya yerel u2netp.onnx modeli yüklenemedi.",
                            "Python bağımlılıklarını kurun ve u2netp.onnx dosyasını Görsel Orjinleştirme modeller klasörüne geri koyun.")
    return check_result("quality_model", "Kalite modeli (U²-NetP)", "mod2", "Ürün koruma kontrolü ve yerel maske modeli hazır.")


def link_config():
    try:
        from .product_sources import catalog_module, link_settings_root

        providers = catalog_module("link_merkezi.providers")
        catalog_module("link_merkezi.image_binding_v1")
        pool = catalog_module("link_merkezi.upload_pool_v1")
        routes = providers._provider_routes(link_settings_root())
        configured = []
        for route in routes:
            keys = []
            for secret in route["keys"]:
                if route["provider"] == "cloudinary":
                    try:
                        providers._parse_cloudinary_url(secret)
                    except ValueError:
                        continue
                keys.append(secret)
            if keys:
                configured.append({"provider": route["provider"], "keys": keys})
        if not configured:
            raise ValueError("Yükleme sağlayıcısı tanımlı değil.")
        pool.ProviderPool(configured)
    except Exception:
        return check_result("link_center", "Link Merkezi ayarı", "mod2",
                            "Link Merkezi bileşeni veya kullanılabilir sağlayıcı ayarı bulunamadı.",
                            "Görsel Orjinleştirme projesini ve Link Merkezi’nin yerel sağlayıcı ayarını kontrol edin.")
    return check_result("link_center", "Link Merkezi ayarı", "mod2", "Yerel sağlayıcı ayarı okunabildi. Bulut bağlantısı yükleme sırasında doğrulanır.")


class Preflight:
    def __init__(self, base, data, setting, *, outputs, temporary, default_download=None, default_archive=None):
        self.base, self.data, self.setting = base, data, setting
        self.outputs, self.temporary = outputs, temporary
        self.default_download, self.default_archive = default_download, default_archive
        self.lock = threading.RLock()
        self.checks = []
        self.package = ""
        self.peers = {}

    def check(self):
        with self.lock:
            default_download = str(self.default_download or Path.home() / "Downloads")
            download = Path(self.setting("download_root", default_download)).expanduser().resolve()
            archive = Path(self.setting("archive_root", str(self.default_archive or download / "MetaAI_Arsiv"))).expanduser().resolve()
            extension = Path(self.setting("extension_path", str(self.base / "MetaAI_Toplu_Indirici_v2_1"))).expanduser().resolve()
            folders = (
                ("data_folder", "Kalıcı veri klasörü", "ortak", self.data),
                ("profiles_folder", "Tarayıcı profil klasörü", "ortak", self.data / "profiles"),
                ("references_folder", "Referans klasörü", "ortak", self.data / "references"),
                ("download_folder", "Chrome indirme klasörü", "ortak", download),
                ("archive_folder", "Yerel arşiv klasörü", "ortak", archive),
                ("workbooks_folder", "Kaynak Excel klasörü", "mod2", self.data / "product_pilot"),
                ("outputs_folder", "Çıktı klasörü", "mod2", self.outputs),
                ("temporary_folder", "Geçici dosya klasörü", "ortak", self.temporary),
            )
            package, self.package = extension_package(extension)
            self.checks = [package, excel_reader(), quality_model(), link_config()]
            self.checks.extend(folder_check(*folder) for folder in folders)
            self.checks.append(disk_check(folders))
            return self.report()

    def observe_extension(self, account, data):
        manifest = data.get("manifest_version")
        worker = data.get("worker_version")
        protocol = data.get("bridge_protocol")
        compatible = (type(protocol) is int and protocol == CENTER_PROTOCOL
                      and valid_version(manifest) and valid_version(worker))
        with self.lock:
            self.peers[account] = (time.monotonic(), compatible, manifest if compatible else "", worker if compatible else "")

    def active_extensions(self):
        cutoff = time.monotonic() - 45
        self.peers = {account: peer for account, peer in self.peers.items() if peer[0] >= cutoff}
        name = "Bağlı tarayıcı eklentileri"
        if not self.peers:
            return check_result("extension_runtime", name, "ortak", "Bağlı profilden sürüm bildirimi bekleniyor.", waiting=True)
        mismatches = sum(not compatible or worker != manifest or (bool(self.package) and worker != self.package)
                         for _, compatible, manifest, worker in self.peers.values())
        if mismatches:
            return check_result("extension_runtime", name, "ortak", f"{mismatches} bağlı profil sürüm bildirmedi veya güncel paketle eşleşmedi.",
                                "Açık işleri tamamlayıp veya duraklatıp ilgili profili merkezden yeniden açın.")
        return check_result("extension_runtime", name, "ortak", f"{len(self.peers)} bağlı profilin sürümü doğrulandı.")

    def report(self):
        with self.lock:
            return [*self.checks, self.active_extensions()] if self.checks else []

    def require(self, component):
        with self.lock:
            for result in self.checks:
                if result["component"] == component and result["status"] == "eksik":
                    raise ValueError(f"{result['name']}. {result['detail']} {result['remedy']}")
