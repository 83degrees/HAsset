"""Association identities and audit used only in the isolated staged copy."""

from itertools import chain

from .catalogue import ValidationError


def require_preview_copy(db):
    if not db.execute("SELECT 1 FROM staged_preview_copy WHERE id=1").fetchone():
        raise ValidationError("Create an isolated database copy for staged work.")


def links_available(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE name='staged_association_creates' AND type='table'").fetchone()


def create_link_store(db):
    # Target Entity UUIDs have their own identity space during staging. Keep
    # these creates off the legacy tables and inside the marked fixture copy.
    db.execute("""CREATE TABLE IF NOT EXISTS staged_association_creates (
        id TEXT PRIMARY KEY,
        copy_id INTEGER NOT NULL DEFAULT 1 CHECK(copy_id=1) REFERENCES staged_preview_copy(id),
        batch TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        generation TEXT NOT NULL,
        observed_kind TEXT NOT NULL,
        observed_id TEXT NOT NULL,
        target_kind TEXT NOT NULL,
        target_id TEXT NOT NULL,
        method TEXT NOT NULL CHECK(method IN ('manual','exact','derived')),
        evidence TEXT NOT NULL CHECK(json_valid(evidence)),
        reviewed_digest TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        CHECK((observed_kind='ha_device' AND target_kind='asset') OR
              (observed_kind='ha_entity' AND target_kind IN ('expected_entity','group'))),
        UNIQUE(observed_kind, observed_id),
        FOREIGN KEY(epoch,generation) REFERENCES ha_generations(epoch,id)
    ) STRICT""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS staged_association_entity_target
        ON staged_association_creates(target_kind,target_id) WHERE observed_kind='ha_entity'""")
    db.execute("CREATE INDEX IF NOT EXISTS staged_association_batch ON staged_association_creates(batch)")
    for event in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS staged_association_no_{event.lower()}
            BEFORE {event} ON staged_association_creates
            BEGIN SELECT RAISE(ABORT,'Staged association history is retained'); END""")


def apply_staged_links(db, snapshot, devices, entities, proposed=()):
    stored = db.execute("SELECT * FROM staged_association_creates") if links_available(db) else ()
    if not stored and not proposed:
        return
    for link in chain(stored, proposed):
        kind, target = link["target_kind"], link["target_id"]
        device = kind == "asset"
        records = devices if device else entities
        record = records[link["observed_id"]]
        if record["association_id"] is not None:
            raise ValidationError("A legacy association occupied a slot in the staged fixture.")
        updated = dict(record, association_id=link["id"])
        if device:
            updated["asset_id"] = target
        else:
            key = ("group" if kind == "group" else "entity", target)
            if key in snapshot.entity_links:
                raise ValidationError("A legacy association occupied a target slot in the staged fixture.")
            updated["group_id" if kind == "group" else "expected_uuid"] = target
            snapshot.entity_links[key] = updated
        records[updated["id"]] = updated
    for identity, record in entities.items():
        device = devices.get(record["device_id"])
        if device is not None and device["asset_id"] != record["device_asset_id"]:
            entities[identity] = dict(record, device_asset_id=device["asset_id"])
