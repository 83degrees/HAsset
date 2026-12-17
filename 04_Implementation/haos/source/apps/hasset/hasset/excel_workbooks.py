
"""Read Catalogue input and write private, literal interchange workbooks."""

from contextlib import closing
from pathlib import Path
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile
from xml.etree.ElementTree import ParseError
from warnings import catch_warnings, filterwarnings
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.common import DefusedXmlException
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException
from openpyxl.writer.excel import ExcelWriter
from openpyxl.worksheet.filters import AutoFilter
from openpyxl.worksheet.table import Table, TableColumn, TableStyleInfo

from .excel_format import (
    CATALOGUE_HEADERS, CATALOGUE_LAYOUTS, DIAGNOSTIC_HEADERS, DIAGNOSTICS, FORMAT_VERSION,
    GENERATED_EXPECTED_ENTITIES, METADATA,
    CatalogueRow, Diagnostic, WorkbookError, metadata_rows,
)
from .excel_package import (
    MAX_CELLS, MAX_EXPANDED, MAX_PART, MAX_RATIO, MAX_ROWS, MAX_TEXT, MAX_UPLOAD,
    validate_package,
)

_MAX_EXPORT_COLUMNS = 64
_MAX_ANALYSIS_SHEETS = 64


def _value(cell):
    return cell.value


def _present(cell):
    return cell.value is not None and cell.value != ""


def _literal(cell):
    return not _present(cell) or (cell.data_type in {"s", "inlineStr"} and isinstance(cell.value, str))


def _get_header(name, rows, expected, diagnostics):
    cells = next(rows, ())
    names = [_value(cell) for cell in cells if _present(cell)]
    if not names and not any(_present(cell) for row in rows for cell in row):
        if name == METADATA:
            diagnostics.append(Diagnostic("metadata.missing", "Workbook Information is required.", name))
        return None
    if (
        {value for value in names if isinstance(value, str)} != set(expected)
        or len(names) != len(expected) or any(not _literal(cell) for cell in cells)
    ):
        diagnostics.append(Diagnostic(
            "sheet.headers", "The first row must contain each required header exactly once.", name, 1,
        ))
        return None
    return {cell.value: offset for offset, cell in enumerate(cells) if _present(cell)}


def _defined_cells(name, rows, offsets, diagnostics):
    columns = set(offsets.values())
    for number, cells in enumerate(rows, 2):
        if any(_present(cell) for index, cell in enumerate(cells) if index not in columns):
            diagnostics.append(Diagnostic(
                "sheet.columns", "This row has data outside the defined headers.", name, number,
            ))
            continue
        yield number, cells


def _metadata(rows, offsets, diagnostics, version):
    values = {}
    for row_number, cells in _defined_cells(METADATA, rows, offsets, diagnostics):
        if not any(map(_present, cells)):
            continue
        key, value = (cells[offsets[header]] for header in CATALOGUE_HEADERS[METADATA])
        name = key.value
        if (
            not _literal(key) or not _literal(value) or not _present(value)
            or not isinstance(name, str) or name not in {"Format Version", "Purpose"}
            or name in values
        ):
            diagnostics.append(Diagnostic(
                "metadata.entry", "Use a single literal value for each supported metadata key.", METADATA, row_number,
            ))
            continue
        values[name] = value.value
    if values.get("Format Version") != version:
        diagnostics.append(Diagnostic(
            "metadata.version", f"Format Version must be the text value {version}.", METADATA, field="Value",
        ))
    if values.get("Purpose") != "Catalogue":
        diagnostics.append(Diagnostic(
            "metadata.purpose", "Only a Catalogue workbook can be imported.", METADATA, field="Value",
        ))


def _catalogue_sheet(name, rows, offsets, diagnostics, commands, *, include_context):
    for row_number, cells in _defined_cells(name, rows, offsets, diagnostics):
        if name == GENERATED_EXPECTED_ENTITIES:
            continue
        if not _present(cells[offsets["Operation"]]) and (
            not include_context or not any(_present(cells[offset]) for offset in offsets.values())
        ):
            continue
        invalid = False
        for field, offset in offsets.items():
            if not _literal(cells[offset]):
                diagnostics.append(Diagnostic(
                    "cell.literal", "Active workbook values must be literal Excel text.", name, row_number, field,
                ))
                invalid = True
        if invalid:
            continue
        values = {
            field: cells[offset].value if _present(cells[offset]) else None
            for field, offset in offsets.items()
        }
        commands.append(CatalogueRow(name, row_number, values))


