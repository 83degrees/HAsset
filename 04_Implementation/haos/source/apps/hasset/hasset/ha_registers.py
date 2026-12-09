"""Read observed registers and apply atomic local scope decisions."""

from datetime import UTC, datetime
from uuid import uuid4

from .catalogue import ValidationError
from .database import DATABASE_PATH, connect

_INTEGRATIONS = """
SELECT i.*, i.name AS display_name, i.native_key AS identifier,
       s.included AS flag, s.revision AS flag_revision,
       CASE WHEN i.epoch<>c.epoch THEN 'Historical'
            WHEN i.last_generation_id IS NOT c.current_generation_id THEN 'Missing'
            ELSE 'Present' END AS presence,
       CASE WHEN i.epoch<>c.epoch THEN 'Previous identity epoch'
            WHEN i.last_generation_id IS NOT c.current_generation_id THEN 'Missing'
            WHEN s.included=0 THEN 'Integration not included' ELSE 'In scope' END AS scope_reason,
       (SELECT count(*) FROM ha_devices WHERE integration_id=i.id
          AND last_generation_id=c.current_generation_id) AS device_count,
       (SELECT count(*) FROM ha_entities WHERE integration_id=i.id
          AND last_generation_id=c.current_generation_id) AS entity_count
FROM ha_integrations AS i JOIN ha_integration_scope AS s ON s.id=i.id
CROSS JOIN ha_refresh_control AS c
"""
_DEVICES = """
SELECT d.*, coalesce(d.name_by_user,d.name,d.native_key) AS display_name, d.native_key AS identifier,
       f.excluded AS flag,f.revision AS flag_revision,
       iscope.included AS integration_included,
       CASE WHEN d.native_area_id IS NOT NULL THEN da.name ELSE parea.name END AS resolved_area_name,
       CASE WHEN d.native_area_id IS NOT NULL THEN da.native_area_id ELSE parea.native_area_id END AS resolved_area_key,
       coalesce(d.native_area_id,pa.native_area_id) AS effective_area_key,
       CASE WHEN d.native_area_id IS NOT NULL THEN 'Device area'
            WHEN pa.native_area_id IS NOT NULL THEN 'Parent area' END AS effective_area_source,
       a.display_name AS linked_asset_name,
       i.name AS integration_name, i.native_key AS integration_key, entry.title AS entry_title,
       (i.id IS NULL
        OR (d.entry_key IS NOT NULL AND entry.id IS NULL)
        OR (d.parent_device_key IS NOT NULL AND pa.id IS NULL)) AS unresolved_link,
       pa.name AS parent_name, link.id AS association_id, link.asset_id,
       a.generated_identifier AS expected_identifier, a.display_name AS expected_name,
       CASE WHEN d.epoch<>c.epoch THEN 'Historical'
            WHEN d.last_generation_id IS NOT c.current_generation_id THEN 'Missing'
            ELSE 'Present' END AS presence,
       CASE WHEN d.epoch<>c.epoch THEN 'Previous identity epoch'
            WHEN d.last_generation_id IS NOT c.current_generation_id THEN 'Missing'
            WHEN d.entry_key IS NOT NULL AND d.entry_id IS NULL THEN 'Unresolved config entry'
            WHEN d.parent_device_key IS NOT NULL AND d.parent_device_id IS NULL THEN 'Unresolved parent device'
            WHEN i.id IS NULL THEN 'Integration unavailable'
            WHEN iscope.included=0 THEN 'Integration not included'
            WHEN f.excluded=1 THEN 'Device excluded' ELSE 'In scope' END AS scope_reason,
       CASE WHEN d.native_area_id IS NOT NULL THEN coalesce(da.name,d.native_area_id)
            ELSE coalesce(parea.name,pa.native_area_id) END AS area_display,
       CASE WHEN d.native_area_id IS NOT NULL THEN
              CASE WHEN da.name IS NULL THEN 'Unresolved device area' ELSE 'Device area' END
            WHEN pa.native_area_id IS NOT NULL THEN
              CASE WHEN parea.name IS NULL THEN 'Unresolved parent area' ELSE 'Parent area' END
       END AS area_source
FROM ha_devices AS d JOIN ha_device_exclusions AS f ON f.id=d.id
CROSS JOIN ha_refresh_control AS c
LEFT JOIN ha_config_entries AS entry ON entry.id=d.entry_id
LEFT JOIN ha_integrations AS i ON i.id=d.integration_id
LEFT JOIN ha_integration_scope AS iscope ON iscope.id=i.id
LEFT JOIN ha_devices AS pa ON pa.id=d.parent_device_id
LEFT JOIN ha_areas AS da ON da.generation_id=d.last_generation_id AND da.native_area_id=d.area_id
LEFT JOIN ha_areas AS parea ON parea.generation_id=pa.last_generation_id AND parea.native_area_id=pa.area_id
LEFT JOIN ha_device_associations AS link ON link.device_id=d.id
LEFT JOIN physical_assets AS a ON a.id=link.asset_id
"""
_ENTITIES = """
SELECT e.*, coalesce(group_evidence.effective_name,e.name,e.original_name,e.entity_id) AS display_name,
       e.entity_id AS identifier, group_evidence.effective_name AS group_effective_name,
       group_evidence.name_source AS group_name_source, group_evidence.producer AS group_producer,
       f.excluded AS flag,f.revision AS flag_revision,
       iscope.included AS integration_included, d.flag AS attached_device_excluded,
       d.presence AS attached_device_presence, d.asset_id AS device_asset_id,
       d.association_id AS device_association_id,
       coalesce(d.linked_asset_name,d.expected_identifier) AS device_asset_name,
       i.name AS integration_name, i.native_key AS integration_key, entry.title AS entry_title,
       coalesce(e.native_area_id,d.effective_area_key) AS effective_area_key,
       (i.id IS NULL
        OR (e.entry_key IS NOT NULL AND entry.id IS NULL)
        OR (e.device_key IS NOT NULL AND (d.id IS NULL OR d.last_generation_id IS NOT e.last_generation_id)))
          AS unresolved_link,
       d.display_name AS device_name,
       link.id AS association_id,link.expected_entity_id AS expected_uuid,link.group_id,
       coalesce(expected.expected_entity_id,g.expected_entity_id) AS expected_identifier,
       coalesce(definition.name,g.display_name) AS expected_name,
       CASE WHEN e.epoch<>c.epoch THEN 'Historical'
            WHEN e.last_generation_id IS NOT c.current_generation_id THEN 'Missing'
            ELSE 'Present' END AS presence,
       CASE WHEN e.epoch<>c.epoch THEN 'Previous identity epoch'
            WHEN e.last_generation_id IS NOT c.current_generation_id THEN 'Missing'
            WHEN e.entry_key IS NOT NULL AND e.entry_id IS NULL THEN 'Unresolved config entry'
            WHEN e.device_key IS NOT NULL AND (d.id IS NULL OR d.presence<>'Present') THEN 'Unresolved device'
            WHEN i.id IS NULL THEN 'Integration unavailable'
            WHEN iscope.included=0 THEN 'Integration not included'
            WHEN f.excluded=1 THEN 'Entity excluded'
            WHEN d.flag=1 THEN 'Attached device excluded' ELSE 'In scope' END AS scope_reason,
       CASE WHEN e.native_area_id IS NOT NULL THEN coalesce(ea.name,e.native_area_id)
            ELSE d.area_display END AS area_display,
       CASE WHEN e.native_area_id IS NOT NULL THEN
              CASE WHEN ea.name IS NULL THEN 'Unresolved entity area' ELSE 'Entity area' END
            ELSE d.area_source END AS area_source
FROM ha_entities AS e JOIN ha_entity_exclusions AS f ON f.id=e.id
CROSS JOIN ha_refresh_control AS c
LEFT JOIN ha_config_entries AS entry ON entry.id=e.entry_id
LEFT JOIN ha_integrations AS i ON i.id=e.integration_id
LEFT JOIN ha_integration_scope AS iscope ON iscope.id=i.id
LEFT JOIN device_register AS d ON d.id=e.device_id
LEFT JOIN ha_areas AS ea ON ea.generation_id=e.last_generation_id AND ea.native_area_id=e.area_id
LEFT JOIN ha_entity_associations AS link ON link.entity_id=e.id
LEFT JOIN expected_entities AS expected ON expected.id=link.expected_entity_id
LEFT JOIN expected_entity_identities AS owner ON owner.id=expected.id
LEFT JOIN expected_entity_definitions AS definition ON definition.id=owner.definition_id
LEFT JOIN groups AS g ON g.id=link.group_id
LEFT JOIN ha_group_observations AS group_evidence
    ON group_evidence.generation_id=c.current_generation_id AND group_evidence.epoch=e.epoch
   AND group_evidence.observation_id=e.id AND group_evidence.entity_id=e.entity_id
   AND e.last_generation_id=group_evidence.generation_id
"""
_QUERIES = {"integrations": _INTEGRATIONS, "devices": _DEVICES, "entities": _ENTITIES}
_FLAGS = {
    "integrations": ("ha_integration_scope", "included", "integration_id"),
    "devices": ("ha_device_exclusions", "excluded", "device_id"),
    "entities": ("ha_entity_exclusions", "excluded", "entity_id"),
}
_SORT = {"identifier": "identifier", "name": "display_name", "scope": "scope_reason", "presence": "presence"}
_PAGE_SIZE = 30


