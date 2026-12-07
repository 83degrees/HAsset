"""Validated, revision-aware reference-register commands."""

from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re, sqlite3
from uuid import uuid4
from .database import DATABASE_PATH, REGISTER_TABLES, connect

CODE = re.compile(r"[a-z0-9]+")
DOMAIN_CODE = re.compile(r"[a-z0-9]+(?:_[a-z0-9]+)*")
REGISTER_LABELS = {
    "manufacturers": "Manufacturers",
    "device_classes": "Device classes",
    "controllers": "Controllers",
    "group_classes": "Group classes",
    "domains": "Domains",
}
GROUP_REFERENCE_COLUMNS = {
    "domains": "domain_id", "controllers": "controller_id", "group_classes": "group_class_id",
}


class ValidationError(RuntimeError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


def text(value, field, optional=False):
    value = (value or "").strip()
    if not value and not optional:
        raise ValidationError("Enter a value.", field)
    return value or None


def code(value):
    value = text(value, "code")
    if not CODE.fullmatch(value):
        raise ValidationError("Use lowercase letters and numbers only.", "code")
    return value


def domain_code(value):
    if not isinstance(value, str) or len(value) > 64 or not DOMAIN_CODE.fullmatch(value):
        raise ValidationError("Use up to 64 lowercase letters, digits and single internal underscores.", "code")
    return value


def integer(value, field, minimum=None):
    try:
        if not re.fullmatch(r"[+-]?[0-9]+", str(value)):
            raise ValueError
        result = int(value)
        if not -(2**63) <= result < 2**63:
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError("Enter a whole number.", field) from None
    if minimum is not None and result < minimum:
        raise ValidationError(f"Enter {minimum} or more.", field)
    return result


def decimal_bound(value, field):
    raw = str(value or "").strip()
    if not raw:
        return None
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", raw):
        raise ValidationError("Enter a finite base-10 number without an exponent.", field)
    if len(raw.partition(".")[2]) > 6:
        raise ValidationError("Use at most 6 fractional digits.", field)
    try:
        number = Decimal(raw)
    except InvalidOperation:
        raise ValidationError("Enter a valid number.", field) from None
    if not number.is_finite():
        raise ValidationError("Enter a finite number.", field)
    if number == 0:
        return "0"
    result = format(number, "f")
    result = result.rstrip("0").rstrip(".") if "." in result else result.lstrip("+")
    digits = result.lstrip("-").replace(".", "").lstrip("0") or "0"
    fractional = len(result.partition(".")[2])
    if len(digits) > 18 or fractional > 6:
        raise ValidationError("Use at most 18 significant digits and 6 fractional digits.", field)
    return result


def translated(error):
    message = str(error).lower()
    if "overlap" in message:
        return ValidationError(
            "This model-number range overlaps another manufacturer. Choose a non-overlapping range.",
            "model_number_min",
        )
    if "unique" in message:
        if ".display_order" in message:
            return ValidationError(
                "That display order is already in use. Choose a different order.",
                "display_order",
            )
        return ValidationError(
            "That code is already in use. Choose a different code.", "code"
        )
    if "foreign key" in message:
        return ValidationError(
            "This record has dependencies. Remove them before deleting it."
        )
    if "choice owner" in message:
        return ValidationError("Choices can be added only to a choice-list attribute.")
    if "choice definition has choices" in message:
        return ValidationError(
            "Remove all choices before changing this attribute type.", "value_type"
        )
    return ValidationError(
        "The change conflicts with stored data. Review the fields and try again."
    )


class Catalogue:
    def __init__(self, path: Path = DATABASE_PATH):
        self.path = path

    def list_register(
        self, table, query="", sort="display_name", direction="asc", field="all"
    ):
        if table not in REGISTER_TABLES:
            raise KeyError(table)
        allowed = {"code", "display_name", "revision"} | (
            {"model_number_min", "model_number_max"}
            if table == "manufacturers"
            else set()
        )
        sort = sort if sort in allowed else "display_name"
        direction = "DESC" if direction == "desc" else "ASC"
        searchable = ("code", "display_name", "description")
        fields = (field,) if field in searchable else searchable
        with connect(self.path) as db:
            clauses = " OR ".join(
                f"instr(casefold(coalesce({column},'')),?)>0" for column in fields
            )
            order = f"casefold({sort})" if sort in searchable else sort
            return db.execute(
                f"SELECT * FROM {table} WHERE {clauses if query.strip() else '1'} ORDER BY {order} {direction},id ASC",
                (query.strip().casefold(),) * len(fields) if query.strip() else (),
            ).fetchall()

    def get(self, table, record_id):
        if table not in REGISTER_TABLES:
            raise KeyError(table)
        with connect(self.path) as db:
            return db.execute(
                f"SELECT * FROM {table} WHERE id=?", (record_id,)
            ).fetchone()

    def save_register(self, table, values, record_id=None):
        return self._save_register(table, values, record_id)

    def _save_register(self, table, values, record_id, *, impact_db=None, preview=False, new_id=None):
        if table not in REGISTER_TABLES:
            raise KeyError(table)
        data = [
            domain_code(values.get("code")) if table == "domains" else code(values.get("code")),
            text(values.get("display_name"), "display_name"),
            text(values.get("description"), "description", True),
        ]
        if table == "manufacturers":
            low, high = integer(
                values.get("model_number_min"), "model_number_min"
            ), integer(values.get("model_number_max"), "model_number_max")
            if low > high:
                raise ValidationError(
                    "Minimum must not exceed maximum.", "model_number_min"
                )
            data += [low, high]
        try:
            with (nullcontext(impact_db) if impact_db is not None else connect(self.path, write=True)) as db:
                if record_id:
                    revision = integer(values.get("revision"), "revision", 1)
                    current = db.execute(
                        f"SELECT * FROM {table} WHERE id=?", (record_id,)
                    ).fetchone()
                    if not current:
                        raise ValidationError("This record no longer exists.")
                    if current["revision"] != revision:
                        raise ValidationError(
                            "This record changed in another session. Reload it before saving."
                        )
                    if impact_db is None and current["code"] != data[0] and table in {"manufacturers", "device_classes"} and db.execute(
                        f"SELECT 1 FROM models WHERE {'manufacturer_id' if table=='manufacturers' else 'device_class_id'}=? LIMIT 1",
                        (record_id,),
                    ).fetchone():
                        raise ValidationError("This code contributes to model identifiers. Use the identifier-impact preview.", "code")
                    if (table == "domains" and impact_db is None and current["code"] != data[0]
                            and db.execute(
                                "SELECT 1 FROM expected_entity_definitions WHERE domain_id=? LIMIT 1",
                                (record_id,),
                            ).fetchone()):
                        raise ValidationError("This Domain code contributes to entity IDs. Review its identifier impact.", "code")
                    if (table in GROUP_REFERENCE_COLUMNS and impact_db is None and current["code"] != data[0]
                            and db.execute(
                                f"SELECT 1 FROM groups WHERE {GROUP_REFERENCE_COLUMNS[table]}=? "
                                "AND status='active' LIMIT 1", (record_id,),
                            ).fetchone()):
                        raise ValidationError("This code contributes to Group IDs. Review its identifier impact.", "code")
                    if table == "domains" and tuple(current[key] for key in ("code", "display_name", "description")) == tuple(data):
                        return dict(current) if preview else record_id
                    if table == "manufacturers" and db.execute(
                        "SELECT 1 FROM models WHERE manufacturer_id=? AND model_number NOT BETWEEN ? AND ? LIMIT 1",
                        (record_id, data[3], data[4]),
                    ).fetchone():
                        raise ValidationError("The proposed range excludes an existing model number.", "model_number_min")
                    if preview:
                        columns = ["code", "display_name", "description"]
                        if table == "manufacturers":
                            if db.execute(
                                """SELECT 1 FROM manufacturers WHERE id<>? AND
                                   model_number_min<=? AND model_number_max>=?""",
                                (record_id, data[4], data[3]),
                            ).fetchone():
                                raise ValidationError("This model-number range overlaps another manufacturer.", "model_number_min")
                            columns += ["model_number_min", "model_number_max"]
                        if db.execute(f"SELECT 1 FROM {table} WHERE id<>? AND code=?", (record_id, data[0])).fetchone():
                            raise ValidationError("That code is already in use. Choose a different code.", "code")
                        return dict(current, **dict(zip(columns, data)))
                    assignments = "code=?,display_name=?,description=?" + (
                        ",model_number_min=?,model_number_max=?"
                        if table == "manufacturers"
                        else ""
                    )
                    db.execute(
                        f"UPDATE {table} SET {assignments},revision=revision+1 WHERE id=? AND revision=?",
                        [*data, record_id, revision],
                    )
                    return record_id
                record_id = new_id or str(uuid4())
                columns = "id,code,display_name,description" + (
                    ",model_number_min,model_number_max"
                    if table == "manufacturers"
                    else ""
                )
                db.execute(
                    f"INSERT INTO {table} ({columns}) VALUES ({','.join('?' for _ in range(1+len(data)))})",
                    [record_id, *data],
                )
                return record_id
        except sqlite3.IntegrityError as e:
            raise translated(e) from None

    def delete_register(self, table, record_id, revision):
        if table not in REGISTER_TABLES:
            raise KeyError(table)
        try:
            with connect(self.path, write=True) as db:
                if (
                    db.execute(
                        f"DELETE FROM {table} WHERE id=? AND revision=?",
                        (record_id, integer(revision, "revision", 1)),
                    ).rowcount
                    != 1
                ):
                    raise ValidationError(
                        "This record changed or no longer exists. Reload before deleting."
                    )
        except sqlite3.IntegrityError as e:
            raise translated(e) from None

    def definitions(self, owner):
        with connect(self.path) as db:
            return db.execute(
                "SELECT * FROM device_class_attribute_definitions WHERE device_class_id=? ORDER BY display_order,id",
                (owner,),
            ).fetchall()

    def get_definition(self, record_id):
        with connect(self.path) as db:
            return db.execute(
                "SELECT * FROM device_class_attribute_definitions WHERE id=?",
                (record_id,),
            ).fetchone()

    def save_definition(self, owner, values, record_id=None):
        return self._save_definition(owner, values, record_id)

    def _save_definition(self, owner, values, record_id, *, impact_db=None, preview=False, new_id=None):
        vt, classification = values.get("value_type"), values.get("classification")
        if vt not in {"text", "number", "boolean", "choice"}:
            raise ValidationError("Select a valid value type.", "value_type")
        if classification not in {"identifying", "descriptive"}:
            raise ValidationError("Select a valid classification.", "classification")
        if vt != "number" and text(values.get("numeric_unit"), "numeric_unit", True):
            raise ValidationError(
                "Remove the unit or choose the number type.", "numeric_unit"
            )
        if values.get("is_required") not in (None, "", "0", "1", 0, 1):
            raise ValidationError(
                "Choose whether this attribute is required.", "is_required"
            )
        numeric_min = decimal_bound(values.get("numeric_min"), "numeric_min") if vt == "number" else None
        numeric_max = decimal_bound(values.get("numeric_max"), "numeric_max") if vt == "number" else None
        if vt != "number" and (str(values.get("numeric_min") or "").strip() or str(values.get("numeric_max") or "").strip()):
            raise ValidationError("Numeric bounds are available only for number attributes.", "numeric_min")
        if numeric_min is not None and numeric_max is not None and Decimal(numeric_min) > Decimal(numeric_max):
            raise ValidationError("Minimum must not exceed maximum.", "numeric_min")
        data = [
            code(values.get("code")),
            text(values.get("display_name"), "display_name"),
            text(values.get("description"), "description", True),
            vt,
            int(values.get("is_required") or 0),
            classification,
            integer(values.get("display_order"), "display_order", 0),
            text(values.get("numeric_unit"), "numeric_unit", True),
            numeric_min,
            numeric_max,
        ]
        try:
            with (nullcontext(impact_db) if impact_db is not None else connect(self.path, write=True)) as db:
                if not db.execute(
                    "SELECT 1 FROM device_classes WHERE id=?", (owner,)
                ).fetchone():
                    raise ValidationError("The device class no longer exists.")
                if record_id:
                    rev = integer(values.get("revision"), "revision", 1)
                    current = db.execute("SELECT * FROM device_class_attribute_definitions WHERE id=? AND device_class_id=?", (record_id, owner)).fetchone()
                    if not current or current["revision"] != rev:
                        raise ValidationError("This attribute changed or no longer exists. Reload before saving.")
                    used = db.execute("SELECT 1 FROM model_attribute_values WHERE attribute_definition_id=? LIMIT 1", (record_id,)).fetchone()
                    masked = db.execute("SELECT 1 FROM device_class_model_mask_components WHERE attribute_definition_id=? LIMIT 1", (record_id,)).fetchone()
                    if (used or masked) and current["value_type"] != vt:
                        raise ValidationError("An attribute used by a model or mask cannot change type.", "value_type")
                    if masked and classification != "identifying":
                        raise ValidationError("Remove this attribute from the model mask before making it descriptive.", "classification")
                    if data[4] and not current["is_required"] and db.execute(
                        """SELECT 1 FROM models m WHERE m.device_class_id=?
                           AND NOT EXISTS (SELECT 1 FROM model_attribute_values v
                           WHERE v.model_id=m.id AND v.attribute_definition_id=?) LIMIT 1""",
                        (owner, record_id),
                    ).fetchone():
                        raise ValidationError("Supply this value on every model before making it required.", "is_required")
                    if used and vt == "text" and classification == "identifying":
                        for row in db.execute("SELECT text_value FROM model_attribute_values WHERE attribute_definition_id=?", (record_id,)):
                            if not CODE.fullmatch(row[0]) or len(row[0]) > 64:
                                raise ValidationError("Existing values must satisfy identifying text rules.", "classification")
                    if used and vt == "number":
                        for row in db.execute("SELECT number_value FROM model_attribute_values WHERE attribute_definition_id=?", (record_id,)):
                            number = Decimal(row[0])
                            if (numeric_min is not None and number < Decimal(numeric_min)) or (numeric_max is not None and number > Decimal(numeric_max)):
                                raise ValidationError("The proposed bounds exclude an existing model value.", "numeric_min")
                    if preview:
                        for field, value in (("code", data[0]), ("display_order", data[6])):
                            if db.execute(
                                f"""SELECT 1 FROM device_class_attribute_definitions
                                    WHERE device_class_id=? AND id<>? AND {field}=?""",
                                (owner, record_id, value),
                            ).fetchone():
                                raise ValidationError(f"That {field.replace('_', ' ')} is already in use.", field)
                        fields = (
                            "code", "display_name", "description", "value_type", "is_required",
                            "classification", "display_order", "numeric_unit", "numeric_min", "numeric_max",
                        )
                        return dict(current, **dict(zip(fields, data)))
                    result = db.execute(
                        "UPDATE device_class_attribute_definitions SET code=?,display_name=?,description=?,value_type=?,is_required=?,classification=?,display_order=?,numeric_unit=?,numeric_min=?,numeric_max=?,revision=revision+1 WHERE id=? AND device_class_id=? AND revision=?",
                        [*data, record_id, owner, rev],
                    )
                    if result.rowcount != 1:
                        raise ValidationError(
                            "This attribute changed or no longer exists. Reload before saving."
                        )
                    return record_id
                if data[4] and db.execute(
                    "SELECT 1 FROM models WHERE device_class_id=? LIMIT 1", (owner,)
                ).fetchone():
                    raise ValidationError("Create an optional attribute, populate it on every model, then make it required.", "is_required")
                record_id = new_id or str(uuid4())
                db.execute(
                    "INSERT INTO device_class_attribute_definitions (id,device_class_id,code,display_name,description,value_type,is_required,classification,display_order,numeric_unit,numeric_min,numeric_max) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [record_id, owner, *data],
                )
                return record_id
        except sqlite3.IntegrityError as e:
            raise translated(e) from None

    def delete_definition(self, owner, record_id, revision):
        try:
            with connect(self.path, write=True) as db:
                if (
                    db.execute(
                        "DELETE FROM device_class_attribute_definitions WHERE device_class_id=? AND id=? AND revision=?",
                        (owner, record_id, integer(revision, "revision", 1)),
                    ).rowcount
                    != 1
                ):
                    raise ValidationError(
                        "This attribute changed or no longer exists. Reload before deleting."
                    )
        except sqlite3.IntegrityError as e:
            raise translated(e) from None

    def choices(self, owner):
        with connect(self.path) as db:
            return db.execute(
                "SELECT * FROM device_class_attribute_choices WHERE attribute_definition_id=? ORDER BY display_order,id",
                (owner,),
            ).fetchall()

    def save_choice(self, owner, values, record_id=None):
        return self._save_choice(owner, values, record_id)

    def _save_choice(self, owner, values, record_id, *, impact_db=None, preview=False, new_id=None):
        data = [
            code(values.get("code")),
            text(values.get("display_label"), "display_label"),
            integer(values.get("display_order"), "display_order", 0),
        ]
        try:
            with (nullcontext(impact_db) if impact_db is not None else connect(self.path, write=True)) as db:
                if record_id:
                    rev = integer(values.get("revision"), "revision", 1)
                    if preview:
                        current = db.execute(
                            """SELECT * FROM device_class_attribute_choices
                               WHERE id=? AND attribute_definition_id=? AND revision=?""",
                            (record_id, owner, rev),
                        ).fetchone()
                        if current is None:
                            raise ValidationError("This choice changed or no longer exists. Reload before saving.")
                        for field, value in (("code", data[0]), ("display_order", data[2])):
                            if db.execute(
                                f"""SELECT 1 FROM device_class_attribute_choices
                                    WHERE attribute_definition_id=? AND id<>? AND {field}=?""",
                                (owner, record_id, value),
                            ).fetchone():
                                raise ValidationError(f"That {field.replace('_', ' ')} is already in use.", field)
                        return dict(current, code=data[0], display_label=data[1], display_order=data[2])
                    if impact_db is None and db.execute(
                        """SELECT 1 FROM device_class_attribute_choices c
                           JOIN model_attribute_values v ON v.choice_id=c.id
                           JOIN device_class_model_mask_components p ON p.attribute_definition_id=c.attribute_definition_id
                           WHERE c.id=? AND c.attribute_definition_id=? AND c.code<>? LIMIT 1""",
                        (record_id, owner, data[0]),
                    ).fetchone():
                        raise ValidationError("This choice code contributes to model identifiers and requires an impact preview.", "code")
                    result = db.execute(
                        "UPDATE device_class_attribute_choices SET code=?,display_label=?,display_order=?,revision=revision+1 WHERE id=? AND attribute_definition_id=? AND revision=?",
                        [*data, record_id, owner, rev],
                    )
                    if result.rowcount != 1:
                        raise ValidationError(
                            "This choice changed or no longer exists. Reload before saving."
                        )
                    return record_id
                record_id = new_id or str(uuid4())
                db.execute(
                    "INSERT INTO device_class_attribute_choices (id,attribute_definition_id,code,display_label,display_order) VALUES (?,?,?,?,?)",
                    [record_id, owner, *data],
                )
                return record_id
        except sqlite3.IntegrityError as e:
            raise translated(e) from None

    def delete_choice(self, owner, record_id, revision):
        try:
            with connect(self.path, write=True) as db:
                if (
                    db.execute(
                        "DELETE FROM device_class_attribute_choices WHERE attribute_definition_id=? AND id=? AND revision=?",
                        (owner, record_id, integer(revision, "revision", 1)),
                    ).rowcount
                    != 1
                ):
                    raise ValidationError(
                        "This choice changed or no longer exists. Reload before deleting."
                    )
        except sqlite3.IntegrityError as e:
            raise translated(e) from None
