import io

import openpyxl
import pytest

from pmo_agents.project_import.parsers import TooManyRowsError, parse_csv, parse_upload, parse_xlsx


def test_parse_csv_reads_headers_and_rows():
    raw = "Title,Owner\nBuild the thing,Jane\nShip it,Bob\n".encode("utf-8")
    headers, rows = parse_csv(raw)
    assert headers == ["Title", "Owner"]
    assert rows == [
        {"Title": "Build the thing", "Owner": "Jane"},
        {"Title": "Ship it", "Owner": "Bob"},
    ]


def test_parse_csv_handles_utf8_bom():
    raw = "Title,Owner\nBuild the thing,Jane\n".encode("utf-8-sig")
    headers, rows = parse_csv(raw)
    assert headers == ["Title", "Owner"]
    assert rows[0]["Title"] == "Build the thing"


def test_parse_csv_raises_past_max_rows():
    body = "\n".join(f"row{i}" for i in range(2005))
    raw = ("Title\n" + body).encode("utf-8")
    with pytest.raises(TooManyRowsError):
        parse_csv(raw)


def _build_xlsx_bytes(headers, rows) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


def test_parse_xlsx_reads_headers_and_rows():
    raw = _build_xlsx_bytes(["Title", "Owner"], [["Build the thing", "Jane"], ["Ship it", "Bob"]])
    headers, rows = parse_xlsx(raw)
    assert headers == ["Title", "Owner"]
    assert rows == [
        {"Title": "Build the thing", "Owner": "Jane"},
        {"Title": "Ship it", "Owner": "Bob"},
    ]


def test_parse_xlsx_skips_fully_blank_rows():
    raw = _build_xlsx_bytes(["Title"], [["Real row"], [None], ["Another real row"]])
    _, rows = parse_xlsx(raw)
    assert len(rows) == 2


def test_parse_upload_dispatches_by_extension():
    csv_headers, _ = parse_upload("export.csv", "Title\nA\n".encode("utf-8"))
    assert csv_headers == ["Title"]

    xlsx_headers, _ = parse_upload("export.xlsx", _build_xlsx_bytes(["Title"], [["A"]]))
    assert xlsx_headers == ["Title"]


def test_parse_upload_rejects_unknown_extension():
    with pytest.raises(ValueError):
        parse_upload("export.txt", b"Title\nA\n")
