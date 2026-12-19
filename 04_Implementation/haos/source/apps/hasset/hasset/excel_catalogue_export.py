
"""Project the expected catalogue into version 1 workbook rows."""

from .database import connect, read_snapshot, table_is_activated
from .excel_format import CATALOGUE_HEADERS, CATALOGUE_V2_HEADERS, TARGET_FORMAT_VERSION, WorkbookError, encode_field
from .excel_workbooks import write_catalogue
from .staged_catalogue import retained_selection_rows


def _register(table, extra=""):
    return f"""
        SELECT id, NULL, code, display_name, description {extra}
        FROM {table} ORDER BY code, id
    """


_QUERIES = {
    "Manufacturers": _register("manufacturers", ", model_number_min, model_number_max"),
    "Device Classes": _register("device_classes"),
    "Model Attributes": """
        SELECT a.id, NULL, 'code:' || d.code, a.code, a.display_name, a.description,
               a.value_type, CASE a.is_required WHEN 1 THEN 'Yes' ELSE 'No' END,
               a.classification, a.display_order, a.numeric_unit, a.numeric_min, a.numeric_max
        FROM device_class_attribute_definitions AS a
        JOIN device_classes AS d ON d.id=a.device_class_id
        ORDER BY d.code, a.display_order, a.id
    """,
    "Model Attribute Choices": """
        SELECT c.id, NULL, 'attribute(code:' || d.code || ',' || a.code || ')',
               c.code, c.display_label, c.display_order
        FROM device_class_attribute_choices AS c
        JOIN device_class_attribute_definitions AS a ON a.id=c.attribute_definition_id
        JOIN device_classes AS d ON d.id=a.device_class_id
        ORDER BY d.code, a.display_order, c.display_order, c.id
    """,
    "Model Mask Components": """
        SELECT 'code:' || d.code, m.id, c.position, c.component_kind,
               'attribute(code:' || d.code || ',' || a.code || ')',
               CASE c.separator_before WHEN '_' THEN 'Underscore' ELSE 'None' END,
               c.minimum_integer_width, c.boolean_true_code, c.boolean_false_code
        FROM device_class_model_mask_components AS c
        JOIN device_class_model_masks AS m ON m.id=c.mask_id
        JOIN device_classes AS d ON d.id=m.device_class_id
        LEFT JOIN device_class_attribute_definitions AS a ON a.id=c.attribute_definition_id
        ORDER BY d.code, c.position
    """,
    "Asset Sequence Formats": """
        SELECT d.id, 'code:' || d.code, CASE f.separator WHEN '_' THEN 'Underscore' ELSE 'None' END,
               f.minimum_width
        FROM device_class_asset_sequence_formats AS f
        JOIN device_classes AS d ON d.id=f.device_class_id
        ORDER BY d.code, d.id
    """,
    "Models": """
        SELECT m.id, NULL, 'code:' || n.code, 'code:' || d.code, m.model_number,
               m.display_name, m.description, m.generated_identifier
        FROM models AS m
        JOIN manufacturers AS n ON n.id=m.manufacturer_id
        JOIN device_classes AS d ON d.id=m.device_class_id
        ORDER BY m.generated_identifier, m.id
    """,
    "Model Attribute Values": """
        SELECT m.id, 'id:' || m.generated_identifier,
               'attribute(code:' || d.code || ',' || a.code || ')',
               coalesce(v.text_value, v.number_value,
                        CASE v.boolean_value WHEN 1 THEN 'Yes' WHEN 0 THEN 'No' END,
                        'choice(attribute(code:' || d.code || ',' || a.code || '),' || c.code || ')')
        FROM model_attribute_values AS v
        JOIN models AS m ON m.id=v.model_id
        JOIN device_class_attribute_definitions AS a ON a.id=v.attribute_definition_id
        JOIN device_classes AS d ON d.id=a.device_class_id
        LEFT JOIN device_class_attribute_choices AS c ON c.id=v.choice_id
        ORDER BY m.generated_identifier, a.display_order, a.id
    """,
    "Domains": _register("domains"),
    "Expected Entity Definitions": """
        SELECT e.id, NULL, 'id:' || m.generated_identifier, 'code:' || d.code, e.suffix,
               e.name, e.description, e.status
        FROM expected_entity_definitions AS e
        JOIN models AS m ON m.id=e.model_id
        JOIN domains AS d ON d.id=e.domain_id
        ORDER BY m.generated_identifier, d.code, e.suffix, e.id
    """,
    "Physical Assets": """
        SELECT a.id, NULL, 'id:' || m.generated_identifier, a.sequence, a.display_name,
               a.serial_number, a.location, a.notes, a.generated_identifier, a.status
        FROM physical_assets AS a JOIN models AS m ON m.id=a.model_id
        ORDER BY m.generated_identifier, a.sequence, a.id
    """,
    "Group Classes": _register("group_classes"),
    "Group Controllers": _register("controllers"),
    "Groups": """
        SELECT g.id, NULL, 'code:' || c.code, 'code:' || r.code, 'code:' || d.code,
               g.technical_id, g.display_name, g.description, g.group_identifier, g.expected_entity_id, g.status
        FROM groups AS g
        JOIN group_classes AS c ON c.id=g.group_class_id
        JOIN controllers AS r ON r.id=g.controller_id
        JOIN domains AS d ON d.id=g.domain_id
        ORDER BY g.group_identifier, g.id
    """,
    "Group Memberships": """
        SELECT e.id, 'id:' || g.group_identifier,
               CASE e.member_type WHEN 'group' THEN 'Group' ELSE 'Entity' END,
               'id:' || coalesce(member_group.group_identifier, member_entity.expected_entity_id)
        FROM group_memberships AS e
        JOIN groups AS g ON g.id=e.owner_group_id
        LEFT JOIN groups AS member_group ON member_group.id=e.member_group_id
        LEFT JOIN expected_entities AS member_entity ON member_entity.id=e.asset_entity_id
        ORDER BY g.group_identifier, e.member_type, 4, e.id
    """,
}