def _register(kind):
    return f"WITH device_register AS ({_DEVICES}), records AS ({_QUERIES[kind]})"


def observed(db, kind, identifier):
    return db.execute(
        _register(kind) + " SELECT * FROM records WHERE id=?", (identifier,)
    ).fetchone()


def reconciliation_observations(db, kind):
    """Return current-epoch records and any retained linked historical records."""
    return db.execute(
        _register(kind) + " SELECT * FROM records WHERE presence<>'Historical' OR association_id IS NOT NULL"
    )


def export_observations(db, kind):
    """Iterate active-epoch observations in stable identity order within an existing snapshot."""
    return db.execute(_register(kind) + " SELECT * FROM records WHERE presence<>'Historical' ORDER BY id")


_PRESENT = "presence='Present'"
_IN_SCOPE = "scope_reason='In scope'"
_FILTERS = {
    "integration": ("Integration key", "integration_key", ()),
    "area": ("Area key", "effective_area_key", ()),
    "association": ("Association", "association_id IS NOT NULL", ("Unassociated", "Associated")),
    "disabled": ("Registry disabled", "disabled_by IS NOT NULL", ("No", "Yes")),
    "hidden": ("Registry hidden", "hidden_by IS NOT NULL", ("No", "Yes")),
    "unresolved": (
        "Unresolved relations",
        "(unresolved_link OR coalesce(area_source LIKE 'Unresolved %',0))",
        ("No", "Yes"),
    ),
}


