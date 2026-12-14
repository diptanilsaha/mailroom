"""Tenant sending review: a daily job flags an Active tenant whose bounce or complaint rate over the
last days is over the limits in Mailroom Settings, and mails the Server Alert Recipients once.

It only flags. An operator clears the flag, and the abuse policy (MAIL-06) decides what follows.
Mail Tenant holds the flag; the job judges a cleared tenant only on the days after it was cleared.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, get_url_to_form, getdate

from mailroom.mail_service.cluster.warmup import is_over_rate
from mailroom.mail_service.doctype.arf_report.arf_report import COMPLAINT_TYPES
from mailroom.mail_service.doctype.mail_usage.mail_usage import utc_today
from mailroom.mail_telemetry import alerts
from mailroom.utils import get_config, local_datetime, log_exception

FLAGGED = "Flagged"
REVIEW_FIELDS = ("name", "sending_review", "sending_review_cleared_on")
LIMITS = (
    "tenant_max_bounce_rate",
    "tenant_max_complaint_rate",
    "sending_review_window_days",
    "sending_review_min_sent",
)


@dataclass(frozen=True)
class SendingHealth:
    """What a tenant sent from ``start`` to ``end``, UTC days, and how much of it went wrong."""

    start: date
    end: date
    sent: int
    failed: int
    complaints: int

    @property
    def bounce_rate(self) -> float:
        return get_rate(self.failed, self.sent)

    @property
    def complaint_rate(self) -> float:
        return get_rate(self.complaints, self.sent)

    def get_crossed_limits(self, limits: dict) -> list[str]:
        """A line for each rate over its limit; none below the minimum volume."""

        if not self.sent or self.sent < cint(limits["sending_review_min_sent"]):
            return []
        checks = (
            (_("Bounce rate"), self.failed, self.bounce_rate, limits["tenant_max_bounce_rate"]),
            (_("Complaint rate"), self.complaints, self.complaint_rate, limits["tenant_max_complaint_rate"]),
        )
        return [
            _("{0} {1}% is over the limit of {2}%.").format(label, f"{rate:g}", f"{flt(limit):g}")
            for label, count, rate, limit in checks
            if is_over_rate(count, self.sent, limit)
        ]


def get_rate(count: int, sent: int) -> float:
    """``count`` as a percentage of ``sent``, to two places."""

    return flt(count * 100 / sent, 2) if sent else 0.0


def review_tenants() -> None:
    """Daily: flags each Active tenant over a limit. Each tenant is its own transaction, so one
    that fails holds no other back."""

    limits = dict(zip(LIMITS, get_config(LIMITS), strict=True))
    for row in frappe.get_all("Mail Tenant", {"status": "Active"}, REVIEW_FIELDS):
        if row.sending_review == FLAGGED:
            continue
        try:
            review_tenant(row, limits)
        except Exception:
            if not frappe.in_test:
                frappe.db.rollback()
            log_exception(f"Sending review of tenant {row.name} failed")
        if not frappe.in_test:
            frappe.db.commit()


def review_tenant(row: frappe._dict, limits: dict) -> None:
    end = utc_today() - timedelta(days=1)
    start = end - timedelta(days=cint(limits["sending_review_window_days"]) - 1)
    if row.sending_review_cleared_on:
        start = max(start, getdate(row.sending_review_cleared_on) + timedelta(days=1))
    health = get_sending_health(row.name, start, end)
    if crossed := health.get_crossed_limits(limits):
        flag_tenant(row.name, health, crossed)


def get_sending_health(tenant: str, start: date, end: date) -> SendingHealth:
    """The tenant's recipients sent and failed, from Mail Usage, and the ARF complaints (abuse,
    fraud) attributed to it that Mailroom received, over the UTC days from ``start`` to ``end``."""

    usage = frappe.qb.DocType("Mail Usage")
    sent, failed = (
        frappe.qb.from_(usage)
        .select(Sum(usage.sent), Sum(usage.failed))
        .where((usage.tenant == tenant) & (usage.date >= start) & (usage.date <= end))
        .run()[0]
    )
    complaints = frappe.db.count(
        "ARF Report",
        [
            ["tenant", "=", tenant],
            ["feedback_type", "in", COMPLAINT_TYPES],
            ["received_at", ">=", local_datetime(datetime.combine(start, time()))],
            ["received_at", "<", local_datetime(datetime.combine(end + timedelta(days=1), time()))],
        ],
    )
    return SendingHealth(start, end, cint(sent), cint(failed), complaints)


def flag_tenant(name: str, health: SendingHealth, crossed: list[str]) -> None:
    tenant = frappe.get_doc("Mail Tenant", name, for_update=True)
    tenant.update(
        {
            "sending_review": FLAGGED,
            "sending_review_reason": "\n".join(crossed),
            "sending_review_flagged_on": utc_today(),
            "sending_review_sent": health.sent,
            "sending_review_bounce_rate": health.bounce_rate,
            "sending_review_complaint_rate": health.complaint_rate,
        }
    )
    tenant.flags.flagged_by_sending_review = True
    tenant.save(ignore_permissions=True)
    notify_operators(tenant, health)


def notify_operators(tenant: Document, health: SendingHealth) -> None:
    """Mails the recipients; a mail that cannot go out is logged, and the flag stands."""

    recipients = alerts.get_recipients()
    if not recipients:
        return
    try:
        message = frappe.render_template(
            "templates/operator_emails/sending_review.html",
            {
                "tenant": tenant.title,
                "reason": tenant.sending_review_reason,
                "window": f"{health.start} to {health.end} (UTC)",
                "sent": health.sent,
                "failed": health.failed,
                "complaints": health.complaints,
                "link": get_url_to_form("Mail Tenant", tenant.name),
            },
        )
        frappe.sendmail(
            recipients=recipients,
            subject=f"[Mailroom] {tenant.title} flagged for sending review",
            message=message,
            inline_images=[alerts.get_icon()],
            reference_doctype="Mail Tenant",
            reference_name=tenant.name,
        )
    except Exception:
        log_exception(f"Sending review mail not sent for tenant {tenant.name}", tenant)
