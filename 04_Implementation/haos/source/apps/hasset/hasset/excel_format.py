
"""Version 1 of the HAsset Catalogue workbook contract."""

from dataclasses import dataclass

METADATA = "Workbook Information"
DIAGNOSTICS = "Diagnostics"
FORMAT_VERSION = "1"

_RECORD = ("Operation", "UUID", "Workbook Reference")
_CHANGE = ("Operation",)
_REFERENCE = ("Code", "Display Name", "Description")

CATALOGUE_HEADERS = {
    METADATA: ("Key", "Value"),
    "Manufacturers": (*_RECORD, *_REFERENCE, "Model Number Min", "Model Number Max"),
    "Device Classes": (*_RECORD, *_REFERENCE),
    "Model Attributes": (
        *_RECORD, "Device Class", *_REFERENCE, "Value Type", "Required", "Classification",
        "Display Order", "Numeric Unit", "Numeric Min", "Numeric Max",
    ),
    "Model Attribute Choices": (
        *_RECORD, "Attribute", "Code", "Display Label", "Display Order",
    ),
    "Model Mask Components": (
        *_CHANGE, "Device Class", "Mask UUID", "Position", "Component Kind", "Attribute",
        "Separator Before", "Minimum Integer Width", "Boolean True Code", "Boolean False Code",
    ),
    "Asset Sequence Formats": (
        *_CHANGE, "Device Class UUID", "Device Class", "Separator", "Minimum Width",
    ),
    "Models": (
        *_RECORD, "Manufacturer", "Device Class", "Model Number", "Display Name",
        "Description", "Generated Identifier",
    ),
    "Model Attribute Values": (*_CHANGE, "Model UUID", "Model", "Attribute", "Value"),
    "Domains": (*_RECORD, *_REFERENCE),
    "Expected Entity Definitions": (
        *_RECORD, "Model", "Domain", "Suffix", "Name", "Description", "Status",
    ),
    "Physical Assets": (
        *_RECORD, "Model", "Sequence", "Display Name", "Serial Number", "Location", "Notes",
        "Generated Identifier", "Status",
    ),
    "Group Classes": (*_RECORD, *_REFERENCE),
    "Group Controllers": (*_RECORD, *_REFERENCE),
    "Groups": (
        *_RECORD, "Group Class", "Controller", "Domain", "Technical ID", "Display Name",
        "Description", "Group Identifier", "Expected Entity ID", "Status",
    ),
    "Group Memberships": (*_CHANGE, "UUID", "Group", "Member Type", "Member"),
}

DIAGNOSTIC_HEADERS = ("Worksheet", "Row", "Field", "Severity", "Code", "Reason")


@dataclass(frozen=True)
class Diagnostic:
    code: str
    reason: str
    worksheet: str = ""
    row: int | None = None
    field: str = ""
    severity: str = "Error"

    def cells(self):
        return (
            self.worksheet, str(self.row) if self.row is not None else None,
            self.field, self.severity, self.code, self.reason,
        )


@dataclass(frozen=True)
class CatalogueRow:
    worksheet: str
    row: int
    values: dict[str, str | None]


class WorkbookError(ValueError):
    """A workbook diagnostic whose message does not disclose source values."""

    def __init__(self, code, reason):
        self.diagnostic = Diagnostic(code, reason)
        super().__init__(reason)


def metadata_rows(purpose):
    return (("Format Version", FORMAT_VERSION), ("Purpose", purpose))


def encode_field(value):
    if value is not None and value.startswith("#"):
        return "#" + value
    return value
