"""Additive catalogue staging storage. No legacy rows are seeded or modified."""

from .entity_schema import _domain, _identifier, _uuid


def create_staged_catalogue_schema(db):
    for statement in (
        """CREATE TABLE staged_preview_copy (
            id INTEGER NOT NULL PRIMARY KEY CHECK(id=1)
        ) STRICT""",
        f"""CREATE TABLE staged_integrations (
            id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
            code TEXT NOT NULL UNIQUE CHECK(length(code) BETWEEN 1 AND 64
                AND instr(code,char(0))=0 AND code NOT GLOB '*[^a-z0-9]*'),
            name TEXT NOT NULL CHECK(name=trim(name) AND length(name)>0),
            domain TEXT NOT NULL CHECK({_domain('domain')}),
            active INTEGER NOT NULL CHECK(active IN (0,1)),
            UNIQUE(id,active)
        ) STRICT""",
        """CREATE UNIQUE INDEX staged_active_integration_domain
            ON staged_integrations(domain) WHERE active=1""",
        """CREATE TABLE staged_models (
            model_id TEXT NOT NULL PRIMARY KEY REFERENCES models(id),
            concurrent INTEGER NOT NULL CHECK(concurrent IN (0,1)),
            UNIQUE(model_id,concurrent)
        ) STRICT""",
        """CREATE TABLE staged_model_integrations (
            model_id TEXT NOT NULL REFERENCES staged_models(model_id),
            integration_id TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active=1),
            PRIMARY KEY(model_id,integration_id),
            FOREIGN KEY(integration_id,active) REFERENCES staged_integrations(id,active)
        ) STRICT""",
        """CREATE TABLE staged_definitions (
            definition_id TEXT NOT NULL PRIMARY KEY REFERENCES expected_entity_definitions(id),
            model_id TEXT NOT NULL REFERENCES staged_models(model_id),
            UNIQUE(definition_id,model_id)
        ) STRICT""",
        """CREATE TRIGGER staged_definition_owner_insert BEFORE INSERT ON staged_definitions
            WHEN NOT EXISTS(SELECT 1 FROM expected_entity_definitions
                WHERE id=NEW.definition_id AND model_id=NEW.model_id)
            BEGIN SELECT RAISE(ABORT,'Definition belongs to a different Model'); END""",
        """CREATE TRIGGER staged_definition_owner_update BEFORE UPDATE ON staged_definitions
            BEGIN SELECT RAISE(ABORT,'Staged definition ownership is immutable'); END""",
        """CREATE TABLE staged_definition_integrations (
            definition_id TEXT NOT NULL,
            model_id TEXT NOT NULL,
            integration_id TEXT NOT NULL,
            PRIMARY KEY(definition_id,integration_id),
            FOREIGN KEY(definition_id,model_id) REFERENCES staged_definitions(definition_id,model_id),
            FOREIGN KEY(model_id,integration_id) REFERENCES staged_model_integrations(model_id,integration_id)
        ) STRICT""",
        """CREATE TABLE staged_asset_selections (
            asset_id TEXT NOT NULL REFERENCES physical_asset_identities(id),
            model_id TEXT NOT NULL,
            integration_id TEXT NOT NULL,
            concurrent INTEGER NOT NULL,
            PRIMARY KEY(asset_id,integration_id),
            UNIQUE(asset_id,integration_id,concurrent),
            FOREIGN KEY(model_id,concurrent) REFERENCES staged_models(model_id,concurrent),
            FOREIGN KEY(model_id,integration_id) REFERENCES staged_model_integrations(model_id,integration_id)
        ) STRICT""",
        """CREATE UNIQUE INDEX staged_exclusive_asset_selection
            ON staged_asset_selections(asset_id) WHERE concurrent=0""",
        """CREATE TRIGGER staged_asset_owner_insert BEFORE INSERT ON staged_asset_selections
            WHEN NOT EXISTS(SELECT 1 FROM physical_assets
                WHERE id=NEW.asset_id AND model_id=NEW.model_id AND status='active')
            BEGIN SELECT RAISE(ABORT,'Selection requires an active Asset of this Model'); END""",
        """CREATE TRIGGER staged_asset_owner_update BEFORE UPDATE ON staged_asset_selections
            BEGIN SELECT RAISE(ABORT,'Replace staged selections through the planner'); END""",
        f"""CREATE TABLE staged_expected_entities (
            id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
            asset_id TEXT NOT NULL REFERENCES physical_asset_identities(id),
            definition_id TEXT NOT NULL REFERENCES expected_entity_definitions(id),
            integration_id TEXT NOT NULL REFERENCES staged_integrations(id),
            concurrent INTEGER NOT NULL CHECK(concurrent IN (0,1)),
            active INTEGER NOT NULL CHECK(active IN (0,1)),
            identifier TEXT NOT NULL UNIQUE CHECK(({_identifier('identifier')})
                OR identifier GLOB '__hasset_staged_rekey__*'),
            active_asset TEXT GENERATED ALWAYS AS (CASE WHEN active=1 THEN asset_id END),
            active_definition TEXT GENERATED ALWAYS AS (CASE WHEN active=1 THEN definition_id END),
            FOREIGN KEY(active_asset,integration_id,concurrent)
                REFERENCES staged_asset_selections(asset_id,integration_id,concurrent)
                DEFERRABLE INITIALLY DEFERRED,
            FOREIGN KEY(active_definition,integration_id)
                REFERENCES staged_definition_integrations(definition_id,integration_id)
                DEFERRABLE INITIALLY DEFERRED
        ) STRICT""",
        """CREATE UNIQUE INDEX staged_pair_anchor ON staged_expected_entities(asset_id,definition_id)
            WHERE concurrent=0""",
        """CREATE UNIQUE INDEX staged_representation_anchor
            ON staged_expected_entities(asset_id,definition_id,integration_id) WHERE concurrent=1""",
        *(
            f"""CREATE TRIGGER staged_active_entity_{event}
                BEFORE {action} ON staged_expected_entities
                WHEN NEW.active=1 AND NOT EXISTS(
                    SELECT 1 FROM staged_asset_selections selection
                    JOIN staged_definition_integrations cell
                      ON cell.model_id=selection.model_id AND cell.integration_id=selection.integration_id
                    WHERE selection.asset_id=NEW.asset_id AND selection.integration_id=NEW.integration_id
                      AND selection.concurrent=NEW.concurrent AND cell.definition_id=NEW.definition_id
                )
                BEGIN SELECT RAISE(ABORT,'Active staged entity requires matching selection and cell'); END"""
            for event, action in (("insert", "INSERT"), ("update", "UPDATE OF active,integration_id,concurrent"))
        ),
        f"""CREATE TABLE staged_commands (
            id TEXT NOT NULL PRIMARY KEY CHECK({_uuid('id')}),
            revision INTEGER NOT NULL UNIQUE CHECK(revision>0),
            reason TEXT NOT NULL CHECK(length(trim(reason))>0),
            intent TEXT NOT NULL CHECK(json_valid(intent)),
            occurred_at TEXT NOT NULL
        ) STRICT""",
        """CREATE TABLE staged_retired_asset_selections (
            command_id TEXT NOT NULL REFERENCES staged_commands(id),
            asset_id TEXT NOT NULL REFERENCES physical_asset_identities(id),
            integration_id TEXT NOT NULL REFERENCES staged_integrations(id),
            PRIMARY KEY(command_id,asset_id,integration_id)
        ) STRICT""",
        """CREATE TABLE staged_identity_events (
            command_id TEXT NOT NULL REFERENCES staged_commands(id),
            entity_id TEXT NOT NULL REFERENCES staged_expected_entities(id),
            old_state TEXT,
            new_state TEXT NOT NULL,
            PRIMARY KEY(command_id,entity_id)
        ) STRICT""",
        *(
            f"""CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table}
                BEGIN SELECT RAISE(ABORT,'Staged identity and history are retained'); END"""
            for table in ("staged_expected_entities", "staged_integrations", "staged_commands",
                          "staged_retired_asset_selections", "staged_identity_events")
            for action in (("DELETE",) if table in ("staged_expected_entities", "staged_integrations")
                           else ("UPDATE", "DELETE"))
        ),
        """CREATE TRIGGER staged_entity_immutable BEFORE UPDATE OF id,asset_id,definition_id
            ON staged_expected_entities
            BEGIN SELECT RAISE(ABORT,'Staged entity identity is immutable'); END""",
        """CREATE TRIGGER staged_integration_immutable BEFORE UPDATE OF id ON staged_integrations
            BEGIN SELECT RAISE(ABORT,'Staged integration identity is immutable'); END""",
    ):
        db.execute(statement)
