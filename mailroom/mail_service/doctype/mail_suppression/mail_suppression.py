# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import re
from datetime import datetime
from typing import NamedTuple
from uuid import uuid7

import frappe
from frappe.model.document import Document

from mailroom.mail_service.cluster import suppression
from mailroom.mail_service.doctype.mail_usage.mail_usage import get_mailboxes
from mailroom.mail_service.mail_usage import FAILED_EVENT, get_senders_by_address
from mailroom.utils import local_datetime, utc_iso

# RFC 3463 codes that say the address itself is dead. A policy refusal (5.7.x), a full mailbox or
# an expired message says nothing about the address, and suppressing it would lose good mail.
HARD_BOUNCE_CODES = {"5.1.1", "5.1.2", "5.1.3", "5.1.6", "5.1.10", "5.2.1"}
ENHANCED_CODE = re.compile(r"Enhanced code: (\d\.\d{1,3}\.\d{1,3})")
DETAILS_LENGTH = 1000


class MailSuppression(Document):
    """An address a receiving server refused for good, which the tenant's mail must not go to again."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    from typing import TYPE_CHECKING

    if TYPE_CHECKING:
        from frappe.types import DF

        bounced_at: DF.Datetime | None
        details: DF.SmallText | None
        email: DF.Data
        sender: DF.Data | None
        status_code: DF.Data | None
        tenant: DF.Link
    # end: auto-generated types

    def autoname(self) -> None:
        self.name = str(uuid7())

    def after_insert(self) -> None:
        self.sync_cluster()

    def after_delete(self) -> None:
        self.sync_cluster()

    def sync_cluster(self) -> None:
        """The cluster refuses the address at RCPT once its key is there (``cluster.suppression``)."""

        suppression.sync_after_commit(frappe.db.get_value("Mail Tenant", self.tenant, "stalwart_cluster"))


API_FIELDS = ("email", "sender", "status_code", "details", "bounced_at")


def get_payloads(names: list[str]) -> list[dict]:
    """The API form of suppressions ``names``, in that order."""

    rows = frappe.get_all("Mail Suppression", {"name": ("in", names)}, ["name", *API_FIELDS])
    by_name = {row.pop("name"): row for row in rows}
    return [{**by_name[name], "bounced_at": utc_iso(by_name[name].bounced_at)} for name in names]


def on_doctype_update() -> None:
    frappe.db.add_unique("Mail Suppression", ["tenant", "email"])


class Bounce(NamedTuple):
    email: str
    sender: str
    status_code: str
    details: str
    bounced_at: datetime | None


def parse_hard_bounce(event: dict) -> Bounce | None:
    """The bounce in a ``delivery.dsn-perm-fail`` event whose reply says the address is dead.

    Stalwart 0.16.27 puts the remote server's reply in ``details``, as ``Unexpected response for
    RCPT TO:<a@example.com>: Code: 550, Enhanced code: 5.1.1, Message: No such user``. A reply
    without an enhanced code is no proof either way, and is not a hard bounce.
    """

    data = event.get("data") or {}
    details = str(data.get("details") or "")
    match = ENHANCED_CODE.search(details)
    email = str(data.get("to") or "").strip().lower()
    if event.get("type") != FAILED_EVENT or not email or not match or match[1] not in HARD_BOUNCE_CODES:
        return None
    sender = str(data.get("from") or "").strip().lower()
    return Bounce(email, sender, match[1], details[:DETAILS_LENGTH], local_datetime(event.get("createdAt")))


def record_hard_bounces(server: frappe._dict, events: list[dict]) -> int:
    """Suppresses, for the sender's tenant, each address a hard bounce among ``events`` names, and
    returns how many it added. An address the tenant already suppresses keeps its first bounce."""

    bounces = [bounce for event in events if (bounce := parse_hard_bounce(event))]
    senders = get_senders_by_address(server.cluster, {bounce.sender for bounce in bounces})
    tenants = {
        mailbox: tenant for mailbox, (_limit, tenant, _cluster) in get_mailboxes(senders.values()).items()
    }
    added = 0
    for bounce in bounces:
        tenant = tenants.get(senders.get(bounce.sender))
        if not tenant or frappe.db.exists("Mail Suppression", {"tenant": tenant, "email": bounce.email}):
            continue
        frappe.get_doc({"doctype": "Mail Suppression", "tenant": tenant, **bounce._asdict()}).insert(
            ignore_permissions=True
        )
        added += 1
    return added
