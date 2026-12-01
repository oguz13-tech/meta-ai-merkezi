"""Read product positions and delegate verified uploads to the installed catalog project."""
from __future__ import annotations

import hashlib
import http.client
import importlib
import io
import ipaddress
import os
import posixpath
import re
import socket
import ssl
import sys
import threading
import time
import types
from collections import defaultdict
from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .archive import file_hash
from .store import encode

MAX_FILE = 16 * 1024 * 1024
PROJECT = Path(os.environ.get("GORSEL_ORJINLESTIRME_ROOT", "D:/Gorsel_Orjinlestirme"))
PACKAGE = __package__ + "._gorsel_orjinlestirme"
OFFICE_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
IMAGE_FORMULA = re.compile(r'^\s*(?:(?:_xlfn\.|_xlws\.)*)(?:HYPERLINK|IMAGE)\s*\(\s*"((?:[^"]|"")*)"', re.I)


def catalog_module(name):
    if not (PROJECT / "katalog_excel.py").is_file():
        raise ValueError("Görsel Orjinleştirme projesi bulunamadı: " + str(PROJECT))
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(PROJECT)]
    sys.modules.setdefault(PACKAGE, package)
    try:
        return importlib.import_module(PACKAGE + "." + name)
    except ImportError as exc:
        raise ValueError("Katalog bileşeni yüklenemedi: " + str(exc)) from exc


def relations(archive, part):
    folder, filename = posixpath.split(part)
    rel = posixpath.join(folder, "_rels", filename + ".rels")
    if rel not in archive.NameToInfo:
        return {}
    with archive.open(rel) as stream:
        return {
            node.get("Id"): posixpath.normpath(posixpath.join(folder, node.get("Target", ""))).lstrip("/")
            for node in ET.parse(stream).getroot() if node.get("TargetMode") != "External"
        }


def worksheet_parts(archive):
    parts = relations(archive, "xl/workbook.xml")
    with archive.open("xl/workbook.xml") as stream:
        return {sheet.get("name"): parts[sheet.get(OFFICE_REL + "id")]
                for sheet in ET.parse(stream).findall(".//{*}sheet")}


def drawing_parts(archive, page):
    return (part for part in relations(archive, page).values()
            if part.startswith("xl/drawings/") and part.endswith(".xml"))


def embedded_pictures(archive):
    """Only a picture anchored in the exact catalog image cell belongs to that slot."""
    if not any(name.startswith("xl/drawings/") for name in archive.namelist()):
        return {}
    images = {}
    for sheet, page in worksheet_parts(archive).items():
        for drawing in drawing_parts(archive, page):
            links = relations(archive, drawing)
            with archive.open(drawing) as stream:
                for _, anchor in ET.iterparse(stream, events=("end",)):
                    if anchor.tag.split("}")[-1] not in ("oneCellAnchor", "twoCellAnchor"):
                        continue
                    start = anchor.find("{*}from")
                    blip = anchor.find("./{*}pic/{*}blipFill/{*}blip")
                    if start is not None and blip is not None:
                        member = links.get(blip.get(OFFICE_REL + "embed"))
                        if member and member.startswith("xl/media/") and member in archive.NameToInfo:
                            pos = (sheet, int(start.findtext("{*}row")) + 1, int(start.findtext("{*}col")))
                            # Two overlapping pictures cannot be assigned automatically.
                            images[pos] = member if pos not in images else None
                    anchor.clear()
    return images


def validate_excel_archive(archive):
    # Supplier workbooks can contain thousands of photos. Only XML is expanded
    # during import, and the media is read individually when each item starts.
    metadata = [i for i in archive.filelist if not i.filename.startswith("xl/media/") or
                i.filename.lower().endswith((".xml", ".rels"))]
    expanded = sum(i.file_size for i in metadata)
    compressed = sum(i.compress_size for i in metadata)
    mib = 1024 * 1024
    if (expanded > min(1024 * mib, max(128 * mib, 200 * compressed))
            or any(i.file_size > min(512 * mib, max(64 * mib, 200 * i.compress_size)) for i in metadata)):
        raise ValueError("Excel içindeki sıkıştırılmış belge verisi güvenli açma sınırını aşıyor.")


def workbook_source(source):
    return io.BytesIO(source) if isinstance(source, bytes) else Path(source).open("rb")