def read_catalogue(source, *, version=FORMAT_VERSION, include_context=False):
    """Return physical row locations, literal fields, and safe structural diagnostics."""
    layout = CATALOGUE_LAYOUTS[version]
    max_columns = max(map(len, layout.values()))
    validate_package(source, max_sheets=len(layout), max_columns=max_columns)
    commands, diagnostics = [], []
    try:
        with closing(load_workbook(source, read_only=True, keep_links=False, data_only=False)) as workbook:
            if METADATA not in workbook.sheetnames:
                diagnostics.append(Diagnostic("metadata.missing", "Workbook Information is required."))
                return commands, diagnostics
            metadata = workbook[METADATA]
            metadata.reset_dimensions()
            rows = metadata.iter_rows(max_col=max_columns)
            offsets = _get_header(METADATA, rows, layout[METADATA], diagnostics)
            if offsets is not None:
                _metadata(rows, offsets, diagnostics, version)
            if diagnostics:
                return commands, diagnostics
            for sheet in workbook.worksheets:
                name = sheet.title
                if name == METADATA:
                    continue
                if name not in layout:
                    diagnostics.append(Diagnostic("sheet.unknown", "The workbook contains an unsupported worksheet."))
                    continue
                expected = layout[name]
                sheet.reset_dimensions()
                rows = sheet.iter_rows(max_col=max_columns)
                offsets = _get_header(name, rows, expected, diagnostics)
                if offsets is None:
                    continue
                _catalogue_sheet(name, rows, offsets, diagnostics, commands, include_context=include_context)
    except (
        AttributeError, BadZipFile, DefusedXmlException, IndexError, InvalidFileException, KeyError,
        OverflowError, ParseError, TypeError, ValueError,
    ) as error:
        if isinstance(error, WorkbookError):
            raise
        raise WorkbookError("workbook.read", "The workbook contains unreadable Excel data.") from None
    return commands, diagnostics


def _append_row(sheet, values):
    cells = []
    for value in values:
        if value is None:
            cells.append(None)
            continue
        if not isinstance(value, str) or len(value) > MAX_TEXT:
            raise WorkbookError("export.cell", "A report value is outside the supported Excel text limits.")
        try:
            cell = WriteOnlyCell(sheet, value=value)
        except IllegalCharacterError:
            raise WorkbookError("export.cell", "A report value cannot be represented as Excel text.") from None
        cell.data_type = "s"
        cells.append(cell)
    sheet.append(cells)


def _write_sheet(workbook, index, name, headings, data, rows_left, cells_left):
    if not headings or len(headings) > _MAX_EXPORT_COLUMNS:
        raise WorkbookError("export.columns", "The report exceeds the supported column limit.")
    sheet = workbook.create_sheet(name)
    sheet.freeze_panes = "A2"
    for position, title in enumerate(headings, 1):
        sheet.column_dimensions[get_column_letter(position)].width = max(15, min(len(title) + 3, 36))
    count, populated = 1, len(headings)
    _append_row(sheet, headings)
    try:
        for row in data:
            if len(row) != len(headings):
                raise WorkbookError("export.columns", "A report row does not match its headings.")
            count += 1
            populated += sum(value is not None for value in row)
            if count > rows_left or populated > cells_left:
                raise WorkbookError("export.limit", "The complete report exceeds the Excel interchange limits.")
            _append_row(sheet, row)
            if count % 32 == 0 and Path(sheet._writer.out).stat().st_size > MAX_PART:
                raise WorkbookError("export.limit", "A generated worksheet exceeds the Excel part size limit.")
        if count == 1:
            sheet.append([None] * len(headings))
            count += 1
        if count > rows_left or populated > cells_left:
            raise WorkbookError("export.limit", "The complete report exceeds the Excel interchange limits.")
        reference = f"A1:{get_column_letter(len(headings))}{count}"
        table = Table(
            displayName=f"HAssetTable{index}", ref=reference, autoFilter=AutoFilter(ref=reference),
            tableColumns=[TableColumn(id=position, name=title) for position, title in enumerate(headings, 1)],
            tableStyleInfo=TableStyleInfo(name="TableStyleMedium2", showRowStripes=True),
        )
        with catch_warnings():
            # Every named column was supplied when the table was constructed.
            filterwarnings("ignore", message="In write-only mode you must add table columns manually")
            sheet.add_table(table)
    finally:
        sheet.close()
    path = Path(sheet._writer.out)
    if path.stat().st_size > MAX_PART:
        raise WorkbookError("export.limit", "A generated worksheet exceeds the Excel part size limit.")
    xml = path.read_bytes()
    if b"\r" in xml:
        # The stdlib XML writer emits literal CR, which an XML reader normalises to LF.
        xml = xml.replace(b"\r", b"&#13;")
        if len(xml) > MAX_PART:
            raise WorkbookError("export.limit", "A generated worksheet exceeds the Excel part size limit.")
        path.write_bytes(xml)
    return count, populated, len(xml)


