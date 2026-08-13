"""Raw .xlsx row parsing for the Excel bootstrap-import pipeline
(app/services/excel_import.py, Sprint 9). No openpyxl/pandas dependency --
an .xlsx is a zip of XML, and stdlib zipfile+xml.etree reads it directly.
"""

import re
import xml.etree.ElementTree as ET
import zipfile

_SPREADSHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _col_letters_to_index(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref).group(1)  # type: ignore[union-attr]
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def parse_excel_rows(path: str) -> list[dict[str, str | None]]:
    """Real column-name-keyed rows from the raw .xlsx -- no openpyxl/pandas
    dependency; an .xlsx is a zip of XML, and stdlib zipfile+xml.etree reads
    it directly. Row 1 is the header; every subsequent row becomes one dict
    keyed by header name (missing/empty cells are simply absent, so callers
    use .get(...))."""
    with zipfile.ZipFile(path) as archive:
        shared_xml = archive.read("xl/sharedStrings.xml")
        sheet_xml = archive.read("xl/worksheets/sheet1.xml")

    shared_root = ET.fromstring(shared_xml)
    shared_strings = [
        "".join((t.text or "") for t in si.findall(f".//{_SPREADSHEET_NS}t"))
        for si in shared_root.findall(f"{_SPREADSHEET_NS}si")
    ]

    def cell_value(cell: ET.Element) -> str | None:
        value = cell.find(f"{_SPREADSHEET_NS}v")
        if value is None:
            return None
        return shared_strings[int(value.text)] if cell.get("t") == "s" else value.text

    sheet_root = ET.fromstring(sheet_xml)
    rows = sheet_root.find(f"{_SPREADSHEET_NS}sheetData").findall(f"{_SPREADSHEET_NS}row")  # type: ignore[union-attr]
    headers = [cell_value(c) for c in rows[0].findall(f"{_SPREADSHEET_NS}c")]

    parsed: list[dict[str, str | None]] = []
    for row in rows[1:]:
        entry: dict[str, str | None] = {}
        for cell in row.findall(f"{_SPREADSHEET_NS}c"):
            index = _col_letters_to_index(cell.get("r"))  # type: ignore[arg-type]
            if index < len(headers) and headers[index] is not None:
                entry[headers[index]] = cell_value(cell)  # type: ignore[index]
        parsed.append(entry)
    return parsed
