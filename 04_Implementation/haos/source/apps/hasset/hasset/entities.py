"""Domain and definition owner commands and read-only entity queries."""

from datetime import UTC, datetime
from contextlib import nullcontext
import re
import sqlite3
from uuid import uuid4

from .asset_impact import snapshot_digest, verify_impact
from .catalogue import Catalogue, ValidationError, integer, text, translated
from .database import DATABASE_PATH, connect, read_snapshot
from .entity_impact import finish_entities, plan_entities, stage_entities
from .group_impact import DIRECT_EDGES

_DEFINITIONS = """SELECT d.*, r.code AS domain_code, r.revision AS domain_revision
    FROM expected_entity_definitions d JOIN domains r ON r.id=d.domain_id"""
_ENTITIES = """FROM expected_entities e JOIN expected_entity_identities i ON i.id=e.id
    JOIN expected_entity_definitions d ON d.id=i.definition_id
    JOIN physical_assets a ON a.id=e.asset_id
    JOIN models m ON m.id=d.model_id"""
_COLUMNS = """e.*, d.name,d.description,d.model_id,d.id AS definition_id,
    m.generated_identifier AS model_identifier,
    a.generated_identifier AS asset_identifier,a.display_name AS asset_name"""
_ENTITY_REGISTER = f"""SELECT {_COLUMNS}, m.manufacturer_id, m.device_class_id,
    'asset' AS source_type,a.generated_identifier AS source_identifier {_ENTITIES}
    UNION ALL
    SELECT g.id,NULL,g.expected_entity_id,g.revision,g.status,g.retired_at,
           g.display_name,g.description,NULL,NULL,NULL,NULL,g.display_name,
           NULL,NULL,'group',g.group_identifier FROM groups g"""
_PAGE_SIZE = 25


