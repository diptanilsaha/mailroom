from itertools import batched
from uuid import UUID, uuid7

import frappe

DOCTYPE = "Mailing List Recipient"
BATCH_SIZE = 1000
REFERENCES = (("Version", "ref_doctype", "docname"), ("Comment", "reference_doctype", "reference_name"))


def execute() -> None:
    """Bulk-added recipients were named with a 10-character hash. They are renamed to uuid7, like
    every other recipient. Nothing links to a recipient by name, so only the rows themselves and
    their versions and comments change."""

    old_names = [name for name in frappe.get_all(DOCTYPE, pluck="name") if not is_uuid(name)]
    for batch in batched(old_names, BATCH_SIZE, strict=False):
        new_names = {old: str(uuid7()) for old in batch}
        frappe.db.bulk_update(
            DOCTYPE, {old: {"name": new} for old, new in new_names.items()}, update_modified=False
        )
        for doctype, doctype_field, name_field in REFERENCES:
            rows = frappe.get_all(
                doctype,
                {doctype_field: DOCTYPE, name_field: ["in", batch]},
                ["name", name_field],
            )
            frappe.db.bulk_update(
                doctype,
                {row.name: {name_field: new_names[row[name_field]]} for row in rows},
                update_modified=False,
            )


def is_uuid(name: str) -> bool:
    try:
        UUID(name)
    except ValueError:
        return False
    return True