def select_products(source, limit=20):
    """Use the catalog reader's physical slot mapping, SKU aliases and formatted barcodes."""
    if limit not in (20, 15000):
        raise ValueError("Liste sınırı 20 veya 15.000 olmalı.")
    reader = catalog_module("katalog_excel")
    from openpyxl.utils import get_column_letter
    try:
        with workbook_source(source) as stream, ZipFile(stream) as archive:
            validate_excel_archive(archive)
            pictures = embedded_pictures(archive)
        fields = {}
        def product(sheet, row, sku, details, slots):
            fields.update(barcode=details["barcode"], slots=slots)
        selected, seen = [], set()
        with workbook_source(source) as stream, closing(reader.records(stream, on_product=product)) as records:
            for sheet, row, sku, slot, value, status in records:
                if not sku or sku in seen or slot == 8:
                    continue
                col = fields["slots"][slot]
                member = pictures.get((sheet, row, col))
                if status == "pending":
                    member = ""
                elif not member:
                    continue
                selected.append(dict(sku=sku, sheet=sheet, excel_row=row, slot=slot,
                                     barcode=fields["barcode"], cell=get_column_letter(col+1) + str(row),
                                     url=value if not member else "", member=member))
                seen.add(sku)
                if len(selected) == limit:
                    break
        if not selected:
            raise ValueError("Ürün koduyla eşleşen görsel bulunamadı. Görsel 1–7 hücresinde HTTP(S) bağlantısı veya hücreye sabitlenmiş fotoğraf gerekir.")
        return selected
    except (BadZipFile, ET.ParseError, KeyError, OSError) as exc:
        raise ValueError("Dosya geçerli bir .xlsx çalışma kitabı olarak okunamadı.") from exc


def display_identifier(row, col):
    if col is None or col >= len(row) or row[col].value is None:
        return ""
    cell = row[col]
    if isinstance(cell.value, int) and re.fullmatch("0+", cell.number_format or ""):
        return str(cell.value).zfill(len(cell.number_format))
    return str(cell.value).strip()


def data_rows(rows, header, additional):
    number = header
    for number, row in rows:
        yield number, row
    # Floating pictures can be anchored below the worksheet's last stored row.
    for pending in sorted(additional):
        if pending > number:
            yield pending, ()


def literal_formula_sources(archive, part):
    """Read URL literals without evaluating any workbook formula."""
    values = {}
    with archive.open(part.lstrip("/")) as stream:
        parents = []
        for event, node in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                parents.append(node)
                continue
            parents.pop()
            if node.tag.endswith("}c"):
                formula = node.findtext("{*}f")
                if formula and node.get("r"):
                    match = IMAGE_FORMULA.match(formula)
                    values[node.get("r")] = match[1].replace('""', '"') if match else "=" + formula
            elif node.tag.endswith("}row"):
                parents[-1].remove(node)
    return values


def iter_image_cells(source):
    """Yield each populated physical cell in workbook order."""
    from openpyxl import load_workbook
    from openpyxl.utils import coordinate_to_tuple, get_column_letter

    reader = catalog_module("katalog_excel")
    found = False
    try:
        with workbook_source(source) as stream, ZipFile(stream) as archive:
            validate_excel_archive(archive)
            pictures = embedded_pictures(archive)
            picture_rows = defaultdict(set)
            for sheet, row, _ in pictures:
                picture_rows[sheet].add(row)
            with closing(load_workbook(stream, read_only=True, data_only=True, keep_links=False)) as book:
                for sheet in book.worksheets:
                    rows = enumerate(sheet.rows, 1)
                    for number, row in rows:
                        if number > 32:
                            break
                        names = [reader.key(cell.value) for cell in row]
                        columns = [(slot, col) for col, name in enumerate(names)
                                   if (slot := reader.slot_number(name))]
                        if columns:
                            if len(dict(columns)) != len(columns):
                                raise ValueError(f"{sheet.title}: Aynı Görsel numarası için iki sütun var.")
                            break
                    else:
                        continue
                    if number > 32:
                        continue
                    sku_col = next((names.index(k) for k in ("stokkodu", "saticistokkodu", "sku", "barkod", "barcode") if k in names), None)
                    barcode_col = next((names.index(k) for k in ("barkod", "barcode") if k in names), None)
                    links = reader.hyperlinks(archive, sheet._worksheet_path)
                    formulas = literal_formula_sources(archive, sheet._worksheet_path)
                    linked_rows = {coordinate_to_tuple(cell)[0] for cell in links if re.fullmatch(r"[A-Z]+[1-9][0-9]*", cell or "")}
                    slots = [(slot, col, get_column_letter(col + 1)) for slot, col in sorted(columns)]
                    for number, row in data_rows(rows, number, picture_rows[sheet.title] | linked_rows):
                        sku = display_identifier(row, sku_col)
                        barcode = display_identifier(row, barcode_col)
                        for slot, col, letter in slots:
                            cell = letter + str(number)
                            value = row[col].value if col < len(row) else None
                            raw = str(value).strip() if value is not None else ""
                            if cell in formulas and not reader.valid_url(raw):
                                raw = formulas[cell]
                            raw = links.get(cell, raw)
                            position = (sheet.title, number, col)
                            member = pictures.get(position) or ""
                            if raw or position in pictures:
                                found = True
                                yield dict(sku=sku, barcode=barcode, sheet=sheet.title, excel_row=number,
                                           slot=slot, cell=cell, url="" if member else raw, member=member)
    except (BadZipFile, ET.ParseError, KeyError, OSError) as exc:
        raise ValueError("Dosya geçerli bir .xlsx çalışma kitabı olarak okunamadı.") from exc
    if not found:
        raise ValueError("Görsel 1–8 sütunlarında dolu hücre bulunamadı.")


