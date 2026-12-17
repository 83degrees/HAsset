
"""Adapt workbook commands to the existing catalogue domain services."""

from datetime import UTC, datetime

from .asset_impact import finish_asset_impact, plan_assets, stage_assets, verify_impact
from .assets import AssetCatalogue, DETAIL_FIELDS
from .catalogue import Catalogue, ValidationError, text
from .entities import EntityCatalogue
from .entity_impact import finish_entities
from .excel_commands import parse_reference
from .excel_identities import EntityTarget
from .group_impact import finish_groups, plan_group_impact, stage_groups
from .groups import GroupCatalogue, _MEMBER_CHOICES, _finish_memberships, _member_key, _validate_graph
from .models import ModelCatalogue


_REGISTER_TABLES = {
    "Manufacturers": "manufacturers", "Device Classes": "device_classes", "Domains": "domains",
    "Group Classes": "group_classes", "Group Controllers": "controllers",
}
_FIELDS = {
    "Manufacturer": "manufacturer_id", "Device Class": "device_class_id",
    "Group Class": "group_class_id", "Controller": "controller_id", "Domain": "domain_id",
    "Model": "model_id", "Attribute": "attribute_definition_id", "Required": "is_required",
}
_TRANSITIONS = {"Create": "create", "Update": "edit", "Retire": "retire", "Reactivate": "reactivate"}
_VALUE_COLUMNS = ("text_value", "number_value", "boolean_value", "choice_id")


def _values(command, current=None):
    values = dict(current) if current is not None else {}
    for field in command.fields.keys() | command.clear:
        name = _FIELDS.get(field, field.lower().replace(" ", "_"))
        value = command.fields.get(field)
        if name in {"separator", "separator_before"}:
            value = "_" if value == "Underscore" else ""
        if field == "Required":
            value = int(value == "Yes")
        if isinstance(value, str) and name in {"display_name", "description", "display_label", "name", *DETAIL_FIELDS}:
            value = text(value, name, name in {"description", *DETAIL_FIELDS})
        values[name] = value
    return values


def _changed(before, after, fields):
    return before is None or any(before[key] != after.get(key) for key in fields)


