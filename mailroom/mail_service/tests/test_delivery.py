"""Sends mail through a real Stalwart, to see where the routes Mailroom writes take it."""

import os
import unittest

import frappe
from frappe.tests import IntegrationTestCase

from mailroom.mail_service.cluster import egress, plan, suppression
from mailroom.mail_service.stalwart.directory import Account, Domain, EmailAlias, Group
from mailroom.mail_service.tests.fixtures import configure_settings
from mailroom.mail_service.tests.real_stalwart import HOSTNAME, PROBE_DOMAIN, RealStalwart, pinned_stalwart

SPLIT = "split.example.org"  # relays: some of its mailboxes live on another server
WHOLE = "whole.example.org"
SENDER = "sender@outside.example.net"
NOT_HELD = f"nobody@{SPLIT}"
PASSWORD = "delivery-test-password"
GONE, KEPT = "gone@far.example.net", "kept@far.example.net"


def start_server(test_class: type[IntegrationTestCase]) -> RealStalwart:
    binary, missing = pinned_stalwart()
    if not binary:
        if os.environ.get("CI"):
            raise AssertionError(f"CI must provide the pinned Stalwart for this check: {missing}")
        raise unittest.SkipTest(missing)

    configure_settings()
    server = RealStalwart(binary)
    test_class.addClassCleanup(server.stop)
    server.start()
    return server


class TestSplitDelivery(IntegrationTestCase):
    # The fake keeps the route it is sent but cannot follow it, so the other tests pin a rule's
    # wording and these its meaning: a rule that is well formed and wrong only shows in where the
    # mail goes.

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.server = start_server(cls)
        directory = cls.server.management
        split = directory.domains.create_id(Domain(name=SPLIT, dkim_algorithms=(), allow_relaying=True))
        whole = directory.domains.create_id(Domain(name=WHOLE, dkim_algorithms=()))
        directory.accounts.create_id(
            Account(name="alice", domain_id=split, aliases=[EmailAlias("sales", split)])
        )
        directory.groups.create_id(Group(name="team", domain_id=split))
        directory.accounts.create_id(Account(name="bob", domain_id=whole))

    def setUp(self) -> None:
        self.server.sink.clear()

    def test_a_relaying_domain_keeps_what_it_holds_and_lets_the_rest_out(self) -> None:
        self.server.route(egress.local_rules([SPLIT]))
        held = [f"alice@{SPLIT}", f"sales@{SPLIT}", f"team@{SPLIT}", f"alice+tag@{SPLIT}", f"bob@{WHOLE}"]
        for recipient in [*held, NOT_HELD]:
            self.server.send(SENDER, recipient)
        self.server.settle()

        # Only the address no account, alias or group answers to left the server; a held one that
        # had been sent away would be in the first set, and one that found no mailbox in the second.
        self.assertEqual(self.server.sink.relayed(), {NOT_HELD})
        self.assertEqual(self.server.sink.bounced(), set())

    def test_the_plain_local_rule_bounces_what_a_relaying_domain_does_not_hold(self) -> None:
        # What the route did before: Stalwart takes the message because the domain relays, then
        # finds no mailbox for it. Also the proof that a bounce is seen when there is one.
        self.server.route(egress.local_rules([]))
        self.server.send(SENDER, NOT_HELD)
        self.server.settle()

        self.assertEqual(self.server.sink.relayed(), set())
        self.assertEqual(self.server.sink.bounced(), {NOT_HELD})

    def test_a_domain_that_does_not_relay_keeps_every_address(self) -> None:
        # An address nobody holds is only ever queued as the recipient of a bounce notice. Under a
        # domain that does not relay it must fail here: sent out, it would come straight back
        # through that domain's MX.
        self.server.route(egress.local_rules([SPLIT]))
        self.server.send(f"nobody@{WHOLE}", f"reject-me@{SPLIT}")
        self.server.settle()

        self.assertEqual(self.server.sink.refused, [f"reject-me@{SPLIT}"])  # relayed, and bounced back
        self.assertEqual(self.server.sink.messages, [])  # the notice to nobody@whole stayed

    def test_a_warming_address_sends_only_for_its_domains(self) -> None:
        # The gateway's warm-up rule, on the port the mail came in on: the warm-up's sender domains
        # leave from the warming address, the rest from the pool's. Loopback has both addresses.
        pool = frappe._dict(pool_name="p1", relay_port=self.server.smtp_port)
        warm, cold = (
            frappe._dict(ip_address=ip, source_ip=ip, ehlo_hostname=HOSTNAME)
            for ip in ("127.0.0.1", "127.0.0.2")
        )
        warming = {cold.ip_address: ["cold.example.net"]}
        strategies, rules = egress.warmup_connection_plan(pool, [warm, cold], warming, HOSTNAME)
        strategies["p1"] = egress.connection_strategy("p1", "Egress pool p1", [warm], HOSTNAME)
        rules.append({"if": f"received_via_port == {pool.relay_port}", "then": "'p1'"})
        management = self.server.management
        created = [management.objects("MtaConnectionStrategy").create_id(s) for s in strategies.values()]
        outbound = management.singleton("MtaOutboundStrategy")
        outbound.write({"connection": {"match": plan.as_list(rules), "else": "'default'"}})
        self.addCleanup(management.objects("MtaConnectionStrategy").delete, created)
        self.addCleanup(outbound.write, {"connection": {"match": {}, "else": "'default'"}})
        self.server.route([])  # reloads, and waits for the new settings

        senders = ["a@cold.example.net", "b@cold.example.net", "c@other.example.net", "d@other.example.net"]
        for number, sender in enumerate(senders):
            self.server.send(sender, f"warmup-{number}@{PROBE_DOMAIN}")
        self.server.settle()

        peers = {m.sender: m.peer for m in self.server.sink.messages if m.sender}
        self.assertEqual(
            peers, dict(zip(senders, ["127.0.0.2", "127.0.0.2", "127.0.0.1", "127.0.0.1"], strict=True))
        )


