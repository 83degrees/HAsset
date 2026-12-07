"""Models, typed values and device-class identifier masks."""

from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .asset_impact import finish_asset_impact, plan_assets, snapshot_digest as _snapshot_digest, stage_assets
from .catalogue_audit import model_created, model_identifier
from .catalogue import Catalogue, ValidationError, decimal_bound, integer, text, translated
from .database import DATABASE_PATH, connect, read_snapshot

IDENTIFYING_TEXT = re.compile(r"[a-z0-9]{1,64}")
FINAL_IDENTIFIER = re.compile(r"[a-z0-9]+(?:_?[a-z0-9]+)*")
CORE_COMPONENTS = ("device_class_code", "manufacturer_code", "model_number")
PAGE_SIZE = 25


def canonical_decimal(value, field="value"):
    canonical = decimal_bound(str(value) if value is not None else None, field)
    if canonical is None:
        raise ValidationError("Enter a number.", field)
    return canonical


def render_number(value, width=None):
    canonical = str(value) if type(value) is int else canonical_decimal(value)
    negative = canonical.startswith("-")
    magnitude = canonical.lstrip("-")
    whole, dot, fraction = magnitude.partition(".")
    whole = whole.zfill(width or 0)
    return ("n" if negative else "") + whole + ("d" + fraction if dot else "")