class WorkbookDomain:
    def __init__(self, db, path, resolver, depend):
        self.db = db
        self.resolver = resolver
        self.depend = depend
        self.catalogue = Catalogue(path)
        self.models = ModelCatalogue(path)
        self.assets = AssetCatalogue(path)
        self.definitions = EntityCatalogue(path)
        self.groups = GroupCatalogue(path)
        self.required_after_values = []
        self._staged_groups = {}

    def entity_id_for(self, asset, definition):
        return self.resolver.derived_identity("entity", asset, definition)

    def row(self, table, identifier, column="id"):
        return self.db.execute(f"SELECT * FROM {table} WHERE {column}=?", (identifier,)).fetchone()

    def register(self, command):
        sheet = command.worksheet
        identity = command.identity
        table = _REGISTER_TABLES[sheet]
        existing = identity if command.operation == "Update" else None
        current = self.row(table, existing) if existing else None
        data = _values(command, current)
        names = ["code", "display_name", "description"]
        if table == "manufacturers":
            names.extend(("model_number_min", "model_number_max"))
        if not _changed(current, data, names):
            return False
        if current and current["code"] != data["code"]:
            if table in {"manufacturers", "device_classes"}:
                submitted = {"kind": table, "owner": None, "id": identity, "values": data}
                self.reference(submitted)
            elif table == "domains":
                preview = self.definitions.preview({"kind": "domain", "domain_id": identity, "values": data}, db=self.db)
                self.depend(preview)
                self.definitions.commit(preview, db=self.db, entity_id_for=self.entity_id_for)
            else:
                preview = self.groups.preview({
                    "kind": "reference", "table": table, "reference_id": identity, "values": data,
                }, db=self.db)
                self.depend(preview)
                self.groups.commit(preview, db=self.db)
        else:
            self.catalogue._save_register(table, data, existing, impact_db=self.db, new_id=identity)
        return True

    def reference(self, submitted):
        result = self.models._reference_plan(self.db, submitted)
        self.depend(result)
        preview = self.models.preview_reference(submitted, db=self.db)
        self.models.commit_reference(preview, db=self.db, entity_id_for=self.entity_id_for)

    def attribute(self, command):
        choice = command.worksheet == "Model Attribute Choices"
        table = "device_class_attribute_choices" if choice else "device_class_attribute_definitions"
        owner_column = "attribute_definition_id" if choice else "device_class_id"
        fields = ("code", "display_label", "display_order") if choice else (
            "code", "display_name", "description", "value_type", "is_required", "classification",
            "display_order", "numeric_unit", "numeric_min", "numeric_max",
        )
        existing = command.identity if command.operation == "Update" else None
        old = self.row(table, existing) if existing else None
        data = _values(command, old)
        if old and old[owner_column] != data[owner_column]:
            raise ValidationError("This record cannot change its owner.", owner_column)
        if not _changed(old, data, fields):
            return False
        requires_final_values = (
            not choice and data.get("is_required") == 1 and (old is None or not old["is_required"])
            and self.db.execute("SELECT 1 FROM models WHERE device_class_id=? LIMIT 1", (data[owner_column],)).fetchone()
        )
        if requires_final_values:
            self.required_after_values.append(command)
            data["is_required"] = 0
            if not _changed(old, data, fields):
                return True
        if old:
            self.reference({
                "kind": "choice" if choice else "definition", "owner": data[owner_column],
                "id": existing, "values": data,
            })
        else:
            save = self.catalogue._save_choice if choice else self.catalogue._save_definition
            save(data[owner_column], data, None, impact_db=self.db, new_id=command.identity)
        return True

    def require_attributes(self):
        for command in self.required_after_values:
            current = self.row("device_class_attribute_definitions", command.identity)
            data = dict(current, is_required=1)
            try:
                self.catalogue._save_definition(current["device_class_id"], data, current["id"], impact_db=self.db)
            except ValidationError as error:
                raise LocatedValidation(command, "Required",
                    "Supply this attribute for every final Model of the owning Device Class.") from error
            self.depend({"required_attribute": command.identity, "device_class": current["device_class_id"]})

    def mask(self, commands):
        owner = commands[0].fields["Device Class"]
        current = self.row("device_class_model_masks", owner, "device_class_id")
        operations = {(item.operation, item.identity) for item in commands}
        expected = ("Update", current["id"]) if current else ("Create", None)
        if operations != {expected}:
            raise ValidationError("All mask rows must name the same operation and current mask identity.", "mask_uuid")
        ordered = sorted(commands, key=lambda item: item.fields["Position"])
        if [item.fields["Position"] for item in ordered] != list(range(len(ordered))):
            raise ValidationError("Supply each mask component in consecutive positions from zero.", "position")
        components = []
        for item in ordered:
            data = _values(item)
            if data["component_kind"] == "attribute" and not data.get("attribute_definition_id"):
                raise ValidationError("Select an identifying attribute for this component.", "attribute")
            components.append(data)
        revision = current["revision"] if current else None
        preview = self.models.preview_mask(owner, components, revision, db=self.db)
        if current:
            keys = tuple(preview["command"]["components"][0])
            existing = [tuple(row[key] for key in keys) for row in self.db.execute(
                "SELECT * FROM device_class_model_mask_components WHERE mask_id=? ORDER BY position", (current["id"],),
            )]
            if existing == [tuple(row[key] for key in keys) for row in preview["command"]["components"]]:
                return False
        self.depend(preview)
        self.models.commit_mask_preview(
            preview, db=self.db, new_id=self.resolver.derived_identity("mask", owner), entity_id_for=self.entity_id_for,
        )
        return True

    def sequence_format(self, command):
        owner = command.fields["Device Class"]
        current = self.row("device_class_asset_sequence_formats", owner, "device_class_id")
        if bool(current) != (command.operation == "Update"):
            raise ValidationError("Choose Create for an unconfigured class and Update for an existing format.", "operation")
        data = _values(command, current)
        if not _changed(current, data, ("separator", "minimum_width")):
            return False
        preview = self.assets.preview_format(owner, data, db=self.db)
        self.depend(preview)
        self.assets.commit_format(preview, db=self.db, entity_id_for=self.entity_id_for)
        return True

    def _attribute_patch(self, definition, item, attributes):
        identity = definition["id"]
        exists = identity in attributes
        if (item.operation == "Update") != exists:
            raise ValidationError("Choose Create for a new attribute value and Update for an existing value.", "operation")
        if "Value" in item.clear:
            attributes.pop(identity)
            return
        if "Value" not in item.fields:
            return
        supplied = item.fields["Value"]
        if definition["value_type"] == "choice":
            from .database import table_is_activated
            from .excel_format import FORMAT_VERSION, TARGET_FORMAT_VERSION

            version = TARGET_FORMAT_VERSION if table_is_activated(self.db) else FORMAT_VERSION
            supplied = self.resolver.resolve(parse_reference("choice", supplied, version=version))
        if definition["value_type"] == "boolean":
            if supplied not in {"Yes", "No"}:
                raise ValidationError("Use Yes or No for a Boolean value.", "value")
            supplied = "1" if supplied == "Yes" else "0"
        attributes[identity] = supplied

    def _model_candidate(self, command, value_commands):
        model_id = command.identity
        current = self.row("models", model_id) if command.operation == "Update" else None
        data = _values(command, current)
        previous = self.models._value_map(self.db, model_id) if current else {}
        prior_attributes = {
            key: next(row[column] for column in _VALUE_COLUMNS if row[column] is not None)
            for key, row in previous.items()
        }
        changing_class = current and current["device_class_id"] != data["device_class_id"]
        attributes = {} if changing_class else dict(prior_attributes)
        seen = set()
        for item in value_commands:
            definition = self.row("device_class_attribute_definitions", item.fields["Attribute"])
            if not definition or definition["device_class_id"] != data["device_class_id"] or definition["id"] in seen:
                raise LocatedValidation(item, "Attribute", "Use one value command for each attribute of the final Model class.")
            try:
                self._attribute_patch(definition, item, attributes)
            except (ValidationError, ValueError):
                raise LocatedValidation(item, "Value", "The submitted value cannot be applied to this Model attribute.") from None
            seen.add(definition["id"])
        data["attributes"] = attributes
        candidate = self.models._candidate(self.db, data)
        names = ("manufacturer_id", "device_class_id", "model_number", "display_name", "description")
        normalised = {key: value[1] for key, value in candidate["attributes"].items()}
        if not _changed(current, data, names) and normalised == prior_attributes:
            return None
        return current, candidate

    def model_batch(self, commands):
        planned = []
        for command, values in commands:
            try:
                result = self._model_candidate(command, values)
            except LocatedValidation:
                raise
            except ValidationError as error:
                target = next((item for item in values if item.fields["Attribute"] == (error.field or "").removeprefix("value_")), command)
                raise LocatedValidation(target, "Value" if target is not command else error.field,
                                        "The submitted Model and attribute values do not satisfy the final class rules.") from None
            if result is not None:
                current, candidate = result
                planned.append((command, current, candidate))
        if not planned:
            return []
        mapping = [
            {"id": command.identity, "name": candidate["display_name"],
             "old": current["generated_identifier"] if current else None, "new": candidate["generated_identifier"],
             "device_class_id": candidate["device_class_id"]}
            for command, current, candidate in planned
        ]
        self.models._check_mapping_collisions(self.db, mapping)
        assets = plan_assets(self.db, [item for item in mapping if item["old"] is not None])
        self.depend({
            "changes": mapping, "asset_changes": assets["changes"], "entity_plan": assets["entities"],
            "dependencies": [self.models._dependencies(self.db, candidate) for _, _, candidate in planned],
        })
        self.models._stage_model_identifiers(self.db, [item for item in mapping if item["old"] is not None])
        stage_assets(self.db, assets)
        self._write_models(planned)
        finish_asset_impact(self.db, assets, entity_id_for=self.entity_id_for)
        return [command for command, _, _ in planned]

    def _write_models(self, planned):
        # A moved natural key must first be vacated by its baseline owner.
        # Namespace identifiers already use the normal rekey staging above.
        targets = {
            (row["manufacturer_id"], row["model_number"]): row["id"]
            for row in self.db.execute("SELECT manufacturer_id, model_number, id FROM models")
        }
        outstanding = {command.identity: (command, current, data) for command, current, data in planned}
        while outstanding:
            ready = [
                item for identity, item in outstanding.items()
                if targets.get((item[2]["manufacturer_id"], item[2]["model_number"])) in (None, identity)
            ]
            if not ready:
                raise ValidationError("The Model numbers cannot be reassigned without violating the active manufacturer reservations.", "model_number")
            for command, current, candidate in ready:
                new_key = (candidate["manufacturer_id"], candidate["model_number"])
                if targets.get(new_key) not in (None, command.identity):
                    raise ValidationError("Two Models claim the same manufacturer and number.", "model_number")
                if current:
                    targets.pop((current["manufacturer_id"], current["model_number"]))
                self.models._write_model(self.db, candidate, current, new_id=command.identity)
                targets[new_key] = command.identity
                outstanding.pop(command.identity)

    def definition(self, command):
        old = self.row("expected_entity_definitions", command.identity) if command.operation != "Create" else None
        data = _values(command, old)
        data["suffix"] = data.get("suffix") or ""
        if old and old["model_id"] != data["model_id"]:
            raise ValidationError("A definition cannot change its owning Model.", "model_id")
        if command.operation == "Update" and not _changed(old, data, ("domain_id", "name", "suffix", "description")):
            return False
        action = "restore" if command.operation == "Reactivate" else _TRANSITIONS[command.operation]
        data.update(definition_id=old["id"] if old else None, action=action)
        preview = self.definitions.preview(data, db=self.db)
        self.depend(preview)
        self.definitions.commit(preview, db=self.db, new_id=command.identity, entity_id_for=self.entity_id_for)
        return True

    def create_assets(self, rows, sequences):
        proposed, commands = [], {}
        for command in rows:
            values = dict(_values(command), event="created", sequence=sequences[command.row])
            try:
                create, target = self.assets._asset_command(self.db, values, new_id=command.identity)
            except ValidationError as error:
                raise LocatedValidation(command, "Sequence", "This exact Model allocation is unavailable.") from error
            proposed.append(target)
            commands[command.identity] = create
        plan = plan_assets(self.db, creates=proposed)
        self.depend({"asset_changes": plan["changes"], "entity_plan": plan["entities"], "dependencies": plan["dependencies"]})
        now = datetime.now(UTC).isoformat()
        for change in plan["changes"]:
            self.assets._register_asset(self.db, commands[change["id"]], change, now)
        finish_entities(self.db, plan["entities"], now=now, entity_id_for=self.entity_id_for)
        verify_impact(self.db)
        return rows

    def asset(self, command, sequence):
        current = self.row("physical_assets", command.identity) if command.operation != "Create" else None
        data = _values(command, current)
        if current is None:
            event = "created"
        elif command.operation == "Retire":
            event = "retired"
        elif command.operation == "Reactivate":
            event = "reactivated"
        elif sequence is not None:
            event = "model_reassigned" if data["model_id"] != current["model_id"] else "sequence_amended"
        else:
            if current["status"] != "active":
                raise ValidationError("Reactivate this asset before editing it.")
            if not _changed(current, data, DETAIL_FIELDS):
                return False
            self.assets.apply(current["id"], dict(data, action="edit"), db=self.db)
            return True
        edit_details = event in {"model_reassigned", "sequence_amended"} and _changed(current, data, DETAIL_FIELDS)
        if sequence is not None:
            data["sequence"] = sequence
        data["event"] = event
        preview = self.assets.preview(data, current["id"] if current else None, new_id=command.identity, db=self.db)
        self.depend(preview)
        asset_id = self.assets.commit_preview(preview, db=self.db, entity_id_for=self.entity_id_for)
        if edit_details:
            revised = self.row("physical_assets", asset_id)
            self.assets.apply(asset_id, dict(data, action="edit", revision=revised["revision"]), db=self.db)
        return True

    def _group_change(self, command):
        if command.identity in self._staged_groups:
            return self._staged_groups[command.identity]
        old = self.row("groups", command.identity) if command.operation != "Create" else None
        data = _values(command, old)
        data.update(group_id=old["id"] if old else None, action=_TRANSITIONS[command.operation])
        try:
            _, change = self.groups._group_candidate(self.db, data, new_id=command.identity)
        except ValidationError as error:
            raise LocatedValidation(command, "Technical ID", "This Group command does not satisfy its lifecycle or identifier rules.") from error
        return change

    def release_group_namespace(self, commands):
        # Reserve the final Group intents before assets or definitions calculate
        # their IDs. Both owner types can then exchange a namespace claim without
        # exposing temporary identifiers or changing the accepted audit operand.
        for command in commands:
            if command.operation not in {"Update", "Reactivate"}:
                continue
            change = self._group_change(command)
            if change is not None and change["old"]["expected_entity_id"] != change["new"]["expected_entity_id"]:
                self._staged_groups[command.identity] = change
        if self._staged_groups:
            nonce = self.resolver.derived_identity("group-namespace").replace("-", "")
            stage_groups(self.db, {"changes": list(self._staged_groups.values())}, nonce=nonce)

    def group_batch(self, commands):
        changes, effective = [], []
        for command in commands:
            change = self._group_change(command)
            if change is not None:
                effective.append(command)
                changes.append(change)
        if not changes:
            return []
        result = plan_group_impact(self.db, changes=changes)
        self.depend(result)
        stage_groups(self.db, result)
        finish_groups(self.db, result, datetime.now(UTC).isoformat())
        return effective

    def memberships(self, commands):
        if not commands:
            return []
        graph = [dict(row) for row in self.db.execute("SELECT * FROM group_memberships ORDER BY id")]
        by_id = {edge["id"]: edge for edge in graph}
        existing = {(edge["owner_group_id"], _member_key(edge)): edge for edge in graph}
        options = {row["key"]: dict(row) for row in self.db.execute(_MEMBER_CHOICES)}
        proposed = {}
        for item in commands:
            owner = item.fields["Group"]
            group = self.row("groups", owner)
            if not group or group["status"] != "active":
                raise LocatedValidation(item, "Group", "Only an active owning Group can change its outgoing memberships.")
            result = proposed.setdefault(owner, {"group": dict(group), "added": [], "removed": []})
            value = item.fields["Member"]
            if isinstance(value, EntityTarget):
                from .database import table_is_activated

                if table_is_activated(self.db):
                    entity = self.db.execute("""SELECT id FROM staged_expected_entities
                        WHERE asset_id=? AND definition_id=? AND concurrent=?
                          AND (? IS NULL OR integration_id=?)""", (
                        value.asset_id, value.definition_id, int(value.integration_id is not None),
                        value.integration_id, value.integration_id,
                    )).fetchone()
                else:
                    entity = self.db.execute(
                        "SELECT id FROM expected_entity_identities WHERE asset_id=? AND definition_id=?",
                        (value.asset_id, value.definition_id),
                    ).fetchone()
                value = entity["id"] if entity is not None else None
            kind = "group" if item.fields["Member Type"] == "Group" else "asset_entity"
            key = f"{kind}:{value}"
            old = existing.get((owner, key))
            if item.operation == "Remove":
                if not old or old["id"] != item.identity or old in result["removed"]:
                    raise LocatedValidation(item, "UUID", "The UUID, Group and Member must identify one retained edge.")
                result["removed"].append(old)
                by_id.pop(old["id"])
            else:
                candidate = options.get(key)
                if old or not candidate or candidate["status"] != "active" or any(
                    member["key"] == key for member in result["added"]
                ):
                    raise LocatedValidation(item, "Member", "Add requires an eligible direct edge that does not already exist.")
                result["added"].append(dict(candidate, new_id=self.resolver.derived_identity("edge", owner, key)))
        final_graph = [(edge["owner_group_id"], edge["member_group_id"]) for edge in by_id.values() if edge["member_type"] == "group"]
        final_graph.extend((owner, item["id"]) for owner, result in proposed.items() for item in result["added"]
                           if item["member_type"] == "group")
        _validate_graph(final_graph)
        self.depend({"membership_graph": sorted(final_graph), "owners": proposed})
        now = datetime.now(UTC).isoformat()
        for _, result in sorted(proposed.items()):
            _finish_memberships(self.db, result, now)
        return list(proposed)


class LocatedValidation(ValidationError):
    def __init__(self, command, field, message):
        self.command = command
        super().__init__(message, field)
