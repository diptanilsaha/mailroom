import argparse
import json
from pathlib import Path

from mailroom.load_test.scenarios import LoadTest


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m mailroom.load_test.run",
        description="Load a Mailroom site and its test cluster. See docs/load-testing.md.",
    )
    parser.add_argument("--state", type=Path, required=True, help="JSON file with the keys and load tenants")
    commands = parser.add_subparsers(dest="command", required=True)

    setup = commands.add_parser("setup", help="create the load tenants, domains and accounts")
    setup.add_argument("--tenants", type=int, default=50)
    setup.add_argument("--accounts", type=int, default=20)

    domains = commands.add_parser("concurrent-domains", help="tenants add a domain at the same moment")
    domains.add_argument("--tenants", type=int, default=8)

    for name in ("tenant-limit", "client-limit"):
        limit = commands.add_parser(name, help="call one endpoint at a fixed pace above its limit")
        limit.add_argument("--per-second", type=float, default=8)
        limit.add_argument("--seconds", type=float, default=90)

    many = commands.add_parser("many-tenants", help="mixed reads from many tenants at once")
    many.add_argument("--tenants", type=int, default=50)
    many.add_argument("--per-second", type=float, default=1, help="per tenant; 0 is as fast as answered")
    many.add_argument("--seconds", type=float, default=60)

    big_list = commands.add_parser("big-list", help="create, page and send to one large list")
    big_list.add_argument("--recipients", type=int, default=1000)

    submission = commands.add_parser("submission", help="submit messages as fast as accepted")
    submission.add_argument("--senders", type=int, default=1)
    submission.add_argument("--messages", type=int, default=120)

    commands.add_parser("teardown", help="archive the load tenants and delete their data")

    worker = commands.add_parser(
        "suite-worker", help="Suite's queue worker sending over JMAP, in a Suite site"
    )
    worker.add_argument("--site", required=True, help="a Suite site connected to the test Mailroom")
    worker.add_argument("--sites-path", default="../../sites")
    worker.add_argument("--senders", type=int, default=3)
    worker.add_argument("--per-sender", type=int, default=60, help="messages of the first sender")
    worker.add_argument("--others", type=int, help="messages of each other sender; default --per-sender")
    worker.add_argument("--label", default="run")
    worker.add_argument(
        "--wait", type=int, default=0, help="seconds to follow the scheduler sending what the job left"
    )
    return parser


def run_suite_worker(args: argparse.Namespace) -> dict:
    import frappe

    from mailroom.load_test.suite_worker import run

    frappe.init(site=args.site, sites_path=args.sites_path)
    frappe.connect()
    try:
        return run(args.senders, args.per_sender, args.others, args.label, args.wait)
    finally:
        frappe.destroy()


def main() -> None:
    args = get_parser().parse_args()
    state = json.loads(args.state.read_text())
    test = LoadTest(state)
    runs = {
        "setup": lambda: test.setup(args.tenants, args.accounts),
        "concurrent-domains": lambda: test.concurrent_domains(args.tenants),
        "tenant-limit": lambda: test.tenant_limit(args.per_second, args.seconds),
        "client-limit": lambda: test.client_limit(args.per_second, args.seconds),
        "many-tenants": lambda: test.many_tenants(args.tenants, args.per_second, args.seconds),
        "big-list": lambda: test.big_list(args.recipients),
        "submission": lambda: test.submission(args.senders, args.messages),
        "teardown": test.teardown,
        "suite-worker": lambda: run_suite_worker(args),
    }
    try:
        result = runs[args.command]()
    finally:
        args.state.write_text(json.dumps(state, indent=1))
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
