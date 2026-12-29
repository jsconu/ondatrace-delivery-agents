"""File parsing for Project Import -- pure, no interpretation of what the columns MEAN. Reads a
raw CSV, Plane JSON or XLSX upload into (headers, rows); mapping.py is the layer that decides what each column
means for this app's own vocabulary.
"""

from __future__ import annotations

import csv
import io
import json

import openpyxl

from .plane import SIGNATURE, InvalidPlaneExport, plane_rows

MAX_ROWS = 2000


class TooManyRowsError(ValueError):
    """A file's data rows exceeded MAX_ROWS -- a real project export is never anywhere near this
    size, so this is a soft cap against a pathological file ballooning the jsonb staging row."""


def parse_csv(raw_bytes: bytes) -> tuple[list[str], list[dict]]:
    """Decodes utf-8-sig -- Excel-exported CSVs commonly carry a BOM -- then reads via stdlib
    csv.DictReader."""
    text = raw_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    headers = list(reader.fieldnames or [])
    rows = [dict(row) for row in reader]
    if len(rows) > MAX_ROWS:
        raise TooManyRowsError(f"This file has {len(rows)} rows; the import limit is {MAX_ROWS}.")
    return headers, rows


def parse_xlsx(raw_bytes: bytes) -> tuple[list[str], list[dict]]:
    """openpyxl, first sheet, first row = headers."""
    workbook = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    row_iter = sheet.iter_rows(values_only=True)
    try:
        header_row = next(row_iter)
    except StopIteration:
        return [], []
    headers = [str(h) if h is not None else "" for h in header_row]
    rows: list[dict] = []
    for raw_row in row_iter:
        if all(v is None for v in raw_row):
            continue
        rows.append({
            headers[i]: ("" if raw_row[i] is None else raw_row[i])
            for i in range(min(len(headers), len(raw_row)))
        })
        if len(rows) > MAX_ROWS:
            raise TooManyRowsError(f"This file has more than {MAX_ROWS} rows; the import limit is {MAX_ROWS}.")
    return headers, rows


def parse_upload(filename: str, raw_bytes: bytes) -> tuple[list[str], list[dict]]:
    """Dispatches by file extension -- the one entry point webapp routes call."""
    lower = filename.lower()
    if lower.endswith(".xlsx"):
        return parse_xlsx(raw_bytes)
    if lower.endswith(".json"):
        try:
            rows = json.loads(raw_bytes.decode("utf-8-sig"))
            if not isinstance(rows, list):
                raise InvalidPlaneExport()
            if len(rows) > MAX_ROWS:
                raise TooManyRowsError(f"This file has more than {MAX_ROWS} rows; the import limit is {MAX_ROWS}.")
            return plane_rows(rows, csv_input=False)
        except TooManyRowsError:
            raise
        except (ValueError, RecursionError):
            raise InvalidPlaneExport() from None
    if lower.endswith(".csv"):
        headers, rows = parse_csv(raw_bytes)
        if SIGNATURE <= set(headers):
            if len(headers) != len(set(headers)):
                raise InvalidPlaneExport()
            try:
                return plane_rows(rows, csv_input=True)
            except (ValueError, RecursionError):
                raise InvalidPlaneExport() from None
        return headers, rows
    raise ValueError("Choose a CSV, XLSX or Plane work item JSON file.")
