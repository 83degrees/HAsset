
from contextlib import closing
from io import BytesIO
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook

from hasset.excel_format import CATALOGUE_HEADERS, Diagnostic, WorkbookError, metadata_rows
from hasset.excel_package import validate_package
from hasset.excel_workbooks import read_catalogue, write_catalogue, write_diagnostics


def workbook_with(*sheets, purpose="Catalogue"):
    workbook = Workbook()
    workbook.remove(workbook.active)
    meta = workbook.create_sheet("Workbook Information")
    meta.append(("Key", "Value"))
    for row in metadata_rows(purpose):
        meta.append(row)
    for name, rows in sheets:
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    stream = BytesIO()
    workbook.save(stream)
    return stream


def rewrite(stream, *, replace=None, extra=(), compression=0):
    result = BytesIO()
    with ZipFile(stream) as original, ZipFile(result, "w", compression=compression) as rewritten:
        for entry in original.infolist():
            content = original.read(entry)
            if replace is not None and entry.filename == replace[0]:
                content = replace[1](content)
            rewritten.writestr(entry.filename, content)
        for name, content in extra:
            rewritten.writestr(name, content)
    return result


class ExcelWorkbookTests(unittest.TestCase):
    def test_catalogue_template_has_all_exact_headings_and_tables(self):
        with write_catalogue() as stream:
            commands, problems = read_catalogue(stream)
            self.assertEqual((commands, problems), ([], []))
            with closing(load_workbook(stream)) as workbook:
                self.assertEqual(workbook.sheetnames, list(CATALOGUE_HEADERS))
                for name, headings in CATALOGUE_HEADERS.items():
                    with self.subTest(worksheet=name):
                        sheet = workbook[name]
                        self.assertEqual(tuple(cell.value for cell in sheet[1]), headings)
                        self.assertEqual(sheet.freeze_panes, "A2")
                        self.assertEqual(len(sheet.tables), 1)

    def test_literal_formula_like_text_round_trips(self):
        for value in ("=SUM(A1:A2)", "+123", "-123", "@name", "\tlabel", "\rlabel", "001"):
            row = ("Create", None, None, "code", value, "##CLEAR")
            with self.subTest(value=value), write_catalogue({"Domains": [row]}) as stream:
                commands, problems = read_catalogue(stream)
                self.assertEqual(problems, [])
                self.assertEqual(commands[0].values["Display Name"], value)
                self.assertEqual(commands[0].values["Description"], "##CLEAR")
                with ZipFile(stream) as package:
                    self.assertNotIn(b"<f", package.read("xl/worksheets/sheet10.xml"))

    def test_reordered_headings_and_omitted_sheets(self):
        headings = tuple(reversed(CATALOGUE_HEADERS["Domains"]))
        row = (None, "Sensor", "sensor", "newDomain", None, "Create")
        with workbook_with(("Domains", [headings, row])) as stream:
            commands, problems = read_catalogue(stream)
        self.assertEqual(problems, [])
        self.assertEqual(commands[0].row, 2)
        self.assertEqual(commands[0].values["Workbook Reference"], "newDomain")

    def test_numeric_types_only_diagnose_active_rows(self):
        rows = [CATALOGUE_HEADERS["Domains"], [None, None, None, 7], ["Create", None, None, 8]]
        with workbook_with(("Domains", rows)) as stream:
            commands, problems = read_catalogue(stream)
        self.assertEqual(commands, [])
        self.assertEqual([(entry.code, entry.row, entry.field) for entry in problems], [("cell.literal", 3, "Code")])

    def test_data_outside_the_header_is_rejected_even_on_inactive_rows(self):
        rows = [CATALOGUE_HEADERS["Domains"], [None] * 6 + ["present"]]
        with workbook_with(("Domains", rows)) as stream:
            _, problems = read_catalogue(stream)
        self.assertEqual([(entry.code, entry.row) for entry in problems], [("sheet.columns", 2)])

    def test_formula_in_an_inactive_row_is_rejected(self):
        rows = [CATALOGUE_HEADERS["Domains"], [None, None, None, "=1+1"]]
        with workbook_with(("Domains", rows)) as stream, self.assertRaises(WorkbookError) as result:
            read_catalogue(stream)
        self.assertEqual(result.exception.diagnostic.code, "workbook.formula")

    def test_diagnostics_report_is_nonimportable_and_literal(self):
        with write_diagnostics([Diagnostic("cell.literal", "@literal", "Domains", 2, "Code")]) as stream:
            _, problems = read_catalogue(stream)
            self.assertIn("metadata.purpose", [entry.code for entry in problems])
            with closing(load_workbook(stream)) as workbook:
                self.assertEqual(workbook["Diagnostics"]["F2"].data_type, "s")
                self.assertEqual(workbook["Diagnostics"]["F2"].value, "@literal")

    def test_zip_part_and_content_limits_fail_before_workbook_loading(self):
        with workbook_with() as stream:
            for name, contents in (
                ("../outside.xml", b"<outside/>"),
                ("xl/connections.xml", b"<connections/>"),
            ):
                with self.subTest(name=name), rewrite(stream, extra=[(name, contents)]) as invalid:
                    with self.assertRaises(WorkbookError):
                        validate_package(invalid)
            with rewrite(
                stream, extra=[("xl/sharedStrings.xml", b"<sst>" + b" " * 100_000 + b"</sst>")],
                compression=ZIP_DEFLATED,
            ) as large, self.assertRaises(WorkbookError) as result:
                validate_package(large)
            self.assertEqual(result.exception.diagnostic.code, "workbook.limit")

    def test_sparse_row_bound_and_long_shared_text(self):
        with workbook_with(("Domains", [CATALOGUE_HEADERS["Domains"]])) as stream:
            with rewrite(
                stream,
                replace=("xl/worksheets/sheet2.xml", lambda xml: xml.replace(b'r="1"', b'r="25001"', 1)),
            ) as sparse, self.assertRaises(WorkbookError) as result:
                validate_package(sparse)
            self.assertEqual(result.exception.diagnostic.code, "workbook.limit")
            xml = (
                b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b'<si><t>' + b"x" * 8193 + b"</t></si></sst>"
            )
            with rewrite(stream, extra=[("xl/sharedStrings.xml", xml)]) as long_text:
                with self.assertRaises(WorkbookError) as result:
                    validate_package(long_text)
            self.assertEqual(result.exception.diagnostic.code, "workbook.limit")

    def test_excel_default_document_metadata_does_not_enable_workbook_features(self):
        metadata = (
            b'<extLst><ext uri="{B58B0392-4F1F-4190-BB64-5DF3571DCE5F}">'
            b'<x:calcFeatures xmlns:x="http://schemas.microsoft.com/office/spreadsheetml/2018/calcfeatures">'
            b'<x:feature name="microsoft.com:RD"/></x:calcFeatures></ext></extLst>'
        )
        with workbook_with() as stream:
            def insert(xml):
                return xml.replace(b"</workbook>", metadata + b"</workbook>")
            with rewrite(stream, replace=("xl/workbook.xml", insert)) as native:
                self.assertEqual(read_catalogue(native), ([], []))
            with rewrite(stream, replace=(
                "xl/workbook.xml", lambda xml: insert(xml).replace(b"</x:calcFeatures>", b"<x:formula/></x:calcFeatures>"),
            )) as disallowed:
                with self.assertRaises(WorkbookError):
                    validate_package(disallowed)

    def test_external_relationship_and_dtd_are_rejected(self):
        with workbook_with() as stream:
            relationship = lambda xml: xml.replace(
                b"<Relationship ", b'<Relationship TargetMode="External" ', 1,
            )
            dtd = lambda xml: b"<!DOCTYPE workbook>" + xml
            for name, mutate in (
                ("_rels/.rels", relationship), ("xl/workbook.xml", dtd),
            ):
                with self.subTest(name=name), rewrite(stream, replace=(name, mutate)) as invalid:
                    with self.assertRaises(WorkbookError):
                        validate_package(invalid)
