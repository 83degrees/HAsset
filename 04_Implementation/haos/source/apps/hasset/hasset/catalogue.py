"""Validated, revision-aware reference-register commands."""

from pathlib import Path
import re, sqlite3
from uuid import uuid4
from .database import DATABASE_PATH, REGISTER_TABLES, connect

CODE = re.compile(r"[a-z0-9]+")
REGISTER_LABELS = {
    "manufacturers": "Manufacturers",
    "device_classes": "Device classes",
    "controllers": "Controllers",
    "group_classes": "Group classes",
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
        if table not in REGISTER_TABLES:
            raise KeyError(table)
        data = [
            code(values.get("code")),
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
            with connect(self.path, write=True) as db:
                if record_id:
                    revision = integer(values.get("revision"), "revision", 1)
                    current = db.execute(
                        f"SELECT revision FROM {table} WHERE id=?", (record_id,)
                    ).fetchone()
                    if not current:
                        raise ValidationError("This record no longer exists.")
                    if current[0] != revision:
                        raise ValidationError(
                            "This record changed in another session. Reload it before saving."
                        )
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
                record_id = str(uuid4())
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
        data = [
            code(values.get("code")),
            text(values.get("display_name"), "display_name"),
            text(values.get("description"), "description", True),
            vt,
            int(values.get("is_required") or 0),
            classification,
            integer(values.get("display_order"), "display_order", 0),
            text(values.get("numeric_unit"), "numeric_unit", True),
        ]
        try:
            with connect(self.path, write=True) as db:
                if not db.execute(
                    "SELECT 1 FROM device_classes WHERE id=?", (owner,)
                ).fetchone():
                    raise ValidationError("The device class no longer exists.")
                if record_id:
                    rev = integer(values.get("revision"), "revision", 1)
                    result = db.execute(
                        "UPDATE device_class_attribute_definitions SET code=?,display_name=?,description=?,value_type=?,is_required=?,classification=?,display_order=?,numeric_unit=?,revision=revision+1 WHERE id=? AND device_class_id=? AND revision=?",
                        [*data, record_id, owner, rev],
                    )
                    if result.rowcount != 1:
                        raise ValidationError(
                            "This attribute changed or no longer exists. Reload before saving."
                        )
                    return record_id
                record_id = str(uuid4())
                db.execute(
                    "INSERT INTO device_class_attribute_definitions (id,device_class_id,code,display_name,description,value_type,is_required,classification,display_order,numeric_unit) VALUES (?,?,?,?,?,?,?,?,?,?)",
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
        data = [
            code(values.get("code")),
            text(values.get("display_label"), "display_label"),
            integer(values.get("display_order"), "display_order", 0),
        ]
        try:
            with connect(self.path, write=True) as db:
                if record_id:
                    rev = integer(values.get("revision"), "revision", 1)
                    result = db.execute(
                        "UPDATE device_class_attribute_choices SET code=?,display_label=?,display_order=?,revision=revision+1 WHERE id=? AND attribute_definition_id=? AND revision=?",
                        [*data, record_id, owner, rev],
                    )
                    if result.rowcount != 1:
                        raise ValidationError(
                            "This choice changed or no longer exists. Reload before saving."
                        )
                    return record_id
                record_id = str(uuid4())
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
