
"""Decode typed, versioned Catalogue input before resolving database identities."""

from dataclasses import dataclass
import re

from .assets import parse_sequence
from .catalogue import CODE, ValidationError, decimal_bound, domain_code, integer
from .excel_format import Diagnostic, FORMAT_VERSION, TARGET_FORMAT_VERSION
from .ha_client import valid_entity_id

_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_]{0,254}\Z")
_REGISTERS = {"manufacturer", "device_class", "domain", "group_class", "controller"}
_COMPOSITES = {
    "model": ("manufacturer", "model_number"),
    "asset": ("model", "sequence"),
    "attribute": ("device_class", "code"),
    "choice": ("attribute", "code"),
    "definition": ("model", "domain", "suffix"),
    "entity": ("asset", "definition"),
}
_ID_TYPES = {"model", "asset", "group", "entity"}
_LOCAL_TYPES = (_REGISTERS | set(_COMPOSITES) | _ID_TYPES) - {"entity"}
_RELATIONSHIP_EDGES = {"Model Integrations", "Definition Integrations", "Asset Integrations"}
_TRANSITIONS = "Identity Transitions"
_INTENDED = "Intended Integrations"

_RECORDS = {
    "Manufacturers", "Device Classes", "Model Attributes", "Model Attribute Choices", "Models", "Domains",
    "Expected Entity Definitions", "Physical Assets", "Group Classes", "Group Controllers", "Groups",
}
_LIFECYCLE = {"Expected Entity Definitions", "Physical Assets", "Groups"}
_AGGREGATES = {"Model Mask Components", "Asset Sequence Formats", "Model Attribute Values"}
_REFERENCE_FIELDS = {
    "Manufacturer": "manufacturer", "Device Class": "device_class", "Domain": "domain",
    "Group Class": "group_class", "Controller": "controller", "Model": "model",
    "Attribute": "attribute", "Group": "group",
}
_CONTEXT = {"Generated Identifier", "Status", "Group Identifier", "Expected Entity ID"}
_OPTIONAL = {
    "Description", "Numeric Unit", "Numeric Min", "Numeric Max", "Suffix", "Serial Number", "Location", "Notes",
    "Minimum Integer Width", "Boolean True Code", "Boolean False Code",
}
_CLEARABLE = _OPTIONAL - {"Minimum Integer Width", "Boolean True Code", "Boolean False Code"}
_CLEARABLE.add("Value")
_ENUMS = {
    "Value Type": {"text", "number", "boolean", "choice"},
    "Classification": {"identifying", "descriptive"},
    "Required": {"Yes", "No"},
    "Component Kind": {"device_class_code", "manufacturer_code", "model_number", "attribute"},
    "Separator": {"None", "Underscore"},
    "Separator Before": {"None", "Underscore"},
    "Member Type": {"Entity", "Group"},
}


@dataclass(frozen=True)
class Reference:
    kind: str
    source: str
    target: str | int | tuple


@dataclass(frozen=True)
class Command:
    worksheet: str
    row: int
    operation: str
    identity: str | None
    local_key: str | None
    fields: dict
    clear: frozenset[str]


class _ReferenceSyntax(ValueError):
    pass


def _strict_code(value, kind):
    if kind == "domain":
        return domain_code(value)
    if CODE.fullmatch(value):
        return value
    raise _ReferenceSyntax


def _reference_atom(kind, token, target_version):
    if kind == "code":
        return _strict_code(token, kind)
    if kind == "model_number":
        return integer(token, "Model Number")
    if kind == "sequence":
        return parse_sequence(token)
    if kind == "suffix":
        return "" if token == "~" else domain_code(token)
    if target_version and kind in _LOCAL_TYPES | {"entity", "integration"}:
        if token.startswith("uuid:") and _UUID.fullmatch(token[5:]):
            return Reference(kind, "uuid", token[5:])
    if token.startswith("@") and (kind in _LOCAL_TYPES or target_version and kind == "integration") and _KEY.fullmatch(token[1:]):
        return Reference(kind, "local", token[1:])
    if token.startswith("code:") and (kind in _REGISTERS or target_version and kind == "integration"):
        if kind == "integration" and not re.fullmatch("[a-z0-9]{1,64}", token[5:]):
            raise _ReferenceSyntax
        return Reference(kind, "code", _strict_code(token[5:], kind))
    if token.startswith("id:") and kind in _ID_TYPES:
        identifier = token[3:]
        if kind == "entity" and valid_entity_id(identifier) or kind != "entity" and _IDENTIFIER.fullmatch(identifier):
            return Reference(kind, "id", identifier)
    raise _ReferenceSyntax


