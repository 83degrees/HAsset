
"""Authenticated Ingress entry points for Excel interchange."""

from contextlib import closing
from dataclasses import asdict
from time import time

from flask import abort, redirect, render_template, request, send_file, session, url_for
from itsdangerous import BadSignature

from .database import connect
from .excel_analysis import export_analysis
from .excel_analysis_v2 import export_active_analysis, export_staging_analysis
from .excel_catalogue_export import export_active_catalogue, export_catalogue
from .excel_conversion import conversion_candidate, conversion_report, review_conversion
from .excel_format import FORMAT_VERSION, TARGET_FORMAT_VERSION, Diagnostic, WorkbookError
from .excel_import import ImportDiagnostics, commit_stage, preview_import, workbook_version
from .excel_package import MAX_REQUEST
from .excel_staging import ExcelStageStore, StageCapacity, StageUnavailable, session_binding
from .excel_transaction import ImportPreviewChanged, receipt_filename
from .excel_workbooks import read_catalogue, write_catalogue, write_diagnostics

_WORKBOOK_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def register_excel_routes(app, database_path, page_context, app_version, stage_path, check_csrf, check_origin):
    store = ExcelStageStore(stage_path)

    def binding():
        token = session.get("_csrf")
        if not token:
            abort(403, description="Reload Excel interchange before uploading or confirming a workbook.")
        return session_binding(app.secret_key, request.headers["X-Remote-User-ID"], token)

    def expires():
        serializer = app.session_interface.get_signing_serializer(app)
        cookie = request.cookies.get(app.config["SESSION_COOKIE_NAME"])
        lifetime = app.permanent_session_lifetime.total_seconds()
        try:
            _, timestamp = serializer.loads(cookie, max_age=lifetime, return_timestamp=True)
        except (BadSignature, TypeError):
            abort(403, description="The workbook session has expired. Reload the page.")
        return min(time() + lifetime, timestamp.timestamp() + lifetime)

    def show(error=None, status=200, **details):
        return render_template("excel.html", **page_context("Excel interchange", error=error, **details)), status

    def receipt(identity):
        with connect(database_path) as db:
            return db.execute("SELECT * FROM excel_imports WHERE id=?", (identity,)).fetchone()

    def version():
        with connect(database_path) as db:
            return workbook_version(db)

    def show_stage(stage):
        if stage.receipt_id:
            return show(stage=stage.identity, receipt=receipt(stage.receipt_id))
        if stage.data.get("kind") == "conversion":
            return show(stage=stage.identity, conversion=stage.data, diagnostics=stage.data["diagnostics"])
        if stage.data.get("version", FORMAT_VERSION) != version():
            return show("The catalogue mode changed. Close this review and upload a workbook in the current format.",
                        409, stage=stage.identity)
        return show(stage=stage.identity, review=stage.data.get("review"), diagnostics=stage.data["diagnostics"])

    @app.get("/settings/excel")
    def excel_interchange():
        check_origin()
        if identity := session.get("excel_stage"):
            try:
                with store.bound(identity, binding()) as stage:
                    return show_stage(stage)
            except StageUnavailable:
                session.pop("excel_stage", None)
        return show()

    @app.post("/settings/excel/template")
    def excel_template():
        return download(lambda: write_catalogue(version=version()), "HAsset Catalogue Template.xlsx")

    @app.post("/settings/excel/catalogue")
    def excel_catalogue():
        exporter = export_active_catalogue if version() == TARGET_FORMAT_VERSION else export_catalogue
        return download(lambda: exporter(database_path), "HAsset Catalogue.xlsx")

    @app.post("/settings/excel/analysis")
    def excel_analysis():
        exporter = export_active_analysis if version() == TARGET_FORMAT_VERSION else export_analysis
        return download(lambda: exporter(database_path, app_version), "HAsset Analysis.xlsx")

    @app.post("/settings/excel/staging-analysis")
    def excel_staging_analysis():
        return download(lambda: export_staging_analysis(database_path, app_version), "HAsset Staging Analysis v2.xlsx")

    def upload_workbook(build):
        if request.mimetype != "multipart/form-data":
            abort(415, description="Choose a Catalogue workbook to upload.")
        request.max_content_length = MAX_REQUEST
        request.max_form_parts = 3
        try:
            with store.reserve_parser(binding(), expires()) as seed:
                check_csrf()
                files = request.files.getlist("workbook")
                if len(files) != 1 or not files[0].filename or len(request.files) != 1:
                    return show("Choose one .xlsx Catalogue workbook.", 422)
                with closing(files[0]) as upload:
                    data = build(seed.identity, upload)
                store.save(seed, data)
                session["excel_stage"] = seed.identity
            return redirect(url_for("excel_interchange"), code=303)
        except (StageCapacity, StageUnavailable) as error:
            return show(str(error), 409)

    @app.post("/settings/excel/upload")
    def excel_upload():
        return upload_workbook(lambda stage_id, workbook: prepare_upload(database_path, stage_id, workbook))

    @app.post("/settings/excel/convert")
    def excel_convert():
        return upload_workbook(lambda stage_id, workbook: review_conversion(database_path, stage_id, workbook.stream))

    @app.post("/settings/excel/diagnostics")
    def excel_diagnostics():
        try:
            with store.bound(request.form.get("stage", ""), binding()) as stage:
                if stage.data.get("kind") == "conversion":
                    return download(lambda: conversion_report(stage.data), "HAsset Conversion Review.xlsx")
                diagnostics = [Diagnostic(**row) for row in stage.data.get("diagnostics", ())]
                if not diagnostics:
                    return show("This stage has no validation report.", 409)
                return download(lambda: write_diagnostics(diagnostics, version=stage.data.get("version", FORMAT_VERSION)),
                                "HAsset Validation Report.xlsx")
        except StageUnavailable as error:
            return show(str(error), 409)

    @app.post("/settings/excel/confirm")
    def excel_confirm():
        try:
            with store.bound(request.form.get("stage", ""), binding()) as stage:
                if stage.data.get("kind") == "conversion":
                    return show("Conversion is a dry run. Submit any candidate through a fresh v2 catalogue review.", 422)
                if stage.receipt_id:
                    return redirect(url_for("excel_interchange"), code=303)
                review = stage.data.get("review")
                if review is None:
                    return show("Resolve the workbook errors before confirming.", 422)
                if review["warnings"] and request.form.get("acknowledge") != "yes":
                    return show("Review and acknowledge the warnings before confirming.", 422, stage=stage.identity,
                                review=review, diagnostics=stage.data["diagnostics"])
                commit_stage(database_path, stage, lambda: store.require_current(stage))
                store.retain_receipt(stage)
            return redirect(url_for("excel_interchange"), code=303)
        except ImportPreviewChanged as error:
            return show(str(error), 409, stage=request.form.get("stage"))
        except StageUnavailable as error:
            return show(str(error), 409)

    @app.post("/settings/excel/convert/candidate")
    def excel_conversion_candidate():
        try:
            with store.bound(request.form.get("stage", ""), binding()) as stage:
                if stage.data.get("kind") != "conversion" or stage.data["candidate"] is None:
                    return show("Resolve the conversion decisions before preparing a v2 candidate.", 422)
                if stage.data["acknowledge"] and request.form.get("acknowledge") != "yes":
                    return show("Review the removed Location fields before preparing a v2 candidate.", 422,
                                stage=stage.identity, conversion=stage.data, diagnostics=stage.data["diagnostics"])
                return download(lambda: conversion_candidate(stage.data), "HAsset Catalogue v2 Candidate.xlsx")
        except StageUnavailable as error:
            return show(str(error), 409)

    @app.post("/settings/excel/cancel")
    def excel_cancel():
        try:
            store.cancel(request.form.get("stage", ""), binding())
        except StageUnavailable as error:
            return show(str(error), 409)
        session.pop("excel_stage", None)
        return redirect(url_for("excel_interchange"), code=303)

    def download(build, name):
        try:
            stream = build()
        except WorkbookError as error:
            return show(error.diagnostic.reason, 422)
        return send_file(stream, mimetype=_WORKBOOK_MIME, as_attachment=True, download_name=name)


def prepare_upload(database_path, stage_id, upload):
    with connect(database_path) as db:
        version = workbook_version(db)
    try:
        rows, diagnostics = read_catalogue(upload.stream, version=version)
        if diagnostics:
            return {"version": version, "diagnostics": [asdict(item) for item in diagnostics]}
        review, digest = preview_import(database_path, stage_id, rows, version=version)
    except WorkbookError as error:
        return {"version": version, "diagnostics": [asdict(error.diagnostic)]}
    except ImportDiagnostics as error:
        return {"version": version, "diagnostics": [asdict(item) for item in error.diagnostics]}
    return {
        "version": version, "rows": [asdict(row) for row in rows], "filename": receipt_filename(upload.filename),
        "review": review, "fingerprint": digest, "diagnostics": review["warnings"],
    }