def select_image_cells(source):
    return list(iter_image_cells(source))


class SourceDeferred(ValueError):
    def __init__(self,host,until, *, shared=True):
        self.host,self.until = host,until
        self.shared = shared
        try:
            when = time.strftime("%d.%m.%Y %H:%M:%S",time.localtime(until)) + " itibarıyla"
        except (ValueError,OverflowError,OSError):
            when = "Sunucunun belirttiği tarihten sonra"
        super().__init__(f"{host} bekleme istedi. {when} bekleyen ürünlerle devam edebilirsiniz.")


def retry_after_until(value,now):
    value = (value or "").strip()
    if value.isascii() and value.isdecimal():
        digits = value.lstrip("0") or "0"
        seconds = int(digits) if len(digits)<=10 else 10**10
        return now + max(1,seconds)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(now+1,date.timestamp())
    except (ValueError,TypeError,OverflowError,OSError):
        return now+60


class SourceWaits:
    """Shared by source workers and previews, including after a redirect."""
    def __init__(self,limit=512):
        self.limit = limit
        self.lock = threading.Lock()
        self.hosts = {}
        self.overflow_until = 0

    def record(self,host,until):
        host = host.rstrip(".").lower()
        with self.lock:
            now = time.time()
            if until<=now:
                return until
            if host not in self.hosts and len(self.hosts)>=self.limit:
                self.hosts = {h:end for h,end in self.hosts.items() if end>now}
                if len(self.hosts)>=self.limit:
                    # An evicted cooldown must not permit an early retry to that host.
                    earliest = min(self.hosts,key=self.hosts.get)
                    self.overflow_until = max(self.overflow_until,self.hosts.pop(earliest))
            self.hosts[host] = max(until,self.hosts.get(host,self.overflow_until))
            return self.hosts[host]

    def check(self,host):
        host = host.rstrip(".").lower()
        with self.lock:
            until = self.hosts.get(host,self.overflow_until)
            if until<=time.time():
                self.hosts.pop(host,None)
                return
        raise SourceDeferred(host,until)


source_waits = SourceWaits()


