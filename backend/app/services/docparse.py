"""File parser. Runs as a separate, resource-limited process: `python -m app.services.docparse KIND PATH`.

It imports nothing from the application, gets no environment and prints one JSON document. Macros, formulas and
embedded objects are never executed.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import zipfile

MAX_PAGES, MAX_ROWS, MAX_COLS, MAX_CELL = 60, 5000, 60, 2000
MAX_UNZIPPED = 80_000_000


def fail(state: str, diagnostic: str) -> dict:
    return {"state": state, "diagnostic": diagnostic, "chunks": [], "tables": []}


def cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).replace("\x00", "").split())[:MAX_CELL]


def table(name: str, rows: list[tuple[str, list[str]]]) -> dict | None:
    """The first row with at least two filled cells is the header."""
    for i, (_, cells) in enumerate(rows):
        if sum(bool(c) for c in cells) >= 2:
            width = max(n + 1 for n, c in enumerate(cells) if c)  # ignore the empty area right of the table
            header = [c or f"Column {n + 1}" for n, c in enumerate(cells[:width])]
            body = [{"location": loc, "cells": dict(zip(header, c, strict=False))} for loc, c in rows[i + 1:] if any(c)]
            return {"name": name, "header": header, "rows": body} if body else None
    return None


def parse_csv(data: bytes) -> dict:
    for encoding in ("utf-8-sig", "cp1250", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if "\x00" in text:
        return fail("unsupported", "This is not a text file")
    try:
        dialect = csv.Sniffer().sniff(text[:8000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = []
    for n, r in enumerate(csv.reader(io.StringIO(text), dialect), 1):
        if n > MAX_ROWS:
            return fail("failed", f"The file has more than {MAX_ROWS} rows")
        rows.append((f"row {n}", [cell(c) for c in r[:MAX_COLS]]))
    t = table("Sheet", rows)
    return {"state": "parsed", "diagnostic": None, "tables": [t] if t else [], "chunks": _chunks(rows)}


def _chunks(rows, prefix="") -> list[dict]:
    out = []
    for i in range(0, len(rows), 20):
        part = [(loc, " | ".join(c for c in cells if c)) for loc, cells in rows[i:i + 20]]
        part = [(loc, t) for loc, t in part if t]
        if part:
            out.append({"location": f"{prefix}{part[0][0]} to {part[-1][0]}", "text": "\n".join(t for _, t in part)[:8000]})
    return out[:400]


def parse_xlsx(path: str) -> dict:
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_UNZIPPED or len(infos) > 5000:
            return fail("failed", "The workbook is too large when unpacked")
        names = [i.filename for i in infos]
        if any("vbaProject" in n for n in names):
            return fail("unsupported", "Workbooks with macros are not accepted. Save it as a plain .xlsx file.")
        if "xl/workbook.xml" not in names:
            return fail("unsupported", "This is not an Excel workbook")
    import openpyxl

    # data_only reads the values Excel last calculated; no formula is evaluated here.
    # A handle is passed because stored files have no extension, which openpyxl would refuse.
    wb = openpyxl.load_workbook(open(path, "rb"), read_only=True, data_only=True, keep_links=False)
    tables, chunks, total = [], [], 0
    for ws in wb.worksheets[:20]:
        rows = []
        for n, r in enumerate(ws.iter_rows(values_only=True, max_col=MAX_COLS), 1):
            total += 1
            if total > MAX_ROWS:
                return fail("failed", f"The workbook has more than {MAX_ROWS} rows")
            rows.append((f"sheet {ws.title}, row {n}", [cell(c) for c in r]))
        t = table(ws.title, rows)
        if t:
            tables.append(t)
        chunks += _chunks(rows)
    return {"state": "parsed", "diagnostic": None if tables else "No table was found", "tables": tables, "chunks": chunks}


def parse_pdf(path: str) -> dict:
    import pdfplumber

    tables, chunks, empty = [], [], 0
    with pdfplumber.open(path) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            return fail("failed", f"The PDF has more than {MAX_PAGES} pages")
        for n, page in enumerate(pdf.pages, 1):
            text = (page.extract_text() or "").replace("\x00", "").strip()
            if len(text) < 10:
                empty += 1
                continue
            chunks.append({"location": f"page {n}", "text": text[:8000]})
            for k, raw in enumerate(page.extract_tables() or [], 1):
                t = table(f"Page {n}, table {k}", [(f"page {n}, table {k}, row {i}", [cell(c) for c in r]) for i, r in enumerate(raw, 1)])
                if t:
                    tables.append(t)
            page.close()
        pages = len(pdf.pages)
    if empty == pages:
        return fail("ocr_required", "The PDF contains no text, probably because it is a scan. Text recognition (OCR) is needed; nothing was extracted.")
    note = f"{empty} of {pages} pages contain no text and were not read" if empty else None
    return {"state": "parsed", "diagnostic": note, "tables": tables, "chunks": chunks}


def main(kind: str, path: str) -> dict:
    try:
        if kind == "pdf":
            return parse_pdf(path)
        if kind == "xlsx":
            return parse_xlsx(path)
        with open(path, "rb") as f:
            data = f.read()
        if kind == "csv":
            return parse_csv(data)
        text = data.decode("utf-8", "replace").replace("\x00", "")
        return {"state": "parsed", "diagnostic": None, "tables": [], "chunks": [
            {"location": f"part {i // 4000 + 1}", "text": text[i:i + 4000]} for i in range(0, min(len(text), 400_000), 4000)]}
    except MemoryError:
        return fail("failed", "The file needs too much memory to read")
    except Exception as exc:
        return fail("failed", f"The file is damaged or not readable ({type(exc).__name__})")


if __name__ == "__main__":
    json.dump(main(sys.argv[1], sys.argv[2]), sys.stdout)