def _reference_at(source, start, kind, target_version):
    end = start
    while end < len(source) and source[end] not in "(),":
        end += 1
    atom = source[start:end]
    if end == len(source) or source[end] != "(":
        return _reference_atom(kind, atom, target_version), end
    if kind not in _COMPOSITES or atom != kind:
        raise _ReferenceSyntax
    operands = []
    for position, target in enumerate(_COMPOSITES[kind]):
        value, end = _reference_at(source, end + 1, target, target_version)
        end_token = "," if position < len(_COMPOSITES[kind]) - 1 else ")"
        if target_version and kind == "entity" and end_token == ")" and source[end:end + 1] == ",":
            operands.append(value)
            value, end = _reference_at(source, end + 1, "integration", target_version)
        if end >= len(source) or source[end] != end_token:
            raise _ReferenceSyntax
        operands.append(value)
    return Reference(kind, "composite", tuple(operands)), end + 1


def parse_reference(kind, value, *, version=FORMAT_VERSION):
    try:
        if not value or re.search(r"\s", value):
            raise _ReferenceSyntax
        reference, end = _reference_at(value, 0, kind, version == TARGET_FORMAT_VERSION)
        if end != len(value):
            raise _ReferenceSyntax
        return reference
    except (_ReferenceSyntax, ValidationError):
        raise ValidationError("Enter a reference of the required type.") from None


def _optional_on_create(row, field):
    return (
        field in _OPTIONAL
        or (row.worksheet == "Physical Assets" and field in {"Sequence", "Display Name"})
        or (row.worksheet == "Model Mask Components" and field == "Attribute"
            and row.values.get("Component Kind") != "attribute")
    )


def _field_value(row, field, value, version):
    if version == TARGET_FORMAT_VERSION:
        if field in {"Definition", "Asset", "Intended Integration", "Target Integration"}:
            kind = {"Definition": "definition", "Asset": "asset"}.get(field, "integration")
            return parse_reference(kind, value, version=version)
        if field == "Expected Entity UUID" and not _UUID.fullmatch(value):
            raise ValidationError("Use the existing Expected Entity's lowercase UUID.")
        if field == "Concurrent Integrations" and value not in {"Yes", "No"}:
            raise ValidationError("Use Yes or No for concurrency.")
        if field == "Reason" and not value.strip():
            raise ValidationError("Supply a reason for retaining the identity.")
        if field == "HA Integration Domain":
            return domain_code(value)
        if field == "Code" and row.worksheet == _INTENDED and not re.fullmatch("[a-z0-9]{1,64}", value):
            raise ValidationError("Use 1–64 lowercase letters or digits for the intended Integration code.")
    if field in _REFERENCE_FIELDS:
        return parse_reference(_REFERENCE_FIELDS[field], value, version=version)
    if field == "Member":
        return parse_reference({"Entity": "entity", "Group": "group"}[row.values["Member Type"]], value, version=version)
    if field == "Code":
        return _strict_code(value, "domain" if row.worksheet == "Domains" else "code")
    if field == "Sequence":
        return parse_sequence(value)
    if field in {"Model Number", "Model Number Min", "Model Number Max"}:
        return integer(value, field)
    if field in {"Position", "Display Order", "Minimum Width", "Minimum Integer Width"}:
        if not re.fullmatch("[0-9]+", value):
            raise ValidationError("Enter an unsigned whole number.")
        return integer(value, field, 0 if field in {"Position", "Display Order"} else 1)
    if field in {"Numeric Min", "Numeric Max"}:
        return decimal_bound(value, field)
    if field in _ENUMS and value not in _ENUMS[field]:
        raise ValidationError("Use a value from the supported options.")
    if field == "Suffix":
        return domain_code(value)
    return value


