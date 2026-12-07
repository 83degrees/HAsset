
"""Authenticated Ingress entry points for Excel interchange."""

from flask import render_template, send_file

from .excel_analysis import export_analysis
from .excel_catalogue_export import export_catalogue
from .excel_format import WorkbookError
from .excel_workbooks import write_catalogue

_WORKBOOK_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def register_excel_routes(app, database_path, page_context, app_version):
    @app.get("/settings/excel")
    def excel_interchange():
        return render_template("excel.html", **page_context("Excel interchange"))

    @app.post("/settings/excel/template")
    def excel_template():
        return download(write_catalogue, "HAsset Catalogue Template.xlsx")

    @app.post("/settings/excel/catalogue")
    def excel_catalogue():
        return download(lambda: export_catalogue(database_path), "HAsset Catalogue.xlsx")

    @app.post("/settings/excel/analysis")
    def excel_analysis():
        return download(lambda: export_analysis(database_path, app_version), "HAsset Analysis.xlsx")

    def download(build, name):
        try:
            stream = build()
        except WorkbookError as error:
            return render_template(
                "excel.html", **page_context("Excel interchange", error=error.diagnostic.reason),
            ), 422
        return send_file(stream, mimetype=_WORKBOOK_MIME, as_attachment=True, download_name=name)
