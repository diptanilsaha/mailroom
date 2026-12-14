"""Tenant sending review: the daily job flags an Active tenant whose bounce or complaint rate is over
the limits, mails the operators once, and leaves clearing the flag to them."""

from datetime import datetime, time, timedelta
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from mailroom.mail_service.doctype.mail_usage.mail_usage import utc_today
from mailroom.mail_service.tenancy import sending_review
from mailroom.mail_service.tenancy.sending_review import SendingHealth, get_sending_health
from mailroom.mail_service.tests.fixtures import (
    activate_cluster,
    configure_settings,
    error_log_count,
    make_cluster,
    make_tenant,
)
from mailroom.patches import set_sending_review_defaults
from mailroom.utils import local_datetime

LIMITS = {
    "tenant_max_bounce_rate": 5,
    "tenant_max_complaint_rate": 0.3,
    "sending_review_window_days": 7,
    "sending_review_min_sent": 500,
}
OPERATOR = "ops@example.test"


def health(sent: int, failed: int = 0, complaints: int = 0) -> SendingHealth:
    return SendingHealth(utc_today(), utc_today(), sent, failed, complaints)


class TestSendingHealth(IntegrationTestCase):
    def test_a_rate_counts_only_over_its_limit(self) -> None:
        self.assertEqual(health(500, failed=25).get_crossed_limits(LIMITS), [])  # 5% is not over
        self.assertEqual(
            health(500, failed=26).get_crossed_limits(LIMITS), ["Bounce rate 5.2% is over the limit of 5%."]
        )
        self.assertEqual(health(500, complaints=1).get_crossed_limits(LIMITS), [])  # 0.2%
        self.assertEqual(len(health(500, failed=26, complaints=2).get_crossed_limits(LIMITS)), 2)
        self.assertEqual(health(800, complaints=3).complaint_rate, 0.38)

    def test_a_tenant_under_the_minimum_volume_or_without_mail_is_not_judged(self) -> None:
        self.assertEqual(health(499, failed=499, complaints=499).get_crossed_limits(LIMITS), [])
        self.assertEqual(health(0).get_crossed_limits({**LIMITS, "sending_review_min_sent": 0}), [])
        self.assertEqual((health(0).bounce_rate, health(0).complaint_rate), (0.0, 0.0))


class SendingReviewTestCase(IntegrationTestCase):
    def setUp(self) -> None:
        configure_settings(**LIMITS, telemetry_alert_recipients=OPERATOR)
        self.cluster = activate_cluster(make_cluster())
        self.tenant = make_tenant(self.cluster, "review.frappe.test")
        self.other = make_tenant(self.cluster, "other.frappe.test")
        self.yesterday = utc_today() - timedelta(days=1)
        self.mails = self.enterContext(patch("mailroom.mail_service.tenancy.sending_review.frappe.sendmail"))

    def tearDown(self) -> None:
        for tenant in (self.tenant, self.other):
            frappe.db.delete("Mail Usage", {"tenant": tenant.name})
            frappe.db.delete("ARF Report", {"tenant": tenant.name})

    def add_usage(self, tenant, days_ago: int, sent: int, failed: int = 0, account: str = "news") -> None:
        day = utc_today() - timedelta(days=days_ago)
        usage = {
            "doctype": "Mail Usage",
            "name": frappe.generate_hash(),
            "account_type": "Mail Account",
            "account": f"{account}@{tenant.title}",
            "tenant": tenant.name,
            "cluster": self.cluster.name,
            "date": day,
            "sent": sent,
            "failed": failed,
        }
        frappe.get_doc(usage).db_insert()

    def add_complaint(self, tenant, days_ago: int, feedback_type: str = "abuse") -> None:
        received_at = datetime.combine(utc_today() - timedelta(days=days_ago), time(12))
        report = {
            "doctype": "ARF Report",
            "name": frappe.generate_hash(),
            "tenant": tenant.name,
            "feedback_type": feedback_type,
            "received_at": local_datetime(received_at),
        }
        frappe.get_doc(report).db_insert()

    def mails_about(self, tenant) -> list:
        return [call for call in self.mails.call_args_list if call.kwargs["reference_name"] == tenant.name]


class TestSendingHealthWindow(SendingReviewTestCase):
    def test_usage_counts_the_tenants_days_in_the_window(self) -> None:
        start = self.yesterday - timedelta(days=6)
        self.add_usage(self.tenant, 1, 100, failed=5)
        self.add_usage(self.tenant, 1, 50, failed=1, account="sales")
        self.add_usage(self.tenant, 7, 200, failed=10)
        self.add_usage(self.tenant, 0, 1000, failed=500)  # today is not over yet
        self.add_usage(self.tenant, 8, 1000, failed=500)  # before the window
        self.add_usage(self.other, 1, 1000, failed=500)
        found = get_sending_health(self.tenant.name, start, self.yesterday)
        self.assertEqual((found.sent, found.failed), (350, 16))

    def test_complaints_count_abuse_and_fraud_of_the_tenant_in_the_window(self) -> None:
        start = self.yesterday - timedelta(days=6)
        self.add_complaint(self.tenant, 1)
        self.add_complaint(self.tenant, 7, "fraud")
        for feedback_type in ("not-spam", "auth-failure", "virus", "other"):
            self.add_complaint(self.tenant, 1, feedback_type)
        self.add_complaint(self.tenant, 0)
        self.add_complaint(self.tenant, 8)
        self.add_complaint(self.other, 1)
        self.assertEqual(get_sending_health(self.tenant.name, start, self.yesterday).complaints, 2)

    def test_an_empty_window_has_nothing(self) -> None:
        found = get_sending_health(self.tenant.name, self.yesterday - timedelta(days=6), self.yesterday)
        self.assertEqual((found.sent, found.failed, found.complaints), (0, 0, 0))


