import frappe

from mailroom.mail_service.tenancy.sending_review import LIMITS


def execute() -> None:
    """The Tenant Sending Review limits get their defaults on a site that predates them."""

    meta = frappe.get_meta("Mailroom Settings")
    for field in LIMITS:
        if not frappe.db.get_single_value("Mailroom Settings", field):
            frappe.db.set_single_value("Mailroom Settings", field, meta.get_field(field).default)