class ModelCatalogue:
    def __init__(self, path: Path = DATABASE_PATH):
        self.path = path

    def options(self):
        with connect(self.path) as db:
            return {
                "manufacturers": db.execute(
                    "SELECT * FROM manufacturers ORDER BY casefold(display_name),id"
                ).fetchall(),
                "device_classes": db.execute(
                    "SELECT * FROM device_classes ORDER BY casefold(display_name),id"
                ).fetchall(),
            }

    def definitions(self, db, device_class_id):
        rows = db.execute(
            "SELECT * FROM device_class_attribute_definitions WHERE device_class_id=? ORDER BY display_order,id",
            (device_class_id,),
        ).fetchall()
        choices = db.execute(
            "SELECT c.* FROM device_class_attribute_choices c JOIN device_class_attribute_definitions d ON d.id=c.attribute_definition_id WHERE d.device_class_id=? ORDER BY c.display_order,c.id",
            (device_class_id,),
        ).fetchall()
        by_definition = {}
        for choice in choices:
            by_definition.setdefault(choice["attribute_definition_id"], []).append(choice)
        return rows, by_definition

    def form_schema(self, device_class_id):
        with connect(self.path) as db:
            definitions, choices = self.definitions(db, device_class_id)
            mask_ids = {
                row[0]
                for row in db.execute(
                    "SELECT c.attribute_definition_id FROM device_class_model_masks m JOIN device_class_model_mask_components c ON c.mask_id=m.id WHERE m.device_class_id=? AND c.component_kind='attribute'",
                    (device_class_id,),
                )
            }
            return definitions, choices, mask_ids

    def mask(self, device_class_id):
        with connect(self.path) as db:
            header = db.execute(
                "SELECT * FROM device_class_model_masks WHERE device_class_id=?",
                (device_class_id,),
            ).fetchone()
            components = (
                db.execute(
                    "SELECT c.*,d.display_name,d.value_type FROM device_class_model_mask_components c LEFT JOIN device_class_attribute_definitions d ON d.id=c.attribute_definition_id WHERE c.mask_id=? ORDER BY c.position",
                    (header["id"],),
                ).fetchall()
                if header
                else []
            )
            return header, components

    def _validate_mask(self, db, device_class_id, raw_components):
        definitions, _ = self.definitions(db, device_class_id)
        definitions = {row["id"]: row for row in definitions}
        components = []
        seen_core, seen_attributes = set(), set()
        for position, raw in enumerate(raw_components):
            kind = raw.get("component_kind")
            if kind not in (*CORE_COMPONENTS, "attribute"):
                raise ValidationError("Choose a valid mask component.", "components")
            separator = raw.get("separator_before", "")
            if separator not in ("", "_") or (position == 0 and separator):
                raise ValidationError("Choose an empty or underscore separator.", "components")
            attribute_id = raw.get("attribute_definition_id") or None
            width = raw.get("minimum_integer_width")
            width = integer(width, "components", 1) if str(width or "").strip() else None
            true_code = (raw.get("boolean_true_code") or "").strip() or None
            false_code = (raw.get("boolean_false_code") or "").strip() or None
            if kind in CORE_COMPONENTS:
                if kind in seen_core:
                    raise ValidationError("Each mandatory component appears exactly once.", "components")
                seen_core.add(kind)
                if kind != "model_number" and width is not None:
                    raise ValidationError("Width is available only for numeric components.", "components")
                if width is not None and width > 19:
                    raise ValidationError("Model-number width must be 1 through 19.", "components")
                if attribute_id or true_code or false_code:
                    raise ValidationError("Remove attribute formatting from mandatory components.", "components")
                attribute_id = true_code = false_code = None
            else:
                definition = definitions.get(attribute_id)
                if not definition or definition["classification"] != "identifying":
                    raise ValidationError("Choose an identifying attribute from this device class.", "components")
                if attribute_id in seen_attributes:
                    raise ValidationError("An attribute may appear only once.", "components")
                seen_attributes.add(attribute_id)
                value_type = definition["value_type"]
                if value_type != "number" and width is not None:
                    raise ValidationError("Width is available only for numeric components.", "components")
                if value_type == "number" and width is not None and width > 18:
                    raise ValidationError("Attribute width must be 1 through 18.", "components")
                if value_type == "boolean":
                    if not true_code or not false_code or true_code == false_code:
                        raise ValidationError("Enter distinct true and false codes.", "components")
                    if not IDENTIFYING_TEXT.fullmatch(true_code) or not IDENTIFYING_TEXT.fullmatch(false_code):
                        raise ValidationError("Boolean codes use lowercase letters and numbers.", "components")
                else:
                    if true_code or false_code:
                        raise ValidationError("Boolean codes apply only to Boolean attributes.", "components")
                    true_code = false_code = None
            components.append(
                {
                    "position": position,
                    "component_kind": kind,
                    "attribute_definition_id": attribute_id,
                    "separator_before": separator,
                    "minimum_integer_width": width,
                    "boolean_true_code": true_code,
                    "boolean_false_code": false_code,
                }
            )
        if seen_core != set(CORE_COMPONENTS):
            raise ValidationError("Include device class, manufacturer and model number exactly once.", "components")
        return components

    def save_mask(self, device_class_id, raw_components, revision=None):
        try:
            with connect(self.path, write=True) as db:
                if not db.execute("SELECT 1 FROM device_classes WHERE id=?", (device_class_id,)).fetchone():
                    raise ValidationError("The device class no longer exists.")
                components = self._validate_mask(db, device_class_id, raw_components)
                if db.execute("SELECT 1 FROM models WHERE device_class_id=?", (device_class_id,)).fetchone():
                    raise ValidationError("Preview and confirm this mask change because models already use the class.")
                return self._replace_mask(db, device_class_id, components, revision)
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def sample_mask(self, device_class_id, raw_components):
        """Render only fabricated component values in the mask editor."""
        with connect(self.path) as db:
            components = self._validate_mask(db, device_class_id, raw_components)
            definitions, _ = self.definitions(db, device_class_id)
            value_types = {row["id"]: row["value_type"] for row in definitions}
            parts = []
            for component in components:
                kind = component["component_kind"]
                width = component["minimum_integer_width"]
                if kind == "model_number":
                    value = render_number(-12, width)
                elif kind == "device_class_code":
                    value = "class"
                elif kind == "manufacturer_code":
                    value = "maker"
                else:
                    value_type = value_types[component["attribute_definition_id"]]
                    value = {
                        "text": "sample", "number": render_number("-12.5", width),
                        "boolean": component["boolean_false_code"], "choice": "choice",
                    }[value_type]
                parts.append(component["separator_before"] + value)
            result = "".join(parts)
            if len(result) > 255 or not FINAL_IDENTIFIER.fullmatch(result):
                raise ValidationError("The mask sample does not produce a valid identifier.", "components")
            return result

    def _replace_mask(self, db, device_class_id, components, revision=None, *, new_id=None):
        mask = db.execute(
            "SELECT * FROM device_class_model_masks WHERE device_class_id=?", (device_class_id,)
        ).fetchone()
        if mask:
            if integer(revision, "revision", 1) != mask["revision"]:
                raise ValidationError("This mask changed in another session. Reload it before saving.")
            db.execute("DELETE FROM device_class_model_mask_components WHERE mask_id=?", (mask["id"],))
            db.execute("UPDATE device_class_model_masks SET revision=revision+1 WHERE id=?", (mask["id"],))
            mask_id = mask["id"]
        else:
            mask_id = new_id or str(uuid4())
            db.execute("INSERT INTO device_class_model_masks(id,device_class_id) VALUES (?,?)", (mask_id, device_class_id))
        for component in components:
            db.execute(
                "INSERT INTO device_class_model_mask_components(id,mask_id,position,component_kind,attribute_definition_id,separator_before,minimum_integer_width,boolean_true_code,boolean_false_code) VALUES (?,?,?,?,?,?,?,?,?)",
                (str(uuid4()), mask_id, component["position"], component["component_kind"], component["attribute_definition_id"], component["separator_before"], component["minimum_integer_width"], component["boolean_true_code"], component["boolean_false_code"]),
            )
        return mask_id

    def _value_map(self, db, model_id):
        return {
            row["attribute_definition_id"]: row
            for row in db.execute("SELECT * FROM model_attribute_values WHERE model_id=?", (model_id,))
        }

    def _normalise_values(self, definitions, choices, mask_ids, supplied):
        normalised = {}
        for definition in definitions:
            key = definition["id"]
            raw = supplied.get(key)
            required = bool(definition["is_required"] or key in mask_ids)
            if definition["value_type"] == "boolean":
                present = raw not in (None, "")
            else:
                present = bool(str(raw if raw is not None else "").strip())
            if not present:
                if required:
                    raise ValidationError("Enter a value required by the definition or mask.", f"value_{key}")
                continue
            value_type = definition["value_type"]
            if value_type == "text":
                value = str(raw).strip()
                if len(value) > 255:
                    raise ValidationError("Use at most 255 characters.", f"value_{key}")
                if definition["classification"] == "identifying" and not IDENTIFYING_TEXT.fullmatch(value):
                    raise ValidationError("Identifying text uses up to 64 lowercase letters and numbers.", f"value_{key}")
                normalised[key] = ("text_value", value)
            elif value_type == "number":
                value = canonical_decimal(raw, f"value_{key}")
                if definition["numeric_min"] is not None and Decimal(value) < Decimal(definition["numeric_min"]):
                    raise ValidationError("Enter a value at or above the configured minimum.", f"value_{key}")
                if definition["numeric_max"] is not None and Decimal(value) > Decimal(definition["numeric_max"]):
                    raise ValidationError("Enter a value at or below the configured maximum.", f"value_{key}")
                normalised[key] = ("number_value", value)
            elif value_type == "boolean":
                if str(raw) not in ("0", "1"):
                    raise ValidationError("Choose true or false.", f"value_{key}")
                normalised[key] = ("boolean_value", int(raw))
            else:
                allowed = {row["id"] for row in choices.get(key, [])}
                if raw not in allowed:
                    raise ValidationError("Choose a current value.", f"value_{key}")
                normalised[key] = ("choice_id", raw)
        return normalised

    def _identifier(self, db, manufacturer_id, device_class_id, model_number, values, *, reference=None):
        manufacturer = db.execute("SELECT * FROM manufacturers WHERE id=?", (manufacturer_id,)).fetchone()
        device_class = db.execute("SELECT * FROM device_classes WHERE id=?", (device_class_id,)).fetchone()
        if not manufacturer or not device_class:
            raise ValidationError("Choose a current manufacturer and device class.")
        kind, record = reference or (None, None)
        if kind == "manufacturers":
            manufacturer = record
        elif kind == "device_classes":
            device_class = record
        if not manufacturer["model_number_min"] <= model_number <= manufacturer["model_number_max"]:
            raise ValidationError("The model number is outside the manufacturer's range.", "model_number")
        components = db.execute(
            "SELECT c.*,d.value_type FROM device_class_model_masks m JOIN device_class_model_mask_components c ON c.mask_id=m.id LEFT JOIN device_class_attribute_definitions d ON d.id=c.attribute_definition_id WHERE m.device_class_id=? ORDER BY c.position",
            (device_class_id,),
        ).fetchall()
        if len([row for row in components if row["component_kind"] in CORE_COMPONENTS]) != 3:
            raise ValidationError("Configure a complete device-class mask before creating models.", "device_class_id")
        return self._render_identifier(
            db, manufacturer, device_class, model_number, values, components,
            candidate_choice=record if kind == "choice" else None,
        )

    def _render_identifier(self, db, manufacturer, device_class, model_number, values, components,
                           *, candidate_choice=None):
        rendered = []
        for component in components:
            kind = component["component_kind"]
            if kind == "device_class_code":
                value = device_class["code"]
            elif kind == "manufacturer_code":
                value = manufacturer["code"]
            elif kind == "model_number":
                value = render_number(model_number, component["minimum_integer_width"])
            else:
                stored = values.get(component["attribute_definition_id"])
                if not stored:
                    raise ValidationError("A mask-selected value is missing.", f"value_{component['attribute_definition_id']}")
                column, raw = stored
                value_type = component.get("value_type") if isinstance(component, dict) else component["value_type"]
                if not value_type:
                    value_type = db.execute("SELECT value_type FROM device_class_attribute_definitions WHERE id=?", (component["attribute_definition_id"],)).fetchone()[0]
                if value_type == "number":
                    value = render_number(raw, component["minimum_integer_width"])
                elif value_type == "boolean":
                    value = component["boolean_true_code"] if raw else component["boolean_false_code"]
                elif value_type == "choice":
                    choice = candidate_choice if candidate_choice and candidate_choice["id"] == raw else db.execute(
                        "SELECT code FROM device_class_attribute_choices WHERE id=?", (raw,),
                    ).fetchone()
                    if not choice:
                        raise ValidationError("A mask-selected choice no longer exists.")
                    value = choice["code"]
                else:
                    value = raw
            rendered.append(component["separator_before"] + value)
        identifier = "".join(rendered)
        if len(identifier) > 255 or not FINAL_IDENTIFIER.fullmatch(identifier):
            raise ValidationError("The configured mask does not produce a valid identifier.")
        return identifier

    def _mask_mapping(self, db, device_class_id, components):
        device_class = db.execute("SELECT * FROM device_classes WHERE id=?", (device_class_id,)).fetchone()
        rows = db.execute(
            "SELECT m.*,mf.code manufacturer_code,mf.model_number_min,mf.model_number_max FROM models m JOIN manufacturers mf ON mf.id=m.manufacturer_id WHERE m.device_class_id=? ORDER BY m.id",
            (device_class_id,),
        ).fetchall()
        mapping = []
        for model in rows:
            manufacturer = {"code": model["manufacturer_code"], "model_number_min": model["model_number_min"], "model_number_max": model["model_number_max"]}
            values = self._value_map(db, model["id"])
            compact = {}
            for definition_id, row in values.items():
                for column in ("text_value", "number_value", "boolean_value", "choice_id"):
                    if row[column] is not None:
                        compact[definition_id] = (column, row[column])
                        break
            proposed = self._render_identifier(db, manufacturer, device_class, model["model_number"], compact, components)
            mapping.append({"id": model["id"], "name": model["display_name"], "old": model["generated_identifier"], "new": proposed})
        self._check_mapping_collisions(db, mapping)
        return mapping

    def _check_mapping_collisions(self, db, mapping):
        affected_ids = {row["id"] for row in mapping}
        proposed = {}
        for row in mapping:
            proposed.setdefault(row["new"], []).append(row["name"])
        collisions = []
        for identifier, names in proposed.items():
            other = db.execute(
                "SELECT id,display_name FROM models WHERE generated_identifier=?", (identifier,)
            ).fetchone()
            if other and other["id"] not in affected_ids:
                names = [*names, other["display_name"]]
            if len(names) > 1:
                collisions.append(f"{identifier} is shared by {', '.join(names)}.")
        if collisions:
            raise ValidationError("Resolve these model identifier collisions before saving. " + " ".join(collisions))

    def preview_mask(self, device_class_id, raw_components, revision=None, *, db=None):
        with read_snapshot(self.path, db=db) as db:
            components = self._validate_mask(db, device_class_id, raw_components)
            mask = db.execute("SELECT * FROM device_class_model_masks WHERE device_class_id=?", (device_class_id,)).fetchone()
            if mask and integer(revision, "revision", 1) != mask["revision"]:
                raise ValidationError("This mask changed in another session. Reload it before saving.")
            mapping = self._mask_mapping(db, device_class_id, components)
            command = {"device_class_id": device_class_id, "revision": revision, "components": components, "dependencies": self._mask_dependencies(db, device_class_id, components)}
            assets = plan_assets(db, mapping)
            return {"command": command, "changes": mapping, "asset_changes": assets["changes"], "entity_plan": assets.get("entities"),
                    "digest": _snapshot_digest(command, [mapping, assets])}

    def _mask_dependencies(self, db, device_class_id, components):
        attribute_ids = sorted(component["attribute_definition_id"] for component in components if component["attribute_definition_id"])
        result = {
            "device_class": tuple(db.execute("SELECT id,revision FROM device_classes WHERE id=?", (device_class_id,)).fetchone()),
            "models": [tuple(row) for row in db.execute("SELECT id,revision,manufacturer_id FROM models WHERE device_class_id=? ORDER BY id", (device_class_id,))],
            "manufacturers": [tuple(row) for row in db.execute("SELECT DISTINCT mf.id,mf.revision FROM manufacturers mf JOIN models m ON m.manufacturer_id=mf.id WHERE m.device_class_id=? ORDER BY mf.id", (device_class_id,))],
            "definitions": [],
            "choices": [],
        }
        if attribute_ids:
            placeholders = ",".join("?" for _ in attribute_ids)
            result["definitions"] = [tuple(row) for row in db.execute(f"SELECT id,revision FROM device_class_attribute_definitions WHERE id IN ({placeholders}) ORDER BY id", attribute_ids)]
            result["choices"] = [tuple(row) for row in db.execute(f"SELECT id,revision FROM device_class_attribute_choices WHERE attribute_definition_id IN ({placeholders}) ORDER BY id", attribute_ids)]
        return result

    def commit_mask_preview(self, preview, *, db=None, new_id=None, entity_id_for=None):
        command = preview["command"]
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                components = self._validate_mask(db, command["device_class_id"], command["components"])
                mask = db.execute("SELECT * FROM device_class_model_masks WHERE device_class_id=?", (command["device_class_id"],)).fetchone()
                if mask and mask["revision"] != integer(command.get("revision"), "revision", 1):
                    raise ValidationError("The mask preview is stale. Review a refreshed preview.")
                mapping = self._mask_mapping(db, command["device_class_id"], components)
                assets = plan_assets(db, mapping)
                rebuilt = {"device_class_id": command["device_class_id"], "revision": command.get("revision"), "components": components, "dependencies": self._mask_dependencies(db, command["device_class_id"], components)}
                if _snapshot_digest(rebuilt, [mapping, assets]) != preview.get("digest"):
                    raise ValidationError("The mask preview is stale. Review a refreshed preview.")
                self._stage_model_identifiers(db, mapping)
                stage_assets(db, assets)
                self._replace_mask(db, command["device_class_id"], components, command.get("revision"), new_id=new_id)
                changed = self._rekey(db, mapping)
                preview["observation_evidence"] = (assets.get("entities") or {}).get("groups", {}).get("observation_evidence")
                finish_asset_impact(db, assets, entity_id_for=entity_id_for)
                return changed
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def _stage_model_identifiers(self, db, mapping):
        transaction_id = uuid4().hex
        for row in mapping:
            if row["old"] != row["new"]:
                db.execute(
                    "UPDATE models SET generated_identifier=? WHERE id=?",
                    (f"__hasset_rekey__model_{transaction_id}_{row['id']}", row["id"]),
                )

    def _rekey(self, db, mapping):
        changed = [row for row in mapping if row["old"] != row["new"]]
        now = datetime.now(UTC).isoformat()
        for row in changed:
            db.execute("UPDATE models SET generated_identifier=?,revision=revision+1 WHERE id=?", (row["new"], row["id"]))
            model_identifier(db, str(uuid4()), row["id"], row["old"], now)
        return len(changed)

    def _reference_plan(self, db, command):
        kind, owner, record_id = (command[key] for key in ("kind", "owner", "id"))
        catalogue = Catalogue(self.path)
        if kind == "choice":
            rows = db.execute(
                """SELECT DISTINCT m.* FROM models m
                   JOIN model_attribute_values v ON v.model_id=m.id
                   JOIN device_class_model_masks k ON k.device_class_id=m.device_class_id
                   JOIN device_class_model_mask_components c ON c.mask_id=k.id
                   AND c.attribute_definition_id=v.attribute_definition_id
                   WHERE v.choice_id=? ORDER BY m.id""", (record_id,),
            ).fetchall()
            proposed_reference = catalogue._save_choice(
                owner, command["values"], record_id, impact_db=db, preview=True,
            )
        elif kind == "definition":
            rows = db.execute("SELECT * FROM models WHERE device_class_id=? ORDER BY id", (owner,)).fetchall()
            proposed_reference = catalogue._save_definition(
                owner, command["values"], record_id, impact_db=db, preview=True,
            )
        elif kind in ("manufacturers", "device_classes"):
            column = {"manufacturers": "manufacturer_id", "device_classes": "device_class_id"}[kind]
            rows = db.execute(f"SELECT * FROM models WHERE {column}=? ORDER BY id", (record_id,)).fetchall()
            proposed_reference = catalogue._save_register(
                kind, command["values"], record_id, impact_db=db, preview=True,
            )
        else:
            raise ValidationError("Unsupported reference change.")
        mapping, dependencies = [], []
        for row in rows:
            values = {
                key: next((column, item[column]) for column in ("text_value", "number_value", "boolean_value", "choice_id") if item[column] is not None)
                for key, item in self._value_map(db, row["id"]).items()
            }
            proposed = self._identifier(
                db, row["manufacturer_id"], row["device_class_id"], row["model_number"],
                values, reference=(kind, proposed_reference),
            )
            mapping.append({"id": row["id"], "name": row["display_name"], "old": row["generated_identifier"], "new": proposed})
            dependencies.append([row["id"], row["revision"], self._dependencies(db, {**dict(row), "attributes": values})])
        self._check_mapping_collisions(db, mapping)
        return {
            "reference": proposed_reference, "changes": mapping,
            "dependencies": dependencies, "assets": plan_assets(db, mapping),
        }

    def preview_reference(self, command, *, db=None):
        with read_snapshot(self.path, db=db) as db:
            result = self._reference_plan(db, command)
        return {"command": command, "changes": result["changes"],
                "asset_changes": result["assets"]["changes"], "entity_plan": result["assets"]["entities"], "digest": _snapshot_digest(command, result)}

    def commit_reference(self, preview, *, db=None, entity_id_for=None):
        command = preview["command"]
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                result = self._reference_plan(db, command)
                if _snapshot_digest(command, result) != preview["digest"]:
                    raise ValidationError("This impact preview is stale. Review it again.")
                self._stage_model_identifiers(db, result["changes"])
                stage_assets(db, result["assets"])
                catalogue = Catalogue(self.path)
                if command["kind"] == "choice":
                    catalogue._save_choice(command["owner"], command["values"], command["id"], impact_db=db)
                elif command["kind"] == "definition":
                    catalogue._save_definition(command["owner"], command["values"], command["id"], impact_db=db)
                else:
                    catalogue._save_register(command["kind"], command["values"], command["id"], impact_db=db)
                changed = self._rekey(db, result["changes"])
                preview["observation_evidence"] = (result["assets"].get("entities") or {}).get("groups", {}).get("observation_evidence")
                finish_asset_impact(db, result["assets"], entity_id_for=entity_id_for)
                return changed
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def _candidate(self, db, values):
        manufacturer_id = values.get("manufacturer_id")
        device_class_id = values.get("device_class_id")
        model_number = integer(values.get("model_number"), "model_number")
        display_name = text(values.get("display_name"), "display_name")
        description = text(values.get("description"), "description", True)
        definitions, choices = self.definitions(db, device_class_id)
        mask_ids = {
            row[0]
            for row in db.execute(
                "SELECT c.attribute_definition_id FROM device_class_model_masks m JOIN device_class_model_mask_components c ON c.mask_id=m.id WHERE m.device_class_id=? AND c.component_kind='attribute'",
                (device_class_id,),
            )
        }
        supplied = values.get("attributes", {})
        if any(key not in {definition["id"] for definition in definitions} for key, value in supplied.items() if value not in (None, "")):
            raise ValidationError("Load the selected class’s fields and submit values for that class.", "device_class_id")
        normalised = self._normalise_values(definitions, choices, mask_ids, supplied)
        identifier = self._identifier(db, manufacturer_id, device_class_id, model_number, normalised)
        return {
            "manufacturer_id": manufacturer_id,
            "device_class_id": device_class_id,
            "model_number": model_number,
            "display_name": display_name,
            "description": description,
            "generated_identifier": identifier,
            "attributes": normalised,
        }

    def editor_identifier(self, values):
        with read_snapshot(self.path) as db:
            candidate = self._candidate(db, dict(values, display_name="Identifier preview", description=""))
        return candidate["generated_identifier"]

    def _dependencies(self, db, candidate):
        dependencies = {
            "manufacturer": tuple(db.execute("SELECT id,revision FROM manufacturers WHERE id=?", (candidate["manufacturer_id"],)).fetchone()),
            "device_class": tuple(db.execute("SELECT id,revision FROM device_classes WHERE id=?", (candidate["device_class_id"],)).fetchone()),
            "mask": None,
            "definitions": [],
            "choices": [],
        }
        mask = db.execute("SELECT id,revision FROM device_class_model_masks WHERE device_class_id=?", (candidate["device_class_id"],)).fetchone()
        dependencies["mask"] = tuple(mask) if mask else None
        dependencies["definitions"] = [
            tuple(row) for row in db.execute(
                "SELECT id,revision FROM device_class_attribute_definitions WHERE device_class_id=? ORDER BY id",
                (candidate["device_class_id"],),
            )
        ]
        dependencies["choices"] = [
            tuple(row) for row in db.execute(
                """SELECT c.id,c.revision FROM device_class_attribute_choices c
                   JOIN device_class_attribute_definitions d ON c.attribute_definition_id=d.id
                   WHERE d.device_class_id=? ORDER BY c.id""", (candidate["device_class_id"],),
            )
        ]
        return dependencies

    def preview(self, values, model_id=None, *, db=None):
        with read_snapshot(self.path, db=db) as db:
            candidate = self._candidate(db, values)
            current = db.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone() if model_id else None
            if model_id and not current:
                raise ValidationError("This model no longer exists.")
            if current and integer(values.get("revision"), "revision", 1) != current["revision"]:
                raise ValidationError("This model changed in another session. Reload it before saving.")
            conflict = db.execute(
                "SELECT id,display_name FROM models WHERE generated_identifier=? AND id<>coalesce(?, '')",
                (candidate["generated_identifier"], model_id),
            ).fetchone()
            if conflict:
                raise ValidationError(f"That identifier conflicts with model {conflict['display_name']}.")
            command = {"model_id": model_id, "revision": values.get("revision"), **candidate}
            command["attributes"] = {key: list(value) for key, value in candidate["attributes"].items()}
            command["dependencies"] = self._dependencies(db, candidate)
            result = [{"id": model_id, "old": current["generated_identifier"] if current else None, "new": candidate["generated_identifier"]}]
            assets = self._asset_plan(db, model_id, current, candidate)
            return {"command": command, "changes": result, "asset_changes": assets["changes"], "entity_plan": assets.get("entities"),
                    "digest": _snapshot_digest(command, [result, assets])}

    def _asset_plan(self, db, model_id, current, candidate):
        if not current:
            return {"changes": [], "dependencies": []}
        return plan_assets(db, [{
            "id": model_id, "new": candidate["generated_identifier"],
            "device_class_id": candidate["device_class_id"],
        }])

    @staticmethod
    def form_from_command(command):
        form = {key: value for key, value in command.items() if key not in ("model_id", "attributes", "generated_identifier", "dependencies")}
        form["attributes"] = {key: value[1] for key, value in command["attributes"].items()}
        return form

    def commit_preview(self, preview, *, db=None, new_id=None, entity_id_for=None):
        command = preview["command"]
        model_id = command.get("model_id")
        form = self.form_from_command(command)
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                candidate = self._candidate(db, form)
                current = db.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone() if model_id else None
                if model_id and (not current or current["revision"] != integer(command.get("revision"), "revision", 1)):
                    raise ValidationError("The preview is stale. Review a refreshed preview.")
                result = [{"id": model_id, "old": current["generated_identifier"] if current else None, "new": candidate["generated_identifier"]}]
                rebuilt = {"model_id": model_id, "revision": command.get("revision"), **candidate}
                rebuilt["attributes"] = {key: list(value) for key, value in candidate["attributes"].items()}
                rebuilt["dependencies"] = self._dependencies(db, candidate)
                assets = self._asset_plan(db, model_id, current, candidate)
                if _snapshot_digest(rebuilt, [result, assets]) != preview.get("digest"):
                    raise ValidationError("The preview is stale. Review a refreshed preview.")
                if db.execute("SELECT 1 FROM models WHERE generated_identifier=? AND id<>coalesce(?, '')", (candidate["generated_identifier"], model_id)).fetchone():
                    raise ValidationError("The generated identifier now conflicts with another model.")
                if current:
                    self._stage_model_identifiers(db, result)
                    stage_assets(db, assets)
                model_id = self._write_model(db, candidate, current, new_id=new_id)
                preview["observation_evidence"] = (assets.get("entities") or {}).get("groups", {}).get("observation_evidence")
                finish_asset_impact(db, assets, entity_id_for=entity_id_for)
                return model_id
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def _write_model(self, db, candidate, current, *, new_id=None):
        model_id = current["id"] if current else None
        if current:
            db.execute(
                "UPDATE models SET manufacturer_id=?,device_class_id=?,model_number=?,display_name=?,description=?,generated_identifier=?,revision=revision+1 WHERE id=?",
                (candidate["manufacturer_id"], candidate["device_class_id"], candidate["model_number"], candidate["display_name"], candidate["description"], candidate["generated_identifier"], model_id),
            )
            db.execute("DELETE FROM model_attribute_values WHERE model_id=?", (model_id,))
            if current["generated_identifier"] != candidate["generated_identifier"]:
                model_identifier(db, str(uuid4()), model_id, current["generated_identifier"], datetime.now(UTC).isoformat())
        else:
            model_id = new_id or str(uuid4())
            db.execute(
                "INSERT INTO models(id,manufacturer_id,device_class_id,model_number,display_name,description,generated_identifier) VALUES (?,?,?,?,?,?,?)",
                (model_id, candidate["manufacturer_id"], candidate["device_class_id"], candidate["model_number"], candidate["display_name"], candidate["description"], candidate["generated_identifier"]),
            )
            model_created(db, model_id)
        for definition_id, (column, value) in candidate["attributes"].items():
            columns = {"text_value": None, "number_value": None, "boolean_value": None, "choice_id": None}
            columns[column] = value
            db.execute("INSERT INTO model_attribute_values(id,model_id,attribute_definition_id,text_value,number_value,boolean_value,choice_id) VALUES (?,?,?,?,?,?,?)", (str(uuid4()), model_id, definition_id, *columns.values()))
        return model_id

    def get(self, model_id):
        with connect(self.path) as db:
            model = db.execute(
                "SELECT m.*,mf.display_name manufacturer_name,dc.display_name device_class_name FROM models m JOIN manufacturers mf ON mf.id=m.manufacturer_id JOIN device_classes dc ON dc.id=m.device_class_id WHERE m.id=?",
                (model_id,),
            ).fetchone()
            if not model:
                return None, {}, []
            values = self._value_map(db, model_id)
            history = db.execute("SELECT * FROM model_identifier_history WHERE model_id=? ORDER BY replaced_at DESC,id", (model_id,)).fetchall()
            return model, values, history

    def list_models(self, filters, page=1, *, db=None, count_only=False):
        clauses, params = ["1"], []
        query = str(filters.get("q", "")).strip().casefold()
        if query:
            clauses.append("(instr(casefold(m.generated_identifier),?)>0 OR instr(casefold(m.display_name),?)>0 OR instr(casefold(coalesce(m.description,'')),?)>0)")
            params += [query] * 3
        for field in ("manufacturer_id", "device_class_id"):
            if filters.get(field):
                clauses.append(f"m.{field}=?")
                params.append(filters[field])
        for suffix, operator in (("min", ">="), ("max", "<="), ("exact", "=")):
            raw = filters.get(f"model_number_{suffix}")
            if str(raw or "").strip():
                clauses.append(f"m.model_number{operator}?")
                params.append(integer(raw, f"model_number_{suffix}"))
        if filters.get("model_number_min") and filters.get("model_number_max"):
            if integer(filters["model_number_min"], "model_number_min") > integer(filters["model_number_max"], "model_number_max"):
                raise ValidationError("Minimum must not exceed maximum.", "model_number_min")
        sorts = {"generated_identifier": "m.generated_identifier", "display_name": "casefold(m.display_name)", "manufacturer": "casefold(mf.display_name)", "device_class": "casefold(dc.display_name)", "model_number": "m.model_number"}
        order = sorts.get(filters.get("sort"), "m.generated_identifier")
        direction = "DESC" if filters.get("direction") == "desc" else "ASC"
        page = max(1, integer(page, "page", 1))
        with read_snapshot(self.path, db=db) as db:
            class_id = filters.get("device_class_id")
            if class_id:
                definitions, choices = self.definitions(db, class_id)
                db.create_function("decimal_cmp", 2, lambda a, b: (Decimal(a) > Decimal(b)) - (Decimal(a) < Decimal(b)))
                for definition in definitions:
                    key, kind = definition["id"], definition["value_type"]
                    conditions, values = [], []
                    for suffix, operator in (("exact", "="), ("min", ">="), ("max", "<=")):
                        field = f"filter_{key}_{suffix}"
                        value = filters.get(field, "").strip()
                        if not value:
                            continue
                        if kind == "number":
                            conditions.append(f"decimal_cmp(v.number_value,?){operator}0")
                            value = canonical_decimal(value, field)
                        elif kind == "text":
                            conditions.append(f"v.text_value{operator}? COLLATE BINARY")
                            if len(value) > 255:
                                raise ValidationError("Use at most 255 characters.", field)
                        elif kind == "boolean" and suffix == "exact" and value in ("0", "1"):
                            conditions.append("v.boolean_value=?")
                            value = int(value)
                        elif kind == "choice" and suffix == "exact" and any(item["id"] == value for item in choices.get(key, [])):
                            conditions.append("v.choice_id=?")
                        else:
                            raise ValidationError("Choose a current attribute filter value.", field)
                        values.append(value)
                    if conditions:
                        clauses.append("EXISTS (SELECT 1 FROM model_attribute_values v WHERE v.model_id=m.id AND v.attribute_definition_id=? AND " + " AND ".join(conditions) + ")")
                        params.extend([key, *values])
            total = db.execute(f"SELECT count(*) FROM models m WHERE {' AND '.join(clauses)}", params).fetchone()[0]
            if count_only:
                return total
            page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
            rows = db.execute(
                f"SELECT m.*,mf.display_name manufacturer_name,dc.display_name device_class_name FROM models m JOIN manufacturers mf ON mf.id=m.manufacturer_id JOIN device_classes dc ON dc.id=m.device_class_id WHERE {' AND '.join(clauses)} ORDER BY {order} {direction},m.id LIMIT ? OFFSET ?",
                [*params, PAGE_SIZE, (page - 1) * PAGE_SIZE],
            ).fetchall()
            return rows, total, page

    def delete(self, model_id, revision):
        try:
            with connect(self.path, write=True) as db:
                revision = integer(revision, "revision", 1)
                current = db.execute("SELECT revision FROM models WHERE id=?", (model_id,)).fetchone()
                if not current or current["revision"] != revision:
                    raise ValidationError("This model changed or no longer exists. Reload before deleting.")
                if db.execute("SELECT 1 FROM physical_asset_sequence_allocations WHERE model_id=?", (model_id,)).fetchone():
                    raise ValidationError("This model has permanent asset sequence allocations and cannot be deleted.")
                db.execute("DELETE FROM model_attribute_values WHERE model_id=?", (model_id,))
                if db.execute("DELETE FROM models WHERE id=? AND revision=?", (model_id, revision)).rowcount != 1:
                    raise ValidationError("This model changed or no longer exists. Reload before deleting.")
        except sqlite3.IntegrityError:
            raise ValidationError("This model has dependent history and cannot be deleted.") from None
