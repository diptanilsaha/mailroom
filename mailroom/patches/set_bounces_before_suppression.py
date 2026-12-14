import frappe


def execute() -> None:
    """A site that predates the setting suppresses on the first hard bounce, as it did before."""

    if not frappe.db.get_single_value("Mailroom Settings", "bounces_before_suppression"):
        frappe.db.set_single_value("Mailroom Settings", "bounces_before_suppression", 1)