def _identity_field(name):
    return {
        "Model Attribute Values": "Model UUID",
        "Asset Sequence Formats": "Device Class UUID",
        "Model Mask Components": "Mask UUID",
    }.get(name, "UUID")


def parse_commands(rows, *, version=FORMAT_VERSION):
    commands, diagnostics = [], []
    target_version = version == TARGET_FORMAT_VERSION
    for row in rows:
        count = len(diagnostics)

        def error(field, code, reason):
            diagnostics.append(Diagnostic(code, reason, row.worksheet, row.row, field))

        operation = row.values["Operation"]
        relationship = target_version and row.worksheet in _RELATIONSHIP_EDGES
        transition = target_version and row.worksheet == _TRANSITIONS
        operations = {"Add", "Remove"} if relationship or row.worksheet == "Group Memberships" else {"Create", "Update"}
        if transition:
            operations = {"Retain"}
        if row.worksheet in _LIFECYCLE or target_version and row.worksheet == _INTENDED:
            operations.update(("Retire", "Reactivate"))
        if operation not in operations:
            error("Operation", "operation.invalid", "Choose an operation supported on this worksheet.")
            continue

        id_field = _identity_field(row.worksheet)
        identity, key = row.values.get(id_field), row.values.get("Workbook Reference")
        identity_optional = (
            row.worksheet == "Model Attribute Values" and operation == "Create"
            and (row.values["Model"] or "").startswith("@")
        )
        identity_forbidden = (
            operation == "Add" or operation == "Create"
            and row.worksheet != "Model Attribute Values" or identity_optional
        )
        if identity_forbidden and identity:
            error(id_field, "identity.create", "This operation requires an empty UUID.")
        if not (identity_forbidden or relationship or transition) and (not identity or not _UUID.fullmatch(identity)):
            error(id_field, "identity.uuid", "Enter the existing record's lowercase UUID.")
        record = row.worksheet in _RECORDS or target_version and row.worksheet == _INTENDED
        if key and (not record or operation != "Create" or not _KEY.fullmatch(key)):
            error("Workbook Reference", "identity.local", "Use a valid workbook reference only when creating a record.")

        clear, fields = set(), {}
        for field, raw in row.values.items():
            if field in _CONTEXT or field in {id_field, "Operation", "Workbook Reference"} or (
                target_version and field == "Intent Status"
            ):
                continue
            if operation in {"Retire", "Reactivate"}:
                if raw is not None:
                    error(field, "operation.lifecycle", "Retire and Reactivate rows accept only an existing UUID.")
                continue
            required = (
                operation in {"Create", "Add", "Remove", "Retain"}
                or row.worksheet in _AGGREGATES and field in {
                    "Model", "Attribute", "Device Class", "Position", "Component Kind", "Separator Before",
                } and not _optional_on_create(row, field)
            )
            if raw is None:
                if required and not _optional_on_create(row, field):
                    error(field, "cell.required", "Enter a value for this operation.")
                continue
            if raw == "#CLEAR":
                can_clear = field in _CLEARABLE or row.worksheet == "Physical Assets" and field == "Display Name"
                if operation != "Update" or not can_clear:
                    error(field, "cell.clear", "This field cannot be cleared for the selected operation.")
                else:
                    clear.add(field)
                continue
            if raw.startswith("#") and not raw.startswith("##"):
                error(field, "cell.escape", "Begin a literal leading hash with two hash characters.")
                continue
            value = raw[1:] if raw.startswith("##") else raw
            if field == "Member" and row.values.get("Member Type") not in _ENUMS["Member Type"]:
                continue
            try:
                fields[field] = _field_value(row, field, value, version)
            except (_ReferenceSyntax, ValidationError):
                error(field, "cell.value", "Enter a valid value for this field.")
        if len(diagnostics) == count:
            commands.append(Command(row.worksheet, row.row, operation, identity, key, fields, frozenset(clear)))
    return commands, diagnostics
