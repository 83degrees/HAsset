
"""Bound and validate the OOXML package before invoking the workbook reader."""

from pathlib import PurePosixPath
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import iterparse
from openpyxl.utils.cell import column_index_from_string

from .excel_format import CATALOGUE_HEADERS, WorkbookError

MAX_UPLOAD = 8 * 1024**2
MAX_REQUEST = 9 * 1024**2
MAX_EXPANDED = 64 * 1024**2
MAX_PART = 16 * 1024**2
MAX_PARTS = 256
MAX_RATIO = 100
MAX_ROWS = 25_000
MAX_CELLS = 250_000
MAX_TEXT = 8_192
MAX_COLUMNS = max(map(len, CATALOGUE_HEADERS.values()))

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
_OFFICE_RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_SHEET_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_ROOT = {
    "[Content_Types].xml": (_CONTENT, "Types", ""),
    "_rels/.rels": (_RELS, "Relationships", ""),
    "docProps/core.xml": (
        "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
        "coreProperties", "application/vnd.openxmlformats-package.core-properties+xml",
    ),
    "docProps/app.xml": (
        "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties",
        "Properties", "application/vnd.openxmlformats-officedocument.extended-properties+xml",
    ),
    "docProps/custom.xml": (
        "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties",
        "Properties", "application/vnd.openxmlformats-officedocument.custom-properties+xml",
    ),
    "xl/workbook.xml": (_MAIN, "workbook", _SHEET_MIME + "sheet.main+xml"),
    "xl/_rels/workbook.xml.rels": (_RELS, "Relationships", ""),
    "xl/styles.xml": (_MAIN, "styleSheet", _SHEET_MIME + "styles+xml"),
    "xl/sharedStrings.xml": (_MAIN, "sst", _SHEET_MIME + "sharedStrings+xml"),
}
_INDEXED = (
    (r"xl/worksheets/sheet[1-9][0-9]*\.xml", _MAIN, "worksheet", _SHEET_MIME + "worksheet+xml"),
    (r"xl/worksheets/_rels/sheet[1-9][0-9]*\.xml\.rels", _RELS, "Relationships", ""),
    (r"xl/tables/table[1-9][0-9]*\.xml", _MAIN, "table", _SHEET_MIME + "table+xml"),
    (r"xl/theme/theme[1-9][0-9]*\.xml", "http://schemas.openxmlformats.org/drawingml/2006/main",
     "theme", "application/vnd.openxmlformats-officedocument.theme+xml"),
)
_RELATIONSHIPS = {
    "officeDocument": "workbook", "worksheet": "worksheet", "styles": "styleSheet",
    "sharedStrings": "sst", "theme": "theme", "table": "table",
    "extended-properties": "Properties", "custom-properties": "Properties",
}
_CORE_REL = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
_ROW = re.compile(r"[1-9][0-9]{0,6}\Z")
_FILTER = re.compile(r"(?:'[^'\[\]]+(?:''[^'\[\]]+)*'|[\w.]+)!\$[A-Z]{1,3}\$[1-9][0-9]*(?::\$[A-Z]{1,3}\$[1-9][0-9]*)?\Z")
_REJECT_TAGS = {
    "externalReferences", "externalReference", "hyperlink", "hyperlinks",
    "conditionalFormatting", "dataValidations", "oleObjects", "controls",
    "drawing", "legacyDrawing", "legacyDrawingHF", "picture", "extLst",
    "pivotTableParts", "pivotCaches", "webPublishItems", "queryTable",
    "mergeCells",
}
_FORMULA_TAGS = {"f", "formula", "formula1", "formula2", "calculatedColumnFormula", "totalsRowFormula"}


def _invalid():
    return WorkbookError("workbook.package", "The file is not a supported literal Excel workbook.")


def _limit():
    return WorkbookError("workbook.limit", "The workbook exceeds an Excel interchange size or structure limit.")


