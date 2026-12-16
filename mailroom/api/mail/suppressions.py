"""The addresses the tenant's mail no longer goes to: a receiving server refused them for good."""

import frappe
from frappe import _

from mailroom.api.tenant import current_tenant, normalize_name, owned_page, tenant_api
from mailroom.mail_service.doctype.mail_suppression.mail_suppression import get_payloads

SUPPRESSION_PAGE_CAP = 500


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@tenant_api
def list_suppressions(search: str | None = None, start: int = 0, limit: int = 50) -> dict:
    """Newest bounce first; ``search`` matches the address."""

    names, total = owned_page(
        "Mail Suppression",
        search,
        start,
        limit,
        SUPPRESSION_PAGE_CAP,
        ("email",),
        order_by="bounced_at desc, name asc",
    )
    return {"items": get_payloads(names), "total": total}


@frappe.whitelist(methods=["DELETE"], allow_website_user=True)
@tenant_api
def remove_suppression(email: str) -> None:
    """Lets mail go to ``email`` again, as when its owner says the mailbox is back."""

    email = normalize_name(email)
    name = frappe.db.get_value("Mail Suppression", {"tenant": current_tenant().name, "email": email})
    if not name:
        frappe.throw(_("{0} is not suppressed.").format(email), frappe.DoesNotExistError)
    frappe.delete_doc("Mail Suppression", name, ignore_permissions=True)
    frappe.local.response["http_status_code"] = 204