def observed_filters(kind):
    if kind == "integrations":
        return {}
    return {key: field for key, field in _FILTERS.items() if key != "hidden" or kind == "entities"}


def observed_filter_suggestions(db, kind):
    return {
        key: db.execute(
            _register(kind) + f" SELECT DISTINCT {column} FROM records WHERE {column} IS NOT NULL "
            f"ORDER BY {column} LIMIT 100"
        ).fetchall()
        for key, (_, column, choices) in observed_filters(kind).items() if not choices
    }


def present_scope_counts(db, kind):
    return db.execute(
        _register(kind) + f" SELECT count(*) FILTER (WHERE {_IN_SCOPE}), count(*) FROM records WHERE {_PRESENT}"
    ).fetchone()


def list_observed(db, kind, args, *, count_only=False):
    preset = args.get("preset", "current")
    if preset == "discovery" and kind != "integrations":
        filters = ["scope_reason='In scope'", "association_id IS NULL"]
    elif preset == "history":
        filters = ["presence='Historical'"]
    elif preset == "missing":
        filters = ["presence='Missing'"]
    else:
        filters = [_PRESENT]
    if (scope := args.get("scope")) in ("in", "out"):
        filters.append(_IN_SCOPE if scope == "in" else f"NOT ({_IN_SCOPE})")
    params = []
    if kind != "integrations" and (integration_id := args.get("integration_id")) and len(integration_id) == 36:
        filters.append("integration_id=?")
        params.append(integration_id)
    for key, (_, column, choices) in observed_filters(kind).items():
        value = args.get(key, "").strip()
        if choices and value in ("0", "1"):
            filters.append(f"({column})=?")
            params.append(int(value))
        elif not choices and value and len(value) <= 255:
            filters.append(f"{column}=?")
            params.append(value)
    if (query := args.get("q", "").strip()[:128]):
        columns = ("display_name", "identifier")
        if kind == "devices":
            columns += ("manufacturer", "model", "integration_name", "area_display")
        elif kind == "entities":
            columns += ("original_name", "integration_name", "device_name", "area_display")
        filters.append("(" + " OR ".join(
            f"instr(casefold(coalesce({column},'')),casefold(?))>0" for column in columns
        ) + ")")
        params.extend([query] * len(columns))
    where = " WHERE " + " AND ".join(filters)
    prefix = _register(kind)
    count = db.execute(prefix + " SELECT count(*) FROM records" + where, params).fetchone()[0]
    if count_only:
        return count
    try:
        page = max(1, int(args.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    page = min(page, max(1, (count + _PAGE_SIZE - 1) // _PAGE_SIZE))
    sort = _SORT.get(args.get("sort"), "display_name")
    direction = "DESC" if args.get("direction") == "desc" else "ASC"
    rows = db.execute(
        prefix + " SELECT * FROM records" + where
        + f" ORDER BY casefold({sort}) {direction}, id LIMIT ? OFFSET ?",
        (*params, _PAGE_SIZE, (page - 1) * _PAGE_SIZE),
    ).fetchall()
    return rows, page, max(1, (count + _PAGE_SIZE - 1) // _PAGE_SIZE), count


def _scope_counts(db):
    counts = []
    for kind in ("devices", "entities"):
        counts.append(db.execute(
            _register(kind) + " SELECT count(*) FROM records WHERE scope_reason='In scope'"
        ).fetchone()[0])
    return counts


def edit_scope(kind, selected, flag, path=DATABASE_PATH):
    """Commit a revision-checked selection and its audit events in one write."""
    if not selected or len(selected) > _PAGE_SIZE or flag not in (0, 1):
        raise ValidationError("Select at least one row and an available scope action.")
    if len({identifier for identifier, _ in selected}) != len(selected):
        raise ValidationError("A scope selection contains duplicate rows.")
    table, column, event_column = _FLAGS[kind]
    now = datetime.now(UTC).isoformat()
    with connect(path, write=True) as db:
        counts = _scope_counts(db)
        rows = []
        for identifier, revision in selected:
            record = observed(db, kind, identifier)
            if record is None or record["presence"] == "Historical" or record["flag_revision"] != revision:
                raise ValidationError("A selected row changed. Reload the register and review it again.")
            if record["flag"] != flag:
                rows.append(record)
        for record in rows:
            db.execute(
                f"UPDATE {table} SET {column}=?,revision=revision+1 WHERE id=?",
                (flag, record["id"]),
            )
            db.execute(
                f"""INSERT INTO ha_scope_events(id,occurred_at,previous_value,resulting_value,{event_column})
                    VALUES (?,?,?,?,?)""",
                (str(uuid4()), now, record["flag"], flag, record["id"]),
            )
        deltas = tuple(after - before for before, after in zip(counts, _scope_counts(db), strict=True))
    return len(rows), deltas


def observation_history(db, kind, identifier):
    column = _FLAGS[kind][2]
    association = f"""
        UNION ALL SELECT id,occurred_at,'Association ' || action,generation_id
        FROM ha_association_events WHERE {column}=?
    """ if kind != "integrations" else ""
    args = (identifier,) * (3 if association else 2)
    return db.execute(
        f"""SELECT id,occurred_at,kind AS event,generation_id
            FROM ha_observation_events WHERE {column}=?
            UNION ALL SELECT id,occurred_at,'Scope changed',NULL
            FROM ha_scope_events WHERE {column}=? {association}
            ORDER BY occurred_at DESC,id LIMIT 100""",
        args,
    ).fetchall()


def observation_details(db, kind, row):
    if kind == "integrations":
        return {
            "entries": db.execute(
                """SELECT title,native_key FROM ha_config_entries
                   WHERE integration_id=? AND last_generation_id=? ORDER BY title,native_key""",
                (row["id"], row["last_generation_id"]),
            ).fetchall(),
        }
    if kind == "devices":
        return {
            "children": db.execute(
                _register("devices") + " SELECT id,identifier,display_name,presence FROM records"
                " WHERE parent_device_id=? ORDER BY identifier LIMIT 100", (row["id"],)
            ).fetchall(),
            "entities": db.execute(
                _register("entities") + " SELECT id,identifier,display_name,presence FROM records"
                " WHERE device_id=? ORDER BY identifier LIMIT 100", (row["id"],)
            ).fetchall(),
        }
    group = db.execute(
        """SELECT id,coverage,provenance,producer,effective_name,name_source FROM ha_group_observations
           WHERE generation_id=? AND observation_id=?""",
        (row["last_generation_id"], row["id"]),
    ).fetchone()
    members = db.execute(
        """SELECT member_entity_id,member_observation_id FROM ha_group_members
           WHERE group_id=? ORDER BY member_entity_id""",
        (group["id"],),
    ).fetchall() if group is not None else ()
    return {"group": group, "members": members}


def catalogue_links(path, kind, identifier, status, expected_identifier=None):
    if kind == "asset":
        register, field = "devices", "asset_id"
    else:
        register, field = "entities", "group_id" if kind == "group" else "expected_uuid"
    with connect(path) as db:
        rows = db.execute(
            _register(register) + f" SELECT * FROM records WHERE {field}=? ORDER BY identifier,id",
            (identifier,),
        ).fetchall()
        return [
            dict(row, register=register, link_status=(
                "Expected record retired" if status != "active" else
                row["scope_reason"] if row["scope_reason"] != "In scope" else
                "Domain differs" if expected_identifier and kind != "asset" and (
                    expected_identifier.partition(".")[0] != row["identifier"].partition(".")[0]
                ) else "Eligible"
            ))
            for row in rows
        ]