def _part_type(name):
    if name in _ROOT:
        return _ROOT[name]
    for pattern, *kind in _INDEXED:
        if re.fullmatch(pattern, name):
            return tuple(kind)
    raise _invalid()


def _size(source):
    source.seek(0, 2)
    length = source.tell()
    source.seek(0)
    return length


def _parts(archive, max_sheets):
    entries = archive.infolist()
    if len(entries) > MAX_PARTS:
        raise _limit()
    parts = {}
    expanded = compressed = 0
    for entry in entries:
        name = entry.filename
        if (
            entry.orig_filename != name or name in parts or entry.flag_bits & 1
            or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
        ):
            raise _invalid()
        parts[name] = _part_type(name)
        expanded += entry.file_size
        compressed += entry.compress_size
        if entry.file_size > MAX_PART or entry.file_size > MAX_RATIO * entry.compress_size:
            raise _limit()
    if expanded > MAX_EXPANDED or expanded > MAX_RATIO * compressed:
        raise _limit()
    if not {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels"} <= parts.keys():
        raise _invalid()
    if sum(kind[1] == "worksheet" for kind in parts.values()) > max_sheets:
        raise _limit()
    return parts


def _target(source, reference):
    if not reference or re.search(r"[^A-Za-z0-9/_.-]", reference):
        raise _invalid()
    if source == "_rels/.rels":
        origin = PurePosixPath()
    else:
        origin = PurePosixPath(source).parent.parent
    segments = [] if reference.startswith("/") else list(origin.parts)
    for token in reference.lstrip("/").split("/"):
        if token == ".." and segments:
            segments.pop()
        elif token not in {"", ".", ".."}:
            segments.append(token)
        else:
            raise _invalid()
    return "/".join(segments)


def _relationship(part, entry, parts, seen):
    identifier = entry.get("Id")
    mode = entry.get("TargetMode", "Internal")
    relationship_type = entry.get("Type", "")
    role = (
        "coreProperties" if relationship_type == _CORE_REL else
        _RELATIONSHIPS.get(relationship_type.removeprefix(_OFFICE_RELS))
        if relationship_type.startswith(_OFFICE_RELS) else None
    )
    if not identifier or identifier in seen or mode != "Internal" or not role:
        raise _invalid()
    allowed = (
        {"workbook", "coreProperties", "Properties"} if part == "_rels/.rels" else
        {"worksheet", "styleSheet", "sst", "theme"} if part == "xl/_rels/workbook.xml.rels" else
        {"table"}
    )
    target = _target(part, entry.get("Target", ""))
    if role not in allowed or target not in parts or parts[target][1] != role:
        raise _invalid()
    seen.add(identifier)


def _content_type(entry, tag, parts, seen):
    mime = entry.get("ContentType")
    if tag == "Override":
        name = entry.get("PartName", "")
        if not name.startswith("/") or name[1:] not in parts or mime != parts[name[1:]][2]:
            raise _invalid()
    elif tag == "Default":
        name = entry.get("Extension")
        if mime != {"xml": "application/xml", "rels": "application/vnd.openxmlformats-package.relationships+xml"}.get(name):
            raise _invalid()
    else:
        raise _invalid()
    if not name or name in seen or not mime:
        raise _invalid()
    seen.add(name)


def _inspect(binary, name, parts, max_columns, max_sheets):
    namespace, role, _ = parts[name]
    stack = []
    seen = set()
    row_number = column = cell_count = row_count = string_length = 0
    sheet_count = 0
    in_cell = in_string = False
    for event, item in iterparse(binary, events=("start", "end"), forbid_dtd=True):
        tag = item.tag.rsplit("}", 1)[-1]
        if event == "start":
            if not stack and item.tag != f"{{{namespace}}}{role}":
                raise _invalid()
            stack.append(item)
            if len(stack) > 48:
                raise _limit()
            if role == "workbook" and tag == "sheet":
                sheet_count += 1
                if sheet_count > max_sheets:
                    raise _limit()
                if len(stack) != 3 or stack[-2].tag != f"{{{_MAIN}}}sheets":
                    raise _invalid()
            if tag in _FORMULA_TAGS:
                raise WorkbookError("workbook.formula", "Excel formulas are outside the literal workbook format.")
            if tag in _REJECT_TAGS:
                raise _invalid()
            if role == "worksheet" and tag == "row":
                if len(stack) != 3 or stack[-2].tag != f"{{{_MAIN}}}sheetData":
                    raise _invalid()
                coordinate = item.get("r", str(row_number + 1))
                if not _ROW.fullmatch(coordinate) or int(coordinate) <= row_number:
                    raise _invalid()
                row_number = int(coordinate)
                row_count = row_number
                column = 0
                if row_number > MAX_ROWS:
                    raise _limit()
            if role == "worksheet" and tag == "c":
                if len(stack) != 4 or stack[-2].tag != f"{{{_MAIN}}}row":
                    raise _invalid()
                coordinate = item.get("r")
                if coordinate is not None:
                    match = _CELL.fullmatch(coordinate)
                    if not match or int(match[2]) != row_number:
                        raise _invalid()
                    next_column = column_index_from_string(match[1])
                    if next_column <= column:
                        raise _invalid()
                    column = next_column
                else:
                    column += 1
                cell_count += 1
                if cell_count > MAX_CELLS or column > 16_384:
                    raise _limit()
                if item.get("t", "n") not in {"n", "b", "d", "e", "inlineStr", "s", "str"}:
                    raise _invalid()
                in_cell, string_length = True, 0
            if role == "sst" and tag == "si":
                if len(stack) != 2:
                    raise _invalid()
                cell_count += 1
                if cell_count > MAX_CELLS:
                    raise _limit()
                in_string, string_length = True, 0
            continue

        if (in_cell and tag in {"t", "v"}) or (in_string and tag == "t"):
            string_length += len(item.text or "")
            if string_length > MAX_TEXT:
                raise _limit()
            if in_cell and column > max_columns and item.text:
                raise WorkbookError("workbook.columns", "A worksheet contains data outside its supported columns.")
        if role == "workbook" and tag == "definedName":
            if (
                item.get("name") != "_xlnm._FilterDatabase" or item.get("hidden") not in {"1", "true"}
                or not _FILTER.fullmatch(item.text or "")
            ):
                raise WorkbookError("workbook.formula", "Workbook name definitions must be literal table filters.")
        if role == "Relationships" and len(stack) == 2:
            if item.tag != f"{{{_RELS}}}Relationship":
                raise _invalid()
            _relationship(name, item, parts, seen)
        if role == "Types" and len(stack) == 2:
            _content_type(item, tag, parts, seen)
        if tag == "c":
            in_cell = False
        if tag == "si":
            in_string = False
        stack.pop()
        if stack:
            stack[-1].remove(item)
    return row_count, cell_count if role == "worksheet" else 0


def validate_package(source, *, max_sheets=len(CATALOGUE_HEADERS), max_columns=MAX_COLUMNS):
    """Inspect every package part, including parts omitted by the workbook reader."""
    if _size(source) > MAX_UPLOAD:
        raise _limit()
    try:
        with ZipFile(source) as archive:
            parts = _parts(archive, max_sheets)
            rows = cells = 0
            for name in parts:
                with archive.open(name) as binary:
                    added_rows, added_cells = _inspect(binary, name, parts, max_columns, max_sheets)
                    rows += added_rows
                    cells += added_cells
                    if rows > MAX_ROWS or cells > MAX_CELLS:
                        raise _limit()
    except (BadZipFile, ParseError, DefusedXmlException, EOFError, ZlibError) as error:
        raise _invalid() from None
    finally:
        source.seek(0)
