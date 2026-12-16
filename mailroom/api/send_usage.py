"""Stalwart's usage WebHook: each node sends the messages it queued for signed-in senders, the
recipients it gave up on and the messages it stored in a mailbox, and Mailroom adds them to Mail
Usage. A gateway sends only the recipients it gave up on. Stalwart enforces the limits itself.
A recipient refused as a dead address also goes on the sender's tenant's Mail Suppression list.

The bearer is the calling server's Mailroom token, which the ``authenticate`` auth hook checks; the
server's cluster is the caller's. It is accepted whether telemetry is on or not.
"""

import frappe

from mailroom.api.telemetry import hook_api
from mailroom.mail_service import mail_usage
from mailroom.mail_service.doctype.mail_suppression.mail_suppression import record_hard_bounces


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@hook_api
def record(events: list) -> dict:
    """``{"events": [{id, createdAt, type, data}]}``. A failure answers 500, and Stalwart sends the
    batch again with the events that came after it."""

    # Before the usage: a batch it counted is marked seen, and a retry after a failure here would skip it.
    record_hard_bounces(frappe.local.stalwart_server, events)
    return {"counted": mail_usage.record_events(frappe.local.stalwart_server, events)}
