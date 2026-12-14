from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import requests

TENANT_PREFIX = "/api/method/mailroom.api."
RETRIES = 3


@dataclass
class Sample:
    """One request as the load generator saw it."""

    name: str
    status: int
    seconds: float
    started: float
    error: str = ""


@dataclass
class Api:
    """A Mailroom site over HTTP, signed in as a client (``token``) or a tenant (``Tenant``)."""

    url: str
    host: str
    authorization: str
    samples: list[Sample] = field(default_factory=list)
    timeout: float = 120

    def __post_init__(self):
        self.session = requests.Session()
        self.session.headers.update({"Host": self.host, "Authorization": self.authorization})
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=64)
        self.session.mount("http://", adapter)

    @classmethod
    def for_client(cls, url: str, host: str, api_key: str, api_secret: str) -> Api:
        return cls(url, host, f"token {api_key}:{api_secret}")

    @classmethod
    def for_tenant(cls, url: str, host: str, tenant: str, secret: str) -> Api:
        return cls(url, host, f"Tenant {tenant}:{secret}")

    def call(self, verb: str, method: str, **params) -> requests.Response:
        """Records a sample for every call, whatever its status."""

        started = time.time()
        kwargs = {"params": params} if verb == "GET" else {"json": params}
        try:
            response = self.session.request(
                verb, self.url + TENANT_PREFIX + method, timeout=self.timeout, **kwargs
            )
        except requests.RequestException as e:
            self.samples.append(Sample(method, 0, time.time() - started, started, type(e).__name__))
            raise
        error = "" if response.ok else get_error(response)
        self.samples.append(Sample(method, response.status_code, time.time() - started, started, error))
        return response

    def get_data(self, verb: str, method: str, **params) -> dict:
        """The response's data; anything but a 2xx raises with Mailroom's error. Two refusals are
        safe to send again, and the attempts stay in the samples: a 508, a deadlock the server
        rolled back, and a 429, refused before any work, after the limit's minute ends."""

        for attempt in range(RETRIES + 1):
            response = self.call(verb, method, **params)
            if response.status_code == 429:
                time.sleep(61 - time.time() % 60)
            elif response.status_code == 508:
                time.sleep(0.2 * (attempt + 1))
            else:
                break
        if not response.ok:
            raise RuntimeError(f"{verb} {method}: {response.status_code} {get_error(response)}")
        body = response.json()
        return body.get("data", body.get("message"))


def get_error(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if errors := body.get("errors"):
        return f"{errors[0].get('type', '')}: {errors[0].get('message', '')}"[:300]
    messages = json.loads(body.get("_server_messages") or "[]")
    message = json.loads(messages[0]).get("message", "") if messages else ""
    return f"{body.get('exc_type', '')}: {message}"[:300]