class EntityCatalogue:
    def __init__(self, path=DATABASE_PATH):
        self.path = path

    def definitions(self, model_id):
        with connect(self.path) as db:
            return db.execute(
                _DEFINITIONS + " WHERE d.model_id=? ORDER BY d.status,casefold(d.name),d.id",
                (model_id,),
            ).fetchall()

    def _definition(self, db, model_id, definition_id):
        row = db.execute(_DEFINITIONS + " WHERE d.id=? AND d.model_id=?",
                         (definition_id, model_id)).fetchone()
        if row is None:
            raise ValidationError("This Expected Entity Definition is unavailable for the Model.")
        return dict(row)

    def _definition_plan(self, db, submitted):
        model_id, definition_id, action = (submitted[k] for k in ("model_id", "definition_id", "action"))
        model = db.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
        if not model:
            raise ValidationError("This Model no longer exists.")
        current = self._definition(db, model_id, definition_id) if definition_id else None
        if action not in (("edit", "retire", "restore") if current else ("create",)):
            raise ValidationError("Choose an available definition action.")
        if current and current["revision"] != integer(submitted.get("revision"), "revision", 1):
            raise ValidationError("This definition changed in another session. Reload it before saving.")
        if current and (current["status"] == "retired") != (action == "restore"):
            raise ValidationError("Choose an action available for the definition’s current status.")

        if action in ("create", "edit"):
            name = text(submitted.get("name"), "name")
            description = text(submitted.get("description"), "description", True)
            suffix = submitted.get("suffix") or ""
            if suffix.isspace():
                suffix = ""
            if not re.fullmatch(r"(?:[a-z0-9_]*[a-z0-9])?", suffix):
                raise ValidationError("Use lowercase letters, digits and underscores. End with a letter or digit.", "suffix")
            domain = db.execute("SELECT * FROM domains WHERE id=?", (submitted.get("domain_id"),)).fetchone()
            if not domain:
                raise ValidationError("Select an existing Domain.", "domain_id")
            if db.execute(
                """SELECT 1 FROM expected_entity_definitions
                   WHERE model_id=? AND domain_id=? AND suffix=? AND id<>coalesce(?,'')""",
                (model_id, domain["id"], suffix, definition_id),
            ).fetchone():
                raise ValidationError("This Model already reserves the Domain and suffix combination.", "suffix")
            proposed = dict(id=definition_id or "new", model_id=model_id, status="active",
                            name=name, description=description, suffix=suffix, domain_id=domain["id"],
                            domain_code=domain["code"], domain_revision=domain["revision"])
        else:
            proposed = dict(current, status="retired" if action == "retire" else "active")
        command = {
            "kind": "definition", "model_id": model_id, "definition_id": definition_id,
            "action": action, "revision": current["revision"] if current else None,
            **{key: proposed[key] for key in ("name", "description", "domain_id", "suffix")},
        }
        cause = {"create": "definition_creation", "retire": "definition_retirement",
                 "restore": "definition_restoration", "edit": "identifier_impact"}[action]
        technical = action != "edit" or any(current[key] != proposed[key] for key in ("domain_id", "suffix"))
        plan = plan_entities(db, cause=cause, definition=proposed) if technical else None
        result = {"model": dict(model), "current": current, "proposed": proposed, "entities": plan}
        return command, result

    def _domain_plan(self, db, submitted):
        domain_id = submitted["domain_id"]
        current = db.execute("SELECT * FROM domains WHERE id=?", (domain_id,)).fetchone()
        proposed = Catalogue(self.path)._save_register(
            "domains", submitted["values"], domain_id, impact_db=db, preview=True,
        )
        if current["code"] == proposed["code"]:
            raise ValidationError("Save display details through the ordinary Domain form.")
        command = {"kind": "domain", "domain_id": domain_id, "values": {
            key: proposed[key] for key in ("code", "display_name", "description", "revision")
        }}
        result = {"current": dict(current), "proposed": proposed,
                  "entities": plan_entities(db, domain=proposed)}
        return command, result

    def preview(self, submitted, *, db=None):
        with read_snapshot(self.path, db=db) as db:
            command, result = self._plan(db, submitted)
        return {"command": command, "entity_plan": result["entities"],
                "digest": snapshot_digest(command, result)}

    def _plan(self, db, submitted):
        if submitted.get("kind") == "domain":
            return self._domain_plan(db, submitted)
        return self._definition_plan(db, submitted)

    def save_definition(self, submitted):
        """Write display-only edits or return a reviewable impact plan."""
        try:
            with connect(self.path, write=True) as db:
                command, result = self._definition_plan(db, submitted)
                if result["entities"] is not None:
                    return {"command": command, "entity_plan": result["entities"],
                            "digest": snapshot_digest(command, result)}
                self._write_definition(db, command, result, datetime.now(UTC).isoformat())
                return None
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def _write_definition(self, db, command, result, now, *, new_id=None):
        previous, row = result["current"], result["proposed"]
        action = command["action"]
        definition_id = row["id"] if previous else new_id or str(uuid4())
        revision = previous["revision"] + 1 if previous else 1
        if action == "create":
            db.execute(
                """INSERT INTO expected_entity_definitions (id,model_id,domain_id,name,suffix,description,status)
                   VALUES (?,?,?,?,?,?,'active')""",
                (definition_id, row["model_id"], row["domain_id"], row["name"], row["suffix"], row["description"]),
            )
        elif action == "edit":
            fields = ("domain_id", "name", "suffix", "description")
            if any(row[key] != previous[key] for key in fields):
                db.execute(
                    """UPDATE expected_entity_definitions SET domain_id=?,name=?,suffix=?,description=?,
                       revision=? WHERE id=?""", (*(row[key] for key in fields), revision, definition_id),
                )
        else:
            db.execute(
                "UPDATE expected_entity_definitions SET status=?,retired_at=?,revision=? WHERE id=?",
                (row["status"], now if action == "retire" else None, revision, definition_id),
            )
        if action != "edit":
            kind = {"create": "created", "retire": "retired", "restore": "restored"}[action]
            db.execute("INSERT INTO expected_entity_definition_events VALUES (?,?,?,?)",
                       (definition_id, revision, kind, now))
        return definition_id

    def commit(self, preview, *, db=None, new_id=None, entity_id_for=None):
        try:
            with (connect(self.path, write=True) if db is None else nullcontext(db)) as db:
                command, result = self._plan(db, preview["command"])
                plan = result["entities"]
                if snapshot_digest(command, result) != preview["digest"]:
                    raise ValidationError("This preview is stale. Review the recalculated change.")
                if plan is not None:
                    stage_entities(db, plan)
                now = datetime.now(UTC).isoformat()
                definition_id = None
                if command["kind"] == "domain":
                    Catalogue(self.path)._save_register(
                        "domains", command["values"], command["domain_id"], impact_db=db,
                    )
                else:
                    definition_id = self._write_definition(db, command, result, now, new_id=new_id)
                if plan is not None:
                    finish_entities(db, plan, definition_id=definition_id, now=now, entity_id_for=entity_id_for)
                    preview["observation_evidence"] = plan["groups"].get("observation_evidence")
                verify_impact(db)
                return definition_id
        except sqlite3.IntegrityError as error:
            raise translated(error) from None

    def options(self):
        with connect(self.path) as db:
            sources = {
                "manufacturer_id": "SELECT id,display_name AS label FROM manufacturers",
                "device_class_id": "SELECT id,display_name AS label FROM device_classes",
                "model_id": "SELECT id,generated_identifier AS label FROM models",
                "asset_id": "SELECT id,generated_identifier AS label FROM physical_assets",
                "domain": """SELECT code AS id,code AS label FROM domains
                    UNION SELECT substr(expected_entity_id,1,instr(expected_entity_id,'.')-1),
                                 substr(expected_entity_id,1,instr(expected_entity_id,'.')-1)
                    FROM expected_entity_identifiers""",
            }
            return {key: db.execute(sql + " ORDER BY label,id").fetchall() for key, sql in sources.items()}

    def list_entities(self, filters, *, db=None, count_only=False, with_count=False):
        clauses, params = [], []
        status = filters.get("status", "active")
        if status not in ("active", "retired", "all"):
            raise ValidationError("Choose Active, Retired or All.", "status")
        if status != "all":
            clauses.append("e.status=?")
            params.append(status)
        source_type = filters.get("source_type", "all")
        if source_type not in ("all", "asset", "group"):
            raise ValidationError("Choose All sources, Asset or Group.", "source_type")
        if source_type != "all":
            clauses.append("e.source_type=?")
            params.append(source_type)
        for field, column in {
            "manufacturer_id": "e.manufacturer_id", "device_class_id": "e.device_class_id",
            "model_id": "e.model_id", "asset_id": "e.asset_id",
            "domain": "substr(e.expected_entity_id,1,instr(e.expected_entity_id,'.')-1)",
        }.items():
            if filters.get(field):
                clauses.append(f"{column}=?")
                params.append(filters[field])
        query = filters.get("q", "").strip().casefold()
        if query:
            columns = ("e.expected_entity_id", "e.source_identifier", "e.asset_name", "e.name")
            clauses.append("(" + " OR ".join(f"instr(casefold(coalesce({col},'')),?)>0" for col in columns) + ")")
            params.extend([query] * len(columns))
        sort = {"id": "e.expected_entity_id", "asset": "e.source_identifier",
                "source": "e.source_identifier", "source_type": "e.source_type",
                "name": "casefold(e.name)", "status": "e.status"}.get(filters.get("sort"), "e.expected_entity_id")
        direction = "DESC" if filters.get("direction") == "desc" else "ASC"
        page = integer(filters.get("page", "1"), "page", 1)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with read_snapshot(self.path, db=db) as db:
            count = db.execute(f"SELECT count(*) FROM ({_ENTITY_REGISTER}) e{where}", params).fetchone()[0]
            if count_only:
                return count
            pages = max(1, (count + _PAGE_SIZE - 1) // _PAGE_SIZE)
            page = min(page, pages)
            rows = db.execute(
                f"""SELECT e.* FROM ({_ENTITY_REGISTER}) e{where}
                    ORDER BY {sort} {direction},e.source_type,e.id LIMIT ? OFFSET ?""",
                (*params, _PAGE_SIZE, (page - 1) * _PAGE_SIZE),
            ).fetchall()
        return (rows, page, pages, count) if with_count else (rows, page, pages)

    def get(self, entity_id):
        with connect(self.path) as db:
            db.execute("BEGIN")
            row = db.execute(f"SELECT {_COLUMNS} {_ENTITIES} WHERE e.id=?", (entity_id,)).fetchone()
            history = db.execute(
                "SELECT * FROM expected_entity_events WHERE entity_id=? ORDER BY event_revision DESC",
                (entity_id,),
            ).fetchall()
            if not row:
                return None
            containing = db.execute(DIRECT_EDGES + " WHERE m.asset_entity_id=? ORDER BY owner_identifier,m.id",
                                    (entity_id,)).fetchall()
            return dict(row, history=history, containing=containing)
