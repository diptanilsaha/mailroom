import time
from collections import Counter

import frappe


def run(
    senders: int = 3, per_sender: int = 60, others: int | None = None, label: str = "run", wait: int = 0
) -> dict:
    """Suite's ``process_pending_emails`` over JMAP, run inside a Suite site connected to a test
    Mailroom: ``senders`` new members queue newsletter (Batch) mail to one more member, the first
    ``per_sender`` messages and the rest ``others`` each, and one call sends them all, as the
    worker's job does. With ``wait``, it then follows what the scheduler sends of the rest."""

    from suite.mail.doctype.mail_queue.mail_queue import process_pending_emails
    from suite.mail.tests.base import StalwartIntegrationTestCase

    class Members(StalwartIntegrationTestCase):
        pass

    Members._stalwart_cleanups = []

    frappe.in_test = frappe.flags.in_test = True  # user ids are emails, as under run-tests
    frappe.set_user("Administrator")
    result = {"label": label, "senders": senders, "per_sender": per_sender, "others": others}
    try:
        Members.domain = Members.create_domain()
        members = [Members.create_member() for _ in range(senders + 1)]
        frappe.db.commit()
        names = []
        for index, sender in enumerate(members[:-1]):
            count = per_sender if index == 0 or others is None else others
            names += queue_newsletter(Members, sender.email, members[-1].email, count, label)
        frappe.db.set_value(
            "Mail Queue", {"name": ["in", names]}, {"status": "Queued", "queued_at": frappe.utils.now()}
        )
        frappe.db.commit()  # Queued as the cron leaves it, so the cron does not take these rows

        started = time.time()
        try:
            process_pending_emails(names)
            result["aborted"] = None
        except frappe.ValidationError as e:
            result["aborted"] = str(e)
        frappe.db.commit()
        seconds = time.time() - started
        result.update(
            rows=len(names), seconds=round(seconds, 1), rows_per_second=round(len(names) / seconds, 1)
        )
        rows = frappe.get_all("Mail Queue", filters={"name": ["in", names]}, fields=["from_email", "status"])
        result["statuses"] = dict(Counter(row.status for row in rows))
        result["by_sender"] = {
            f"{email} {status}": n
            for (email, status), n in Counter((r.from_email, r.status) for r in rows).items()
        }
        if wait:
            result["scheduler"] = wait_for_scheduler(names, wait)
    finally:
        Members._run_stalwart_cleanups()
        frappe.db.commit()
    return result


def wait_for_scheduler(names: list[str], wait: int, every: int = 20) -> dict:
    """Leave the rows the job did not submit to the site's scheduler, and follow their statuses
    until all are Submitted or ``wait`` seconds pass."""

    started = time.time()
    timeline = []
    while True:
        frappe.db.commit()  # a fresh snapshot, to see the worker's commits
        statuses = dict(
            Counter(frappe.get_all("Mail Queue", filters={"name": ["in", names]}, pluck="status"))
        )
        elapsed = round(time.time() - started)
        if not timeline or timeline[-1][1] != statuses:
            timeline.append((elapsed, statuses))
        if set(statuses) == {"Submitted"} or elapsed >= wait:
            break
        time.sleep(every)
    retries = frappe.get_all("Mail Queue", filters={"name": ["in", names]}, pluck="retries")
    return {
        "settled_after_s": elapsed,
        "statuses": statuses,
        "max_retries_used": max(retries),
        "timeline": timeline,
    }


def queue_newsletter(members, sender: str, to: str, count: int, label: str) -> list[str]:
    """Mail Queue rows as ``suite.mail.api.outbound.send`` makes them for a newsletter."""

    from suite.mail.api.outbound import format_recipients
    from suite.mail.doctype.mail_queue.mail_queue import MailQueue
    from suite.mail.doctype.user_account.user_account import get_user_personal_jmap_account

    account = get_user_personal_jmap_account(sender, raise_exception=True)
    names = []
    with members.set_user(sender):
        for number in range(count):
            doc = MailQueue._create(
                user=sender,
                account=account,
                from_name="Load Sender",
                from_email=sender,
                subject=f"Worker load {label} {number}",
                recipients=format_recipients(to=[to]),
                html_body="<p>Newsletter load test.</p>",
                via_api=True,
                newsletter=True,
                priority="Normal",
                destroy_after_submit=False,
                delivery_mode="Batch",
            )
            names.append(doc.name)
    return names
