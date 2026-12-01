"""Export the verified cell links without rebuilding the source workbook."""
from __future__ import annotations

import csv
import os
import re
import shutil
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing, contextmanager
from copy import copy
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from xml.dom import Node, minidom
from zipfile import ZipFile

from openpyxl.utils import coordinate_to_tuple, get_column_letter, range_boundaries

from .product_sources import drawing_parts, validate_excel_archive, worksheet_parts


@contextmanager
def atomic_output(destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".part", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        yield temporary
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def elements(parent, name=None):
    return [node for node in parent.childNodes if node.nodeType == Node.ELEMENT_NODE
            and (name is None or node.localName == name)]


def add_element(parent, name, before=None):
    qualified_name = f"{parent.prefix}:{name}" if parent.prefix else name
    node = parent.ownerDocument.createElementNS(parent.namespaceURI, qualified_name)
    return parent.insertBefore(node, before)


def coordinate(row, col):
    return f"{get_column_letter(col)}{row}"


def positions(nodes, index):
    previous = 0
    for node in nodes:
        reference = node.getAttribute("r")
        previous = index(reference) if reference else previous + 1
        yield previous, node


def update_cell(row, target, url, existing, before):
    cell = existing if existing is not None else add_element(row, "c", before)
    cell.setAttribute("r", target)
    cell.setAttribute("t", "inlineStr")
    if cell.hasAttribute("vm"):
        cell.removeAttribute("vm")  # Metadata for the replaced value, e.g. an in-cell image.
    for obsolete in elements(cell):
        if obsolete.localName in ("v", "f", "is"):
            cell.removeChild(obsolete)
            obsolete.unlink()
    inline = add_element(cell, "is", cell.firstChild)
    text = add_element(inline, "t")
    text.appendChild(cell.ownerDocument.createTextNode(url))


def area(left, top, right, bottom):
    start, end = coordinate(top, left), coordinate(bottom, right)
    return start if start == end else f"{start}:{end}"


def surviving_hyperlinks(hyperlink, rows, row_numbers):
    """Keep any stand-alone or range hyperlink belonging to an untouched cell."""
    original = hyperlink.getAttribute("ref")
    left, top, right, bottom = range_boundaries(original)
    first = top
    for index in range(bisect_left(row_numbers, top), bisect_right(row_numbers, bottom)):
        row = row_numbers[index]
        cells = rows[row]
        replaced = [col for col in cells if left <= col <= right]
        if not replaced:
            continue
        if first < row:
            yield area(left, first, right, row - 1)
        start = left
        for col in replaced:
            if start < col:
                yield area(start, row, col - 1, row)
            start = col + 1
        if start <= right:
            yield area(start, row, right, row)
        first = row + 1
    if first <= bottom:
        yield area(left, first, right, bottom)


def update_sheet(data, targets):
    with minidom.parse(data) as doc:
        root = doc.documentElement
        sheet_data, = elements(root, "sheetData")
        rows = elements(sheet_data, "row")
        row_numbers = tuple(targets)
        for dimension in elements(root, "dimension"):
            left, top, right, bottom = range_boundaries(dimension.getAttribute("ref"))
            linked_left = min(min(cells) for cells in targets.values())
            linked_right = max(max(cells) for cells in targets.values())
            bounds = (min(left, linked_left), min(top, row_numbers[0]), max(right, linked_right), max(bottom, row_numbers[-1]))
            if bounds != (left, top, right, bottom):
                dimension.setAttribute("ref", area(*bounds))
        updated = iter(targets.items())
        pending = next(updated, None)
        # The original can contain only a floating picture with no corresponding row or cell.
        last = (float("inf"), None)
        for present, row in chain(positions(rows, int), (last,)):
            while pending and pending[0] <= present:
                number, links = pending
                dest_row = row if number == present else add_element(sheet_data, "row", row)
                dest_row.setAttribute("r", str(number))
                cells = positions(elements(dest_row, "c"), lambda reference: coordinate_to_tuple(reference)[1])
                cell_col, cell = next(cells, last)
                for col, url in links.items():
                    while cell_col < col:
                        cell_col, cell = next(cells, last)
                    target = coordinate(number, col)
                    existing = cell if cell_col == col else None
                    update_cell(dest_row, target, url, existing, cell)
                pending = next(updated, None)
        for container in elements(root, "hyperlinks"):
            for hyperlink in elements(container, "hyperlink"):
                surviving = list(surviving_hyperlinks(hyperlink, targets, row_numbers))
                if surviving == [hyperlink.getAttribute("ref")]:
                    continue
                for destination in surviving:
                    retained = hyperlink.cloneNode(True)
                    retained.setAttribute("ref", destination)
                    container.insertBefore(retained, hyperlink)
                container.removeChild(hyperlink)
                hyperlink.unlink()
            if not elements(container):
                root.removeChild(container)
                container.unlink()
        return doc.toxml(encoding="utf-8")


def remove_replaced_pictures(data, targets):
    with minidom.parse(data) as doc:
        root = doc.documentElement
        removed = False
        for anchor in elements(root):
            if anchor.localName not in ("oneCellAnchor", "twoCellAnchor") or not elements(anchor, "pic"):
                continue
            start = elements(anchor, "from")
            if not start:
                continue
            properties = {node.localName: node.firstChild.data for node in elements(start[0]) if node.firstChild}
            row, col = int(properties["row"]) + 1, int(properties["col"]) + 1
            if col in targets.get(row, ()):
                root.removeChild(anchor)
                anchor.unlink()
                removed = True
        return doc.toxml(encoding="utf-8") if removed else None


def validate_result_link(url):
    value = urlsplit(url)
    if (value.scheme != "https" or not value.hostname or value.username is not None or value.fragment
            or len(url) > 32767):
        raise ValueError("Çıktı için doğrulanmış bir HTTPS bağlantısı gerekli.")


def verify_linked_workbook(path, sheets):
    """Reopen the staged workbook and verify every written cell before publishing."""
    from openpyxl import load_workbook

    with path.open("rb") as stream, closing(load_workbook(stream, read_only=True, keep_links=False)) as book:
        for title, targets in sheets.items():
            first, last = min(targets), max(targets)
            max_col = max(max(cells) for cells in targets.values())
            rows = book[title].iter_rows(min_row=first, max_row=last, max_col=max_col, values_only=True)
            checked = 0
            for number, values in enumerate(rows, first):
                for col, url in targets.get(number, {}).items():
                    if len(values) < col or values[col - 1] != url:
                        raise ValueError(f"Excel çıktısındaki bağlantı doğrulanamadı: {title}!{coordinate(number, col)}")
                    checked += 1
            if checked != sum(map(len, targets.values())):
                raise ValueError(f"Excel çıktısındaki bağlantılar eksik: {title}")


def write_linked_workbook(source, destination, links):
    """Write only verified cell URLs to a separate .xlsx and retain all other package parts."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or (destination.exists() and source.samefile(destination)):
        raise ValueError("Çıktı dosyası kaynak Excel’den farklı olmalı.")
    targets = defaultdict(dict)
    for sheet, cell, url in links:
        validate_result_link(url)
        if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", cell):
            raise ValueError("Çıktı Excel hücre konumu geçersiz.")
        row, col = coordinate_to_tuple(cell)
        if row > 1_048_576 or col > 16_384 or (row, col) in targets[sheet]:
            raise ValueError("Çıktı Excel hücre konumu geçersiz veya tekrarlı.")
        targets[sheet][row, col] = url
    if not targets:
        with atomic_output(destination) as temporary:
            shutil.copyfile(source, temporary)
            verify_linked_workbook(temporary, {})
        return

    with ZipFile(source) as workbook, atomic_output(destination) as temporary:
        validate_excel_archive(workbook)
        sheets = worksheet_parts(workbook)
        patches, written = {}, {}
        for sheet, cells in targets.items():
            if sheet not in sheets:
                raise ValueError(f"Çıktı hücresinin sayfası bulunamadı: {sheet}")
            by_row = defaultdict(dict)
            for (row, col), url in sorted(cells.items()):
                by_row[row][col] = url
            written[sheet] = by_row
            page = sheets[sheet]
            patches[page] = (update_sheet, by_row)
            for drawing in drawing_parts(workbook, page):
                patches[drawing] = (remove_replaced_pictures, by_row)

        with ZipFile(temporary, "w") as output:
            for entry in workbook.infolist():
                with workbook.open(entry) as original:
                    patch = patches.get(entry.filename)
                    replacement = patch[0](original, patch[1]) if patch else None
                    if replacement is not None:
                        output.writestr(copy(entry), replacement)
                    else:
                        original.seek(0)
                        with output.open(copy(entry), "w", force_zip64=entry.file_size >= 2**31) as target:
                            shutil.copyfileobj(original, target, 1024 * 1024)
        verify_linked_workbook(temporary, written)


def safe_csv(value):
    text = str(value if value is not None else "")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else text


def write_skipped_report(destination, filename, stats, items):
    """UTF-8 CSV that Excel can open without interpreting source data as formulas."""
    with atomic_output(destination) as temporary, temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        table = csv.writer(stream, delimiter=";")
        table.writerow(["Dosya", safe_csv(filename)])
        table.writerow(["Başarılı", stats.get("successful", 0)])
        table.writerow(["Atlandı", stats.get("skipped", 0)])
        if stats.get("errors"):
            table.writerow(["İşlem hatası", stats["errors"]])
        table.writerow([])
        table.writerow(["Dosya", "Sayfa", "Excel satırı", "Hücre", "Görsel numarası", "Stok kodu",
                        "Barkod", "Deneme sayısı", "Durum", "Deneme hata nedenleri"])
        for item in items:
            attempts = item.get("attempts", [])
            reasons = [f"{index}. {attempt.get('reason', '') if isinstance(attempt, dict) else attempt}"
                       for index, attempt in enumerate(attempts, 1)]
            table.writerow([safe_csv(filename), safe_csv(item["sheet"]), item["excel_row"], item["cell"],
                            item["slot"], safe_csv(item.get("sku")), safe_csv(item.get("barcode")),
                            item.get("attempt_count", len(attempts)), item.get("issue") or "Atlandı — kalite doğrulanamadı",
                            "\n".join(reasons) or safe_csv(item.get("detail"))])
