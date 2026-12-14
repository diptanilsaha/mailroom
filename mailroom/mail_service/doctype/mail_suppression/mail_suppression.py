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
from mailroom.mail_service.mail_usage import FAILED_EVENT, forget_seen, get_senders_by_address, mark_seen
from mailroom.utils import local_datetime, utc_iso

# RFC 3463 codes that say the address itself is dead. A policy refusal (5.7.x), a full mailbox or
# an expired message says nothing about the address, and suppressing it would lose good mail.
HARD_BOUNCE_CODES = {"5.1.1", "5.1.2", "5.1.3", "5.1.6", "5.1.10", "5.2.1"}
ENHANCED_CODE = re.compile(r"Enhanced code: (\d\.\d{1,3}\.\d{1,3})")
DETAILS_LENGTH = 1000


class MailSuppression(Document):
    """An address a receiving server refused for good. Once its bounces reach the limit in Mailroom
    Settings, the tenant's mail must not go to it again."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    from typing import TYPE_CHECKING

    if TYPE_CHECKING:
        from frappe.types import DF

        bounce_count: DF.Int
        bounced_at: DF.Datetime | None
        details: DF.SmallText | None
        email: DF.Data
        last_bounced_at: DF.Datetime | None
        sender: DF.Data | None
        status_code: DF.Data | None
        tenant: DF.Link
    # end: auto-generated types

    def autoname(self) -> None:
        self.name = str(uuid7())

    @property
    def is_suppressed(self) -> bool:
        return self.bounce_count >= suppression.get_bounce_limit()

    def on_update(self) -> None:
        if self.is_suppressed and self.has_value_changed("bounce_count"):
            self.sync_cluster()

    def after_delete(self) -> None:
        if self.is_suppressed:
            self.sync_cluster()

    def sync_cluster(self) -> None:
        """The cluster refuses the address at RCPT once its key is there (``cluster.suppression``)."""

        suppression.sync_after_commit(frappe.db.get_value("Mail Tenant", self.tenant, "stalwart_cluster"))


API_FIELDS = ("email", "sender", "status_code", "details", "bounced_at", "bounce_count", "last_bounced_at")


def get_payloads(names: list[str]) -> list[dict]:
    """The API form of suppressions ``names``, in that order."""

    rows = frappe.get_all("Mail Suppression", {"name": ("in", names)}, ["name", *API_FIELDS])
    by_name = {row.pop("name"): row for row in rows}
    limit = suppression.get_bounce_limit()
    return [payload(by_name[name], limit) for name in names]


def payload(row: frappe._dict, limit: int) -> dict:
    times = {field: utc_iso(row[field]) for field in ("bounced_at", "last_bounced_at")}
    return {**row, **times, "is_suppressed": row.bounce_count >= limit}


def on_doctype_update() -> None:
    frappe.db.add_unique("Mail Suppression", ["tenant", "email"])


class Bounce(NamedTuple):
    key: str  # the same when a later batch brings the event again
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
    if event.get("type") != FAILED_EVENT or not email or not data.get("queueId"):
        return None
    if not match or match[1] not in HARD_BOUNCE_CODES:
        return None
    sender = str(data.get("from") or "").strip().lower()
    key = f"bounce:{data['queueId']}:{email}"
    bounced_at = local_datetime(event.get("createdAt"))
    return Bounce(key, email, sender, match[1], details[:DETAILS_LENGTH], bounced_at)


def record_hard_bounces(server: frappe._dict, events: list[dict]) -> int:
    """Counts each hard bounce among ``events`` against its address on the sender's tenant's list,
    and returns how many it counted. A bounce a later batch brings again counts once, unless this
    transaction rolls back."""

    bounces = [bounce for event in events if (bounce := parse_hard_bounce(event))]
    senders = get_senders_by_address(server.cluster, {bounce.sender for bounce in bounces})
    tenants = {
        mailbox: tenant for mailbox, (_limit, tenant, _cluster) in get_mailboxes(senders.values()).items()
    }
    owned = [(tenant, bounce) for bounce in bounces if (tenant := tenants.get(senders.get(bounce.sender)))]
    is_new = mark_seen(server.name, [bounce.key for _tenant, bounce in owned])
    fresh = [pair for pair, new in zip(owned, is_new, strict=True) if new]
    keys = [bounce.key for _tenant, bounce in fresh]
    frappe.db.after_rollback.add(lambda: forget_seen(server.name, keys))  # the retried batch counts them
    for tenant, bounce in fresh:
        add_bounce(tenant, bounce)
    return len(fresh)


def add_bounce(tenant: str, bounce: Bounce) -> None:
    """The address's first bounce is kept; a later one only counts."""

    name = frappe.db.get_value("Mail Suppression", {"tenant": tenant, "email": bounce.email})
    if name:
        doc = frappe.get_doc("Mail Suppression", name)
        doc.bounce_count += 1
        doc.last_bounced_at = bounce.bounced_at
        doc.save(ignore_permissions=True)
        return
    fields = bounce._asdict()
    del fields["key"]
    row = {"doctype": "Mail Suppression", "tenant": tenant, "last_bounced_at": bounce.bounced_at, **fields}
    frappe.get_doc(row).insert(ignore_permissions=True)
