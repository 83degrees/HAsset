"""Analysis v2 worksheet names and literal header order."""


HEADERS = {
    "Workbook Information": (
        "Key", "Value",
    ),
    "Snapshot": (
        "Property", "Value",
    ),
    "Sheet Inventory": (
        "Logical Sheet", "Physical Sheet", "Part", "Data Rows",
    ),
    "Manufacturers": (
        "UUID", "Code", "Display Name", "Description", "Model Number Min", "Model Number Max",
    ),
    "Device Classes": (
        "UUID", "Code", "Display Name", "Description",
    ),
    "Model Attributes": (
        "UUID", "Device Class UUID", "Code", "Display Name", "Description", "Value Type", "Required",
        "Classification", "Display Order", "Numeric Unit", "Numeric Min", "Numeric Max",
    ),
    "Model Attribute Choices": (
        "UUID", "Attribute UUID", "Code", "Display Label", "Display Order",
    ),
    "Model Mask Components": (
        "Device Class UUID", "Mask UUID", "Position", "Component Kind", "Attribute UUID",
        "Separator Before", "Minimum Integer Width", "Boolean True Code", "Boolean False Code",
    ),
    "Asset Sequence Formats": (
        "Device Class UUID", "Separator", "Minimum Width",
    ),
    "Models": (
        "UUID", "Manufacturer UUID", "Device Class UUID", "Model Number", "Display Name", "Description",
        "Concurrent Integrations", "Generated Identifier",
    ),
    "Model Attribute Values": (
        "Model UUID", "Attribute UUID", "Choice UUID", "Value",
    ),
    "Domains": (
        "UUID", "Code", "Display Name", "Description",
    ),
    "Expected Entity Definitions": (
        "UUID", "Model UUID", "Domain UUID", "Suffix", "Name", "Description", "Status",
    ),
    "Group Classes": (
        "UUID", "Code", "Display Name", "Description",
    ),
    "Group Controllers": (
        "UUID", "Code", "Display Name", "Description",
    ),
    "Intended Integrations": (
        "UUID", "Code", "Display Name", "HA Integration Domain", "Status",
    ),
    "Model Integrations": (
        "Model UUID", "Intended Integration UUID",
    ),
    "Definition Integrations": (
        "Definition UUID", "Model UUID", "Intended Integration UUID",
    ),
    "Asset Integrations": (
        "Asset UUID", "Intended Integration UUID",
    ),
    "Expected Assets": (
        "Asset UUID", "Model UUID", "Sequence", "Identifier", "Display Name", "Serial Number", "Notes",
        "Status", "Intent Status",
    ),
    "Expected Entities": (
        "Owner Type", "Owner UUID", "Asset UUID", "Definition UUID", "Intended Integration UUID",
        "Domain UUID", "Domain", "Entity ID", "Expected Name", "Status", "Hold Reason",
    ),
    "Expected Groups": (
        "Group UUID", "Class UUID", "Controller UUID", "Domain UUID", "Class", "Controller", "Domain",
        "Technical ID", "Group Identifier", "Entity ID", "Display Name", "Description", "Status",
    ),
    "Expected Group Members": (
        "Edge UUID", "Group UUID", "Member Type", "Member UUID", "Member Entity ID", "Active",
    ),
    "Observed Integrations": (
        "Epoch", "Last Seen Generation", "Integration Record ID", "Domain", "Display Name",
        "Name Available", "Presence", "Configured Inclusion", "Scope",
    ),
    "Observed Entries": (
        "Epoch", "Generation", "Entry Key", "Integration Record ID", "Own Domain", "Presence", "Scope",
        "Coverage",
    ),
    "Observed Subentries": (
        "Epoch", "Generation", "Entry Key", "Subentry Key", "Presence", "Scope", "Coverage",
    ),
    "Observed Devices": (
        "Epoch", "Generation", "Device Record ID", "Registry Key", "Integration Record ID",
        "Own Domain", "Entry Key", "Subentry Key", "Evidence Source", "Name", "Manufacturer", "Model",
        "Area Record ID", "Presence", "Scope", "Coverage",
    ),
    "Observed Entities": (
        "Epoch", "Generation", "Entity Record ID", "Registry Key", "Entity ID", "Name",
        "Integration Record ID", "Own Domain", "Platform", "Entry Key", "Subentry Key",
        "Evidence Source", "Device Record ID", "Attached Device Key", "Area Record ID",
        "Disabled Status", "Hidden Status", "Presence", "Scope", "Coverage",
    ),
    "Observed Areas": (
        "Epoch", "Generation", "Area Record ID", "Name", "Presence", "Scope", "Coverage",
    ),
    "Observed Groups": (
        "Epoch", "Generation", "Group Observation ID", "Group Entity Record ID", "Group Entity ID",
        "Provenance", "Evidence Mode", "Presence", "Scope", "Coverage",
    ),
    "Observed Group Members": (
        "Epoch", "Generation", "Group Observation ID", "Observed Member Entity ID", "Member Resolution",
        "Member Entity Record ID", "Coverage",
    ),
    "Associations": (
        "Association UUID", "Association Type", "Expected Type", "Expected UUID", "Observed Type",
        "Observed Record ID", "Epoch", "Status", "Reason",
    ),
    "Coverage": (
        "Coverage Key", "Coverage Kind", "Epoch", "Generation", "Asset UUID",
        "Intended Integration UUID", "Actual Domain", "Expected Type", "Expected UUID", "Observed Type",
        "Observed Record ID", "State", "Scope", "Reason",
    ),
    "Coverage References": (
        "Coverage Key", "Reference Role", "Reference Type", "Reference ID", "Epoch",
    ),
    "Current Findings": (
        "Finding Key", "Result Kind", "Finding Type", "Detail", "Classification", "Disposition",
        "Epoch", "Generation", "Scope", "Coverage", "Freshness", "Captured At", "Reason",
        "Canonical Owner Type", "Canonical Owner UUID",
    ),
    "Finding References": (
        "Finding Key", "Reference Role", "Reference Type", "Reference ID", "Epoch",
    ),
    "Finding Operands": (
        "Finding Key", "Operand", "Expected", "Observed",
    ),
    "Acceptance Dispositions": (
        "Acceptance UUID", "Finding Key", "Epoch", "Comparison", "Disposition", "Reason",
        "Current Note",
    ),
    "Finding Counts": (
        "Count Scope", "Outstanding", "Accepted", "Context", "Total", "Affected Catalogue Records",
        "Unattributed Outstanding",
    ),
    "Acceptance Counts": (
        "Disposition", "Count",
    ),
}
