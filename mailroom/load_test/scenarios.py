import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from mailroom.load_test.client import Api, Sample
from mailroom.load_test.jmap import JmapAccount
from mailroom.load_test.report import summarize, summarize_windows

PASSWORD = "Load-test-pw-2026!"
TENANT_LIMITS = {
    "max_domains": 0,
    "max_accounts": 0,
    "max_groups": 0,
    "max_mailing_lists": 0,
    "max_daily_send_limit": 100000,
    "default_disk_quota_gb": 0.01,  # a tenant's 15 GB then holds 1500 accounts
}
READS = (
    ("GET", "tenant.ping", {}),
    ("GET", "mail.accounts.list_accounts", {"limit": 50}),
    ("GET", "mail.domains.list_domains", {}),
    ("GET", "mail.mailing_lists.list_mailing_lists", {}),
)


class LoadTest:
    """Scenarios against one Mailroom site and its cluster. ``state`` holds the client keys and,
    after ``setup``, the load tenants with their secrets and accounts."""

    def __init__(self, state: dict):
        self.state = state
        self.url, self.host = state["url"], state["host"]

    @property
    def client(self) -> Api:
        keys = self.state["client"]
        return Api.for_client(self.url, self.host, keys["api_key"], keys["api_secret"])

    def get_tenant_api(self, tenant: dict) -> Api:
        return Api.for_tenant(self.url, self.host, tenant["tenant"], tenant["secret"])

    def setup(self, tenants: int, accounts: int, workers: int = 8) -> dict:
        """Creates ``tenants`` tenants through the client API in parallel, a domain for each one at
        a time (concurrent domain creates deadlock, see ``concurrent_domains``), then ``accounts``
        accounts per tenant in parallel. The state keeps what exists even when a step fails."""

        client = self.client
        started = time.time()
        run = f"{int(started):x}"
        self.state["tenants"] = created = []
        with ThreadPoolExecutor(workers) as pool:
            created.extend(pool.map(lambda i: self.create_tenant(client, f"{run}-{i:03d}"), range(tenants)))
        apis = [self.get_tenant_api(tenant) for tenant in created]
        for tenant, api in zip(created, apis, strict=True):
            api.get_data("POST", "mail.domains.create_domain", domain=tenant["domain"])
        domains_done = time.time()
        with ThreadPoolExecutor(workers) as pool:
            list(
                pool.map(lambda pair: self.create_accounts(*pair, accounts), zip(created, apis, strict=True))
            )
        return {
            "seconds": round(time.time() - started, 1),
            "accounts_seconds": round(time.time() - domains_done, 1),
            "client": summarize(client.samples),
            "tenant": summarize([sample for api in apis for sample in api.samples]),
        }

    def create_tenant(self, client: Api, key: str) -> dict:
        created = client.get_data(
            "POST",
            "client.tenants.create_tenant",
            reference=f"load-{key}",
            title=f"Load {key}",
            contact_email="ops@load.test",
            limits=TENANT_LIMITS,
            raise_limits_with_age=False,
        )
        return {
            "tenant": created["tenant"],
            "secret": created["secret"],
            "domain": f"{key}.load.test",
            "accounts": [],
        }

    def create_accounts(self, tenant: dict, api: Api, accounts: int) -> None:
        """Creates the tenant's accounts up to ``accounts``, one at a time."""

        for number in range(len(tenant["accounts"]), accounts):
            email = f"u{number:03d}@{tenant['domain']}"
            api.get_data("POST", "mail.accounts.create_account", email=email, password=PASSWORD)
            tenant["accounts"].append(email)

    def concurrent_domains(self, tenants: int) -> dict:
        """``tenants`` tenants each add one domain at the same moment, without retries. The names
        are random, as customers' are, so they do not sort next to each other."""

        apis = [self.get_tenant_api(tenant) for tenant in self.state["tenants"][:tenants]]
        barrier = threading.Barrier(len(apis))

        def add(index: int) -> None:
            barrier.wait()
            apis[index].call(
                "POST", "mail.domains.create_domain", domain=f"{uuid.uuid4().hex[:12]}.load.test"
            )

        with ThreadPoolExecutor(len(apis)) as pool:
            list(pool.map(add, range(len(apis))))
        return summarize([sample for api in apis for sample in api.samples])["all"]

    def flood(self, api: Api, verb: str, method: str, per_second: float, seconds: float, **params) -> dict:
        """Calls at a fixed pace, whatever the answers, to see a limit's window from outside."""

        started = time.time()
        with ThreadPoolExecutor(16) as pool:
            for i in range(int(per_second * seconds)):
                time.sleep(max(0.0, started + i / per_second - time.time()))
                pool.submit(api.call, verb, method, **params)
        return {"windows": summarize_windows(api.samples), "latency": summarize(api.samples)["all"]}

    def tenant_limit(self, per_second: float, seconds: float) -> dict:
        """One tenant above its limit while a second tenant keeps to a light pace: the limit is
        the tenant's own, so the second must see no 429."""

        noisy, quiet = (self.get_tenant_api(tenant) for tenant in self.state["tenants"][:2])
        stop = threading.Event()
        neighbour = threading.Thread(target=self.keep_reading, args=(quiet, 1.0, stop))
        neighbour.start()
        try:
            result = self.flood(noisy, "GET", "tenant.ping", per_second, seconds)
        finally:
            stop.set()
            neighbour.join()
        result["neighbour"] = summarize(quiet.samples)["all"]
        return result

    def client_limit(self, per_second: float, seconds: float) -> dict:
        return self.flood(self.client, "GET", "client.ping", per_second, seconds)

    def keep_reading(self, api: Api, per_second: float, stop: threading.Event) -> None:
        """Mixed reads at ``per_second`` (0 = as fast as the server answers) until ``stop``."""

        while not stop.is_set():
            started = time.time()
            verb, method, params = random.choice(READS)
            try:
                api.call(verb, method, **params)
            except Exception:
                pass  # the sample already records the failure
            if per_second:
                stop.wait(max(0.0, 1 / per_second - (time.time() - started)))

    def many_tenants(self, tenants: int, per_second: float, seconds: float) -> dict:
        """``tenants`` tenants reading at once, each from its own connection."""

        apis = [self.get_tenant_api(tenant) for tenant in self.state["tenants"][:tenants]]
        stop = threading.Event()
        threads = [threading.Thread(target=self.keep_reading, args=(api, per_second, stop)) for api in apis]
        for thread in threads:
            thread.start()
        time.sleep(seconds)
        stop.set()
        for thread in threads:
            thread.join()
        samples = [sample for api in apis for sample in api.samples]
        return {"tenants": tenants, "per_tenant_per_second": per_second, **summarize(samples)}

    def big_list(self, recipients: int, sample_size: int = 25, wait: float = 300) -> dict:
        """One list of ``recipients`` accounts of the last tenant (a list takes no addresses of
        another tenant on its cluster), created in one call, paged, and sent one message: how long
        until a sample of the members has it. The tenant first grows to that many accounts."""

        owner = self.state["tenants"][-1]  # the other scenarios start from the first
        api = self.get_tenant_api(owner)
        started = time.time()
        api.get_data(
            "PATCH",
            "tenant.update_tenant_profile",
            default_disk_quota_gb=TENANT_LIMITS["default_disk_quota_gb"],
        )
        self.create_accounts(owner, api, recipients)
        grown = time.time()
        members = owner["accounts"][:recipients]
        address = f"list-{len(members)}-{int(grown)}@{owner['domain']}"
        api.get_data("POST", "mail.mailing_lists.create_mailing_list", email=address, recipients=members)
        start = 0
        while page := api.get_data(
            "GET", "mail.mailing_lists.list_recipients", email=address, start=start, limit=200
        )["items"]:
            start += len(page)
        result = {
            "list": address,
            "members": len(members),
            "paged": start,
            "grow_accounts_s": round(grown - started, 1),
            "api": summarize(api.samples),
        }
        result["delivery"] = self.deliver_to_list(owner["accounts"][0], address, members, sample_size, wait)
        return result

    def deliver_to_list(
        self, sender: str, address: str, members: list[str], sample_size: int, wait: float
    ) -> dict:
        jmap_url = self.state["jmap_url"]
        watched = [JmapAccount(jmap_url, email, PASSWORD) for email in random.sample(members, sample_size)]
        before = {account.email: account.email_count for account in watched}
        started = time.time()
        accepted, refusal = JmapAccount(jmap_url, sender, PASSWORD).submit([address], "List load test")
        arrived = {}
        while accepted and len(arrived) < len(watched) and time.time() - started < wait:
            for account in watched:
                if account.email not in arrived and account.email_count > before[account.email]:
                    arrived[account.email] = round(time.time() - started, 1)
            time.sleep(1)
        times = sorted(arrived.values())
        return {
            "accepted": accepted,
            "refusal": refusal,
            "sampled": len(watched),
            "arrived": len(arrived),
            "first_s": times[0] if times else None,
            "last_s": times[-1] if times else None,
        }

    def submission(self, senders: int, messages: int) -> dict:
        """Each of ``senders`` accounts submits ``messages`` messages as fast as it can, to an
        account of its own tenant: how many the cluster accepts before it refuses."""

        jobs = [(tenant["accounts"][0], tenant["accounts"][1]) for tenant in self.state["tenants"][:senders]]
        with ThreadPoolExecutor(len(jobs)) as pool:
            results = list(pool.map(lambda job: self.submit_many(*job, messages), jobs))
        return {"senders": senders, "messages_each": messages, "per_sender": results}

    def submit_many(self, sender: str, to: str, messages: int) -> dict:
        account = JmapAccount(self.state["jmap_url"], sender, PASSWORD)
        samples, refusals = [], []
        for number in range(messages):
            started = time.time()
            accepted, refusal = account.submit([to], f"Submission load test {number}")
            samples.append(
                Sample("submit", 200 if accepted else 429, time.time() - started, started, refusal)
            )
            if refusal:
                refusals.append(refusal)
        windows = summarize_windows(samples)
        return {
            "sender": sender,
            "accepted": sum(1 for sample in samples if sample.status == 200),
            "accepted_per_clock_minute": windows["accepted_per_clock_minute"],
            "first_refusal_after_s": windows["first_429_after_s"],
            "first_refusal": refusals[0] if refusals else None,
            "latency": summarize(samples)["all"],
        }

    def teardown(self) -> dict:
        """Archives every load tenant and deletes its data on the cluster."""

        client = self.client
        for tenant in self.state.get("tenants", []):
            client.call("POST", "client.tenants.archive_tenant", tenant=tenant["tenant"], delete_data=True)
        return summarize(client.samples)