def _write_package(workbook, stream):
    with SpooledTemporaryFile(max_size=1024**2) as compressed:
        with ZipFile(compressed, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            ExcelWriter(workbook, archive).save()
        compressed.seek(0)
        with ZipFile(compressed) as original:
            if not any(info.file_size > MAX_RATIO * info.compress_size for info in original.infolist()):
                compressed.seek(0)
                copyfileobj(compressed, stream)
                return
            with ZipFile(stream, "w", compression=ZIP_DEFLATED, compresslevel=1) as checked:
                for info in original.infolist():
                    method = ZIP_STORED if info.file_size > MAX_RATIO * info.compress_size else ZIP_DEFLATED
                    checked.writestr(info.filename, original.read(info), compress_type=method)


def write_workbook(purpose, sheets, *, version=FORMAT_VERSION):
    """Return a seekable, validated workbook. The caller owns the stream."""
    workbook = Workbook(write_only=True)
    stream = SpooledTemporaryFile(max_size=1024**2)
    catalogue = CATALOGUE_LAYOUTS[version] if purpose == "Catalogue" else None
    max_sheets = len(catalogue) if catalogue else _MAX_ANALYSIS_SHEETS
    max_columns = max(map(len, catalogue.values())) if catalogue else _MAX_EXPORT_COLUMNS
    rows_left, cells_left, bytes_left = MAX_ROWS, MAX_CELLS, MAX_EXPANDED
    try:
        all_sheets = [(METADATA, CATALOGUE_HEADERS[METADATA], metadata_rows(purpose, version)), *sheets]
        if len(all_sheets) > max_sheets:
            raise WorkbookError("export.limit", "The complete report exceeds the worksheet limit.")
        for index, (name, headings, rows) in enumerate(all_sheets, 1):
            used_rows, used_cells, used_bytes = _write_sheet(
                workbook, index, name, headings, rows, rows_left, cells_left,
            )
            rows_left -= used_rows
            cells_left -= used_cells
            bytes_left -= used_bytes
            if bytes_left < 0:
                raise WorkbookError("export.limit", "The complete report exceeds the Excel package limit.")
        _write_package(workbook, stream)
        if stream.tell() > MAX_UPLOAD:
            raise WorkbookError("export.limit", "The complete report exceeds the workbook size limit.")
        validate_package(stream, max_sheets=max_sheets, max_columns=max_columns)
        if purpose == "Catalogue":
            _, problems = read_catalogue(stream, version=version)
            if problems:
                raise WorkbookError("export.format", "The generated Catalogue did not pass format verification.")
        stream.seek(0)
        return stream
    except Exception:
        stream.close()
        raise
    finally:
        for sheet in workbook.worksheets:
            writer = sheet._writer
            if writer is not None:
                # The writer's normal archive path removes its temporary worksheet file.
                if Path(writer.out).exists():
                    writer.cleanup()


def write_catalogue(rows_by_sheet=None, *, version=FORMAT_VERSION):
    rows_by_sheet = rows_by_sheet or {}
    sheets = [
        (name, headings, rows_by_sheet.get(name, ()))
        for name, headings in CATALOGUE_LAYOUTS[version].items() if name != METADATA
    ]
    return write_workbook("Catalogue", sheets, version=version)


def write_diagnostics(diagnostics, *, version=FORMAT_VERSION):
    return write_workbook(
        "Validation Report",
        [(DIAGNOSTICS, DIAGNOSTIC_HEADERS, (entry.cells() for entry in diagnostics))],
        version=version,
    )