class TestSuppressedRecipients(IntegrationTestCase):
    """A recipient on the sender's tenant's list is refused when it is submitted, whether by SMTP
    or JMAP, and nobody else's mail changes. The keys and rule are Mailroom's own."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.server = start_server(cls)
        management = cls.server.management
        for tenant, name in (("t1", "alice"), ("t2", "bob")):
            domain = management.domains.create_id(Domain(name=f"{tenant}.example.org", dkim_algorithms=()))
            management.accounts.create_id(Account(name=name, domain_id=domain, password=PASSWORD))
        # Signing in with a password over loopback, which has no TLS.
        management.singleton("MtaStageAuth").write({"saslMechanisms": {"match": {}, "else": "[plain]"}})
        management.apply(suppression.cluster_operations())
        domains = {"t1.example.org": "t1", "t2.example.org": "t2"}
        suppressed = {suppression.suppressed_key("t1", GONE): None}
        suppression.sync_namespace(management, suppression.DOMAIN_KEY, suppression.DOMAIN_NAMESPACE, domains)
        suppression.sync_namespace(
            management, suppression.SUPPRESSED_KEY, suppression.SUPPRESSED_NAMESPACE, suppressed
        )
        management.reload_lookup_stores()
        cls.server.route([])  # reloads, and waits for the new settings

    def setUp(self) -> None:
        self.server.sink.clear()

    def test_an_smtp_client_is_refused_the_suppressed_recipient_alone(self) -> None:
        replies = self.server.submit("alice@t1.example.org", PASSWORD, [GONE, KEPT])
        self.server.settle()

        self.assertEqual(replies[GONE], (550, suppression.REPLY.removeprefix("550 ")))
        self.assertEqual(replies[KEPT][0], 250)
        self.assertEqual(self.server.sink.relayed(), {KEPT})
        self.assertEqual(self.server.sink.bounced(), set())

    def test_jmap_reports_the_refusal_in_the_submission(self) -> None:
        # The submission is created; Stalwart sends no bounce, so the client must read this.
        submission = self.server.submit_jmap("alice@t1.example.org", PASSWORD, [GONE, KEPT])
        self.server.settle()

        status = submission["deliveryStatus"]
        self.assertEqual((status[GONE]["delivered"], status[GONE]["smtpReply"]), ("no", suppression.REPLY))
        self.assertNotEqual(status[KEPT]["delivered"], "no")  # "queued", later "unknown"
        self.assertEqual(self.server.sink.relayed(), {KEPT})

    def test_another_tenant_still_sends_to_the_address(self) -> None:
        replies = self.server.submit("bob@t2.example.org", PASSWORD, [GONE])
        self.server.settle()

        self.assertEqual(replies[GONE][0], 250)
        self.assertEqual(self.server.sink.relayed(), {GONE})
