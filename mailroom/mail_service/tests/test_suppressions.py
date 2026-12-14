"""Hard bounces put the address on the sender's tenant's suppression list, which the tenant reads
and edits through the API."""

from datetime import timedelta

import frappe

from mailroom.api.mail import suppressions
from mailroom.mail_service import mail_usage as usage_events
from mailroom.mail_service.cluster import server_token
from mailroom.mail_service.doctype.mail_suppression.mail_suppression import parse_hard_bounce
from mailroom.mail_service.tests.test_send_limits import SendingLimitsTestCase, queued, usage_event


def bounce(sender: str, recipient: str, queue_id: int, at, enhanced_code: str | None = "5.1.1") -> dict:
    """A ``delivery.dsn-perm-fail`` event as Stalwart 0.16.27 sends it, measured on 2026-12-14."""

    code = f"Enhanced code: {enhanced_code}, " if enhanced_code else ""
    details = f"Unexpected response for RCPT TO:<{recipient}>: Code: 550, {code}Message: No such user"
    data = {"to": recipient, "hostname": "mx.example.net", "details": details, "from": sender}
    return usage_event(usage_events.FAILED_EVENT, queue_id, at, **data)


class TestParseHardBounce(SendingLimitsTestCase):
    def test_only_a_code_that_says_the_address_is_dead_is_a_hard_bounce(self) -> None:
        for code in ("5.1.1", "5.1.10", "5.2.1"):
            found = parse_hard_bounce(bounce("Alice@acme.com", "Gone@Example.net", 1, self.now, code))
            self.assertEqual(
                (found.email, found.sender, found.status_code), ("gone@example.net", "alice@acme.com", code)
            )
        for code in ("5.7.1", "5.2.2", "4.1.1", None):
            with self.subTest(code=code):
                self.assertIsNone(
                    parse_hard_bounce(bounce("alice@acme.com", "gone@example.net", 1, self.now, code))
                )

    def test_other_events_are_not_bounces(self) -> None:
        self.assertIsNone(parse_hard_bounce(queued("alice@acme.com", 1, 1, self.now)))


class SuppressionTestCase(SendingLimitsTestCase):
    def setUp(self) -> None:
        super().setUp()
        frappe.set_user("Administrator")
        self.gateway_token = server_token.get_token(self.make_gateway())

    def tearDown(self) -> None:
        frappe.db.delete("Mail Suppression", {"email": ("like", "%@example.net")})
        super().tearDown()

    def suppressed(self, tenant: str | None = None) -> dict[str, str]:
        rows = frappe.get_all(
            "Mail Suppression", {"tenant": tenant or self.tenant.name}, ["email", "status_code"], as_list=True
        )
        return dict(rows)


class TestSuppressionHook(SuppressionTestCase):
    def test_a_hard_bounce_suppresses_the_address_for_the_senders_tenant(self) -> None:
        answer = self.send_usage(
            bounce("alice@acme.com", "gone@example.net", 1, self.now),
            bounce("bob@acme.com", "full@example.net", 2, self.now, "5.2.2"),
            token=self.gateway_token,
        )

        self.assertEqual(answer, {"counted": 2})  # both still count as failed
        self.assertEqual(self.suppressed(), {"gone@example.net": "5.1.1"})
        self.assertEqual(self.suppressed(self.other.name), {})
        row = frappe.get_last_doc("Mail Suppression", {"tenant": self.tenant.name})
        self.assertEqual(row.sender, "alice@acme.com")
        self.assertIn("No such user", row.details)

    def test_an_address_keeps_its_first_bounce(self) -> None:
        later = self.now + timedelta(hours=1)
        self.send_usage(
            bounce("alice@acme.com", "gone@example.net", 1, self.now),
            bounce("bob@acme.com", "gone@example.net", 2, later, "5.1.2"),
            token=self.gateway_token,
        )
        self.send_usage(bounce("alice@acme.com", "gone@example.net", 1, self.now), token=self.gateway_token)

        self.assertEqual(self.suppressed(), {"gone@example.net": "5.1.1"})

    def test_a_bounce_of_mail_nobody_here_sent_suppresses_nothing(self) -> None:
        self.send_usage(
            bounce("<>", "gone@example.net", 1, self.now),  # a bounce notice that bounced
            bounce("stranger@example.org", "gone@example.net", 2, self.now),
            token=self.gateway_token,
        )
        self.assertEqual(frappe.db.count("Mail Suppression", {"email": "gone@example.net"}), 0)

    def test_deleting_the_tenant_deletes_its_list(self) -> None:
        self.send_usage(bounce("alice@acme.com", "gone@example.net", 1, self.now), token=self.gateway_token)
        frappe.set_user("Administrator")
        frappe.db.set_value("Mail Suppression", {"tenant": self.tenant.name}, "tenant", self.other.name)
        frappe.db.set_value("Mail Tenant", self.other.name, "status", "Archived")

        frappe.delete_doc("Mail Tenant", self.other.name, ignore_permissions=True)

        self.assertFalse(frappe.db.exists("Mail Suppression", {"tenant": self.other.name}))


class TestSuppressionApi(SuppressionTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.send_usage(
            bounce("alice@acme.com", "old@example.net", 1, self.now - timedelta(days=1)),
            bounce("alice@acme.com", "new@example.net", 2, self.now),
            token=self.gateway_token,
        )
        frappe.set_user("Administrator")
        other = {"doctype": "Mail Suppression", "tenant": self.other.name, "email": "theirs@example.net"}
        frappe.get_doc(other).insert()
        self.act_as(self.tenant)

    def test_the_list_holds_the_tenants_own_addresses_newest_first(self) -> None:
        page = suppressions.list_suppressions()
        self.assertEqual(page["total"], 2)
        self.assertEqual([item["email"] for item in page["items"]], ["new@example.net", "old@example.net"])
        self.assertEqual(page["items"][0]["status_code"], "5.1.1")
        self.assertTrue(page["items"][0]["bounced_at"].endswith("Z"))

        found = suppressions.list_suppressions(search="old", limit=1)
        self.assertEqual((found["total"], found["items"][0]["email"]), (1, "old@example.net"))

    def test_removing_an_address_lets_mail_go_to_it_again(self) -> None:
        suppressions.remove_suppression("New@Example.net")

        self.assertEqual(frappe.local.response["http_status_code"], 204)
        self.assertEqual(
            [item["email"] for item in suppressions.list_suppressions()["items"]], ["old@example.net"]
        )

    def test_an_address_the_tenant_does_not_suppress_is_not_found(self) -> None:
        for email in ("nobody@example.net", "theirs@example.net"):
            with self.subTest(email=email):
                self.assertRaises(frappe.DoesNotExistError, suppressions.remove_suppression, email)
        self.assertTrue(frappe.db.exists("Mail Suppression", {"email": "theirs@example.net"}))