def fetch_public_image(url):
    """Connect to the exact verified public IP, preserving the host for HTTPS and redirects."""
    deadline = time.monotonic() + 45
    for _ in range(6):
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host or parts.username is not None or parts.password is not None:
            raise ValueError("Kaynak görsel için geçerli bir HTTP(S) adresi gerekli.")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if port not in (80, 443):
            raise ValueError("Kaynak görsel için standart web bağlantı noktası gerekli.")
        host = host.encode("idna").decode()
        source_waits.check(host)
        try:
            addresses = list(dict.fromkeys(r[4][0] for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
        except OSError:
            raise SourceDeferred(host, source_waits.record(host, time.time()+60)) from None
        if not addresses:
            raise SourceDeferred(host, source_waits.record(host, time.time()+60))
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, "ipv4_mapped", None):
                raise ValueError("Yerel veya ayrılmış ağdaki kaynak görseller indirilemez.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SourceDeferred(host, source_waits.record(host, time.time()+60))
        # Prefer IPv4 for workstations without routed IPv6; try the other verified addresses on failure.
        sock = None
        for address in sorted(addresses, key=lambda a: ":" in a):
            try:
                sock = socket.create_connection((address, port), timeout=min(8, remaining))
                break
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
        if sock is None:
            raise SourceDeferred(host, source_waits.record(host, time.time()+60))
        conn = http.client.HTTPConnection(host, port, timeout=min(12, remaining))
        try:
            conn.sock = sock
            if parts.scheme == "https":
                conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            target = urlunsplit(("", "", parts.path or "/", parts.query, ""))
            conn.request("GET", target, headers={"Host": parts.netloc, "Accept": "image/*", "User-Agent": "MetaAI-Merkezi/1.0"})
            response = conn.getresponse()
            if response.status in (408,425,429) or 500 <= response.status <= 599:
                until = retry_after_until(response.getheader("Retry-After"),time.time())
                if response.status in (429,503):
                    raise SourceDeferred(host,source_waits.record(host,until))
                raise SourceDeferred(host,until,shared=False)
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise ValueError("Görsel yönlendirmesinde adres bulunamadı.")
                url = urljoin(url, location)
                continue
            if response.status != 200:
                raise ValueError(f"Kaynak görsel sunucusu HTTP {response.status} döndürdü.")
            if int(response.getheader("Content-Length") or 0) > MAX_FILE:
                raise ValueError("Kaynak görsel 16 MB sınırını aşıyor.")
            data = bytearray()
            while len(data) <= MAX_FILE and time.monotonic() < deadline:
                block = response.read1(min(65536, MAX_FILE + 1 - len(data)))
                if not block:
                    return bytes(data)
                data.extend(block)
            if len(data) > MAX_FILE:
                raise ValueError("Kaynak görsel 16 MB sınırını aşıyor.")
            raise SourceDeferred(host, source_waits.record(host, time.time()+60))
        except ssl.SSLCertVerificationError:
            raise ValueError("Kaynak görsel sunucusunun sertifikası doğrulanamadı.") from None
        except (OSError, http.client.HTTPException):
            raise SourceDeferred(host, source_waits.record(host, time.time()+60)) from None
        finally:
            conn.close()
    raise ValueError("Kaynak görsel çok fazla yönlendirme yaptı.")


@lru_cache(maxsize=1)
def provider_pool(route_keys):
    pool_module = catalog_module("link_merkezi.upload_pool_v1")
    return pool_module.ProviderPool([{"provider": p, "keys": list(k)} for p, k in route_keys])


def link_settings_root():
    return Path(os.environ.get("KATALOG_BULUT_AYARLARI", "C:/GorselUretimMerkezi"))


def upload_result(item, path):
    binding = catalog_module("link_merkezi.image_binding_v1")
    providers = catalog_module("link_merkezi.providers")
    barcode = item["barcode"]
    cell = item.get("cell") if item.get("cell_jobs") else None
    if not barcode and not cell:
        raise ValueError("Excel satırında barkod yok. Link Merkezi barkodlu dosya adı istiyor.")
    settings = link_settings_root()
    sha = item["result_sha"]
    coordinate = cell if cell else item["excel_row"]
    namespace = hashlib.sha256(encode([item["workbook_sha"],item["sheet"],coordinate,sha]).encode()).hexdigest()[:24]
    filename_id = binding.encode_barcode(barcode) if barcode else "hucre-" + cell
    name = f"{namespace}_{filename_id}_{item['slot']:02}{path.suffix.lower()}"
    identity = dict(sheet=item["sheet"], row=item["excel_row"], sku=item["sku"], barcode=barcode,
                    sequence=item["slot"], workbook_sha=item["workbook_sha"], source_sha=item["reference_id"],
                    final_sha=sha, object_name=name, cloud_folder="/katalog/"+namespace)
    if cell:
        identity["cell"] = cell
    if file_hash(path) != sha:
        raise ValueError("Link Merkezi için gönderilecek dosyanın SHA özeti eşleşmedi.")
    if item.get('link') and item.get('receipt'):
        import json
        from .product_links import LinkReview

        try:
            stored = json.loads(item['receipt'])
            if stored['identity'] != identity:
                raise ValueError('Kayıtlı dosya kimliği değişti.')
            binding.validate_upload(identity,item['link'],stored['provider'],stored['verification'])
        except (TypeError, KeyError, ValueError):
            raise LinkReview('Kayıtlı bağlantının doğrulama bilgisi incelenmeli.') from None
        return item['link'],item['receipt']
    routes = providers._provider_routes(settings)
    if not routes:
        if item.get('upload_attempt'):
            from .product_links import LinkReview
            raise LinkReview("Önceki yüklemeyi kontrol edecek sağlayıcı bağlantısı bulunamadı.")
        raise ValueError("Link Merkezi’nde kullanılabilir sağlayıcı bulunamadı.")
    pool = provider_pool(tuple((r["provider"], tuple(r["keys"])) for r in routes))
    if item.get("remember_upload"):
        from .product_links import tracked_upload
        return tracked_upload(item, path, identity, routes, pool, providers, binding)
    try:
        provider, url, verification, _ = providers._upload_with_failover(path, routes, identity=identity, runtime_root=settings, pool=pool)
    except RuntimeError as exc:
        raise ValueError(providers._upload_failure_kind(getattr(exc, "attempts", []))) from None
    binding.validate_upload(identity, url, provider, verification)
    return url, encode(dict(provider=provider, identity=identity, verification=verification))

