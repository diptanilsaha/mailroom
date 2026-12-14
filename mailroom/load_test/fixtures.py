import frappe

from mailroom.mail_service.tenancy.permissions import CLIENT_ROLE

CLIENT_USER = "load-client@mailroom.test"
REFERENCE_PREFIX = "load-"


def create_client() -> dict:
    """The load-test client user and a fresh key pair for it. Refused off a test cluster."""

    assert_test_cluster()
    name = frappe.db.get_value("User", {"email": CLIENT_USER})
    if name:
        user = frappe.get_doc("User", name)
    else:
        user = frappe.get_doc(
            {"doctype": "User", "email": CLIENT_USER, "first_name": "Load Client", "send_welcome_email": 0}
        )
        user.append("roles", {"role": CLIENT_ROLE})
        user.insert(ignore_permissions=True)
    user.api_key = user.api_key or frappe.generate_hash(length=15)
    secret = frappe.generate_hash(length=15)
    user.api_secret = secret
    user.save(ignore_permissions=True)
    frappe.db.commit()
    return {"api_key": user.api_key, "api_secret": secret}


def list_load_tenants() -> list[str]:
    return frappe.get_all(
        "Mail Tenant",
        filters={
            "client": frappe.db.get_value("User", {"email": CLIENT_USER}),
            "client_reference": ["like", f"{REFERENCE_PREFIX}%"],
        },
        pluck="name",
    )


def assert_test_cluster() -> None:
    """Load runs only where every active cluster answers at a ``.test`` host."""

    clusters = frappe.get_all("Stalwart Cluster", filters={"status": "Active"}, pluck="name")
    if not clusters or any(not name.endswith(".test") for name in clusters):
        frappe.throw(f"Load tests need only .test clusters on this site, found {clusters}.")
