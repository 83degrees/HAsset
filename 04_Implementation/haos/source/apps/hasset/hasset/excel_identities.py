
"""Bind Catalogue references to baseline and preview-scoped identities."""

from collections import defaultdict
from dataclasses import dataclass, replace
from uuid import UUID, uuid5

from .excel_commands import Reference
from .excel_format import Diagnostic

_KINDS = {
    "Manufacturers": "manufacturer", "Device Classes": "device_class", "Model Attributes": "attribute",
    "Model Attribute Choices": "choice", "Models": "model", "Domains": "domain",
    "Expected Entity Definitions": "definition", "Physical Assets": "asset",
    "Group Classes": "group_class", "Group Controllers": "controller", "Groups": "group",
    "Group Memberships": "membership", "Intended Integrations": "integration",
}
_TABLES = {
    "manufacturer": "manufacturers", "device_class": "device_classes", "attribute": "device_class_attribute_definitions",
    "choice": "device_class_attribute_choices", "model": "models", "domain": "domains",
    "definition": "expected_entity_definitions", "asset": "physical_assets", "group_class": "group_classes",
    "controller": "controllers", "group": "groups", "entity": "expected_entities", "membership": "group_memberships",
    "integration": "staged_integrations",
}
_IDENTIFIERS = {
    "model": "generated_identifier", "asset": "generated_identifier", "group": "group_identifier",
    "entity": "expected_entity_id",
}
_COMPOSITE_KEYS = {
    "model": ("manufacturer_id", "model_number"), "asset": ("model_id", "sequence"),
    "attribute": ("device_class_id", "code"), "choice": ("attribute_definition_id", "code"),
    "definition": ("model_id", "domain_id", "suffix"),
}
_ID_FIELDS = {
    "Model Attribute Values": ("Model UUID", "Model", "model"),
    "Asset Sequence Formats": ("Device Class UUID", "Device Class", "device_class"),
    "Model Mask Components": ("Mask UUID", "Device Class", "device_class"),
}
_CODE_REGISTERS = {"manufacturer", "device_class", "domain", "group_class", "controller", "integration"}


@dataclass(frozen=True)
class EntityTarget:
    asset_id: str
    definition_id: str
    integration_id: str | None = None


class UnresolvedReference(ValueError):
    pass


class IdentityResolver:
    def __init__(self, db, commands, stage_id):
        self.db = db
        self.stage_id = UUID(stage_id)
        self.local = defaultdict(list)
        self.codes = defaultdict(list)
        self.predicates = {}
        for command in commands:
            if command.operation != "Create" or command.worksheet not in _KINDS:
                continue
            kind = _KINDS[command.worksheet]
            new_id = self.candidate_identity(command)
            if command.local_key is not None:
                self.local[kind, command.local_key].append((command, new_id))
            if kind in _CODE_REGISTERS:
                self.codes[kind, command.fields["Code"]].append((command, new_id))

    def derived_identity(self, kind, *parts):
        return str(uuid5(self.stage_id, ":".join((kind, *parts))))

    def candidate_identity(self, command):
        return self.derived_identity("row", command.worksheet, str(command.row))

    def _lookup(self, kind, columns, values):
        key = (kind, columns, values)
        if key not in self.predicates:
            clause = " AND ".join(f"{column} IS ?" for column in columns)
            # Table and column names come solely from the fixed workbook mapping.
            table = _TABLES[kind]
            row = self.db.execute(f"SELECT * FROM {table} WHERE {clause}", values).fetchone()
            self.predicates[key] = dict(row) if row is not None else None
        return self.predicates[key]

    def read_set(self):
        return [
            (kind, columns, values, self.predicates[kind, columns, values])
            for kind, columns, values in sorted(self.predicates, key=repr)
        ]

    def resolve(self, reference, *, existing_only=False):
        kind, source, target = reference.kind, reference.source, reference.target
        if source == "local":
            local = self.local[kind, target]
            if not existing_only and len(local) == 1:
                return local[0][1]
            raise UnresolvedReference
        if source == "code":
            row = self._lookup(kind, ("code",), (target,))
            if row:
                return row["id"]
            candidates = self.codes[kind, target]
            if not existing_only and len(candidates) == 1:
                return candidates[0][1]
            raise UnresolvedReference
        if source == "uuid":
            row = self._lookup(kind, ("id",), (target,))
        elif source == "id":
            row = self._lookup(kind, (_IDENTIFIERS[kind],), (target,))
        elif kind == "entity":
            return EntityTarget(*(self.resolve(item, existing_only=existing_only) for item in target))
        else:
            positions = tuple(self.resolve(item, existing_only=True) if isinstance(item, Reference) else item
                              for item in target)
            row = self._lookup(kind, _COMPOSITE_KEYS[kind], positions)
        if row:
            return row["id"]
        raise UnresolvedReference

    def bind(self, commands):
        findings, result = [], []
        duplicates = defaultdict(list)

        def report(command, field, code, reason):
            findings.append(Diagnostic(code, reason, command.worksheet, command.row, field))

        for values in self.local.values():
            if len(values) > 1:
                for command, _ in values:
                    report(command, "Workbook Reference", "identity.duplicate_key", "Workbook References must be unique within a record type.")
        for (kind, code), values in self.codes.items():
            if not values:
                continue
            if len(values) > 1:
                for command, _ in values:
                    report(command, "Code", "identity.duplicate_code", "More than one Create row specifies this code.")
            if self._lookup(kind, ("code",), (code,)):
                for command, _ in values:
                    report(command, "Code", "identity.existing_code", "This code already identifies a committed record.")

        for command in commands:
            count = len(findings)
            fields = {}
            for field, value in command.fields.items():
                try:
                    fields[field] = self.resolve(value) if isinstance(value, Reference) else value
                except UnresolvedReference:
                    report(command, field, "reference.unresolved", "This reference does not resolve to a unique record of the required type.")
            identity = command.identity
            kind = _KINDS.get(command.worksheet)
            if identity and kind:
                if not self._lookup(kind, ("id",), (identity,)):
                    report(command, "UUID", "identity.unknown", "The UUID does not identify a committed record of this type.")
                if command.operation != "Add":
                    duplicates[kind, identity].append(command)
            elif command.operation == "Create" and kind:
                identity = self.candidate_identity(command)
            elif command.worksheet in _ID_FIELDS:
                id_field, owner_field, owner_kind = _ID_FIELDS[command.worksheet]
                if identity and owner_field in fields and command.worksheet != "Model Mask Components":
                    owner = self._lookup(owner_kind, ("id",), (identity,))
                    if not owner or identity != fields[owner_field]:
                        report(command, id_field, "identity.owner", "The UUID and reference must identify the same owner.")
            if len(findings) == count:
                result.append(replace(command, identity=identity, fields=fields))
        for commands in duplicates.values():
            if len(commands) > 1:
                for command in commands:
                    report(command, "UUID", "identity.duplicate", "Use one command per existing record.")
        return result, findings
