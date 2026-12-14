from uuid import UUID

import frappe
from frappe.model.naming import set_new_name
from frappe.tests import IntegrationTestCase
from frappe.utils import now

from mailroom.mail_service.doctype.mailing_list.mailing_list import RECIPIENT_COLUMNS
from mailroom.patches import name_mailing_list_recipients_with_uuid7

DOCTYPES = ("DNS Record", "Mailing List Recipient", "Server Job", "Mail Store", "Server Alert")


class TestRecordNames(IntegrationTestCase):
    def test_new_records_are_named_with_uuid7(self) -> None:
        for doctype in DOCTYPES:
            doc = frappe.new_doc(doctype)
            set_new_name(doc)
            self.assertEqual(UUID(doc.name).version, 7, doctype)

    def test_patch_renames_hash_named_recipients(self) -> None:
        stamp, user = now(), frappe.session.user
        rows = [
            ("hashname01", "old@acme.com", "a@example.org"),
            ("hashname02", "old@acme.com", "b@example.org"),
        ]
        frappe.db.bulk_insert(
            "Mailing List Recipient",
            RECIPIENT_COLUMNS,
            [
                (name, mailing_list, email, 1, None, stamp, stamp, user, user)
                for name, mailing_list, email in rows
            ],
        )
        version = frappe.get_doc(
            {
                "doctype": "Version",
                "ref_doctype": "Mailing List Recipient",
                "docname": "hashname01",
                "data": "{}",
            }
        ).insert(ignore_permissions=True)

        name_mailing_list_recipients_with_uuid7.execute()

        self.assertFalse(
            frappe.db.exists("Mailing List Recipient", {"name": ["in", ["hashname01", "hashname02"]]})
        )
        renamed = frappe.db.get_value(
            "Mailing List Recipient", {"mailing_list": "old@acme.com", "email": "a@example.org"}, "name"
        )
        self.assertEqual(UUID(renamed).version, 7)
        self.assertEqual(frappe.db.get_value("Version", version.name, "docname"), renamed)