class TestReviewTenants(SendingReviewTestCase):
    def test_a_tenant_over_a_limit_is_flagged_and_the_operators_mailed_once(self) -> None:
        self.add_usage(self.tenant, 2, 1000, failed=60)
        self.add_complaint(self.tenant, 3)
        self.add_usage(self.other, 2, 1000, failed=50)  # at the limit, not over
        sending_review.review_tenants()

        tenant = self.tenant.reload()
        self.assertEqual(tenant.sending_review, "Flagged")
        self.assertEqual(tenant.sending_review_reason, "Bounce rate 6% is over the limit of 5%.")
        self.assertEqual(str(tenant.sending_review_flagged_on), str(utc_today()))
        self.assertEqual(
            (
                tenant.sending_review_sent,
                tenant.sending_review_bounce_rate,
                tenant.sending_review_complaint_rate,
            ),
            (1000, 6.0, 0.1),
        )
        self.assertFalse(self.other.reload().sending_review)
        [mail] = self.mails_about(tenant)
        self.assertEqual(mail.kwargs["recipients"], [OPERATOR])
        self.assertIn("review.frappe.test", mail.kwargs["message"])
        self.assertIn("1000 recipients, 60 failed, 1 complaints", mail.kwargs["message"])

        self.add_usage(self.tenant, 1, 1000, failed=900)
        sending_review.review_tenants()  # a flagged tenant stays as it was flagged
        self.assertEqual(self.tenant.reload().sending_review_sent, 1000)
        self.assertEqual(len(self.mails_about(tenant)), 1)

    def test_an_operator_clears_the_flag_and_the_job_judges_only_later_days(self) -> None:
        self.add_usage(self.tenant, 2, 1000, failed=60)
        sending_review.review_tenants()
        tenant = self.tenant.reload()
        tenant.sending_review = ""
        self.assertRaisesRegex(frappe.ValidationError, "Set Sending Review to Cleared", tenant.save)
        tenant.reload().sending_review = "Cleared"
        tenant.save()
        self.assertEqual(str(tenant.sending_review_cleared_on), str(utc_today()))

        sending_review.review_tenants()
        self.assertEqual(self.tenant.reload().sending_review, "Cleared")
        # A day after the clearing that is over the limit flags the tenant again.
        tenant.db_set("sending_review_cleared_on", utc_today() - timedelta(days=2))
        self.add_usage(self.tenant, 1, 600, failed=0)
        self.add_complaint(self.tenant, 1)
        self.add_complaint(self.tenant, 1, "fraud")
        sending_review.review_tenants()
        tenant = self.tenant.reload()
        self.assertEqual(tenant.sending_review, "Flagged")
        self.assertEqual(tenant.sending_review_reason, "Complaint rate 0.33% is over the limit of 0.3%.")
        self.assertEqual(len(self.mails_about(tenant)), 2)

    def test_only_the_job_flags_a_tenant(self) -> None:
        self.tenant.db_set("sending_review", None)
        self.tenant.reload().sending_review = ""
        self.tenant.save()  # a form sends a blank flag as an empty string
        self.tenant.sending_review = "Flagged"
        self.assertRaisesRegex(frappe.ValidationError, "Only the daily sending review", self.tenant.save)

    def test_a_tenant_that_is_not_active_is_not_reviewed(self) -> None:
        self.add_usage(self.tenant, 2, 1000, failed=500)
        self.tenant.db_set("status", "Suspended")
        sending_review.review_tenants()
        self.assertFalse(self.tenant.reload().sending_review)

    def test_a_failing_tenant_does_not_stop_the_others(self) -> None:
        self.add_usage(self.tenant, 2, 1000, failed=500)
        self.add_usage(self.other, 2, 1000, failed=500)
        real = sending_review.get_sending_health

        def fail_for_tenant(name, start, end):
            if name == self.tenant.name:
                raise RuntimeError("usage unreadable")
            return real(name, start, end)

        errors = error_log_count()
        with patch.object(sending_review, "get_sending_health", side_effect=fail_for_tenant):
            sending_review.review_tenants()
        self.assertFalse(self.tenant.reload().sending_review)
        self.assertEqual(self.other.reload().sending_review, "Flagged")
        self.assertEqual(error_log_count(), errors + 1)

    def test_a_mail_that_fails_leaves_the_flag(self) -> None:
        self.add_usage(self.tenant, 2, 1000, failed=500)
        self.mails.side_effect = RuntimeError("no outgoing account")
        errors = error_log_count()
        sending_review.review_tenants()
        self.assertEqual(self.tenant.reload().sending_review, "Flagged")
        self.assertEqual(error_log_count(), errors + 1)


class TestSendingReviewDefaults(IntegrationTestCase):
    def test_the_patch_sets_the_defaults_and_keeps_a_set_value(self) -> None:
        configure_settings(sending_review_window_days=14)
        for field in ("tenant_max_bounce_rate", "tenant_max_complaint_rate", "sending_review_min_sent"):
            frappe.db.set_single_value("Mailroom Settings", field, 0)
        set_sending_review_defaults.execute()
        values = [frappe.db.get_single_value("Mailroom Settings", field) for field in sending_review.LIMITS]
        self.assertEqual(values, [5, 0.3, 14, 500])