def catalogue_rows(db, *, escaped=True):
    return {name: _catalogue_rows(db, query, escaped) for name, query in _QUERIES.items()}


def _catalogue_rows(db, query, escaped):
    for row in db.execute(query):
        cells = (str(value) if value is not None else None for value in row)
        yield (None, *(map(encode_field, cells) if escaped else cells))


def export_catalogue(database_path):
    with connect(database_path) as db:
        db.execute("BEGIN")
        if table_is_activated(db):
            raise WorkbookError("catalogue.mode", "Catalogue mode changed. Open the current Catalogue profile.")
        return write_catalogue(catalogue_rows(db))


def export_active_catalogue(database_path):
    with read_snapshot(database_path) as db:
        if not table_is_activated(db):
            raise WorkbookError("catalogue.mode", "Catalogue v2 requires an activated catalogue.")
        concurrency = dict(db.execute("SELECT model_id,concurrent FROM staged_models"))
        selection_rows = list(retained_selection_rows(db))
        selections = {asset for asset, _ in selection_rows}
        asset_models = dict(db.execute("SELECT id,model_id FROM physical_assets"))
        eligible = {row[0] for row in db.execute("""SELECT DISTINCT i.model_id
            FROM staged_definition_integrations i JOIN expected_entity_definitions d ON d.id=i.definition_id
            WHERE d.status='active'""")}
        result = {}
        for name, rows in catalogue_rows(db).items():
            result[name] = []
            for raw in rows:
                row = dict(zip(CATALOGUE_HEADERS[name], raw, strict=True))
                if name == "Models":
                    flag = concurrency.get(row["UUID"])
                    row["Concurrent Integrations"] = "Yes" if flag == 1 else "No" if flag == 0 else None
                if name == "Physical Assets":
                    model = asset_models[row["UUID"]]
                    if row["Status"] == "retired":
                        row["Intent Status"] = "resolved" if row["UUID"] in selections else "not_applicable"
                    else:
                        row["Intent Status"] = ("not_applicable" if model not in eligible
                                                else "resolved" if row["UUID"] in selections else "unresolved")
                result[name].append(tuple(row.get(field) for field in CATALOGUE_V2_HEADERS[name]))
        result["Intended Integrations"] = [(None, *row) for row in db.execute("""
            SELECT id,NULL,code,name,domain,CASE active WHEN 1 THEN 'active' ELSE 'retired' END
            FROM staged_integrations ORDER BY id""")]
        for name, query in {
            "Model Integrations": "SELECT model_id,integration_id FROM staged_model_integrations",
            "Definition Integrations": "SELECT definition_id,integration_id FROM staged_definition_integrations",
        }.items():
            result[name] = [(None, f"uuid:{owner}", f"uuid:{target}") for owner, target in db.execute(query + " ORDER BY 1,2")]
        result["Asset Integrations"] = [(None, f"uuid:{owner}", f"uuid:{target}") for owner, target in selection_rows]
        result["Generated Expected Entities"] = [tuple(row) for row in db.execute("""
            SELECT 'Entity',e.id,e.asset_id,i.definition_id,s.integration_id,e.expected_entity_id,e.status,NULL
            FROM expected_entities e JOIN expected_entity_identities i ON i.id=e.id
            LEFT JOIN staged_expected_entities s ON s.id=e.id
            UNION ALL SELECT 'Group',id,NULL,NULL,NULL,expected_entity_id,status,NULL FROM groups ORDER BY 1,2
        """)]
        return write_catalogue(result, version=TARGET_FORMAT_VERSION)
