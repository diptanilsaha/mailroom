import time
import uuid

import requests

USING = ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail", "urn:ietf:params:jmap:submission"]


class JmapAccount:
    """One mailbox on the cluster, signed in with its password, the way Suite's workers use it."""

    def __init__(self, jmap_url: str, email: str, password: str, timeout: float = 60):
        self.email = email
        self.timeout = timeout
        self.session = requests.Session()
        self.session.auth = (email, password)
        session = self.session.get(f"{jmap_url}/jmap/session", timeout=timeout).json()
        self.api_url = session["apiUrl"]
        self.account_id = session["primaryAccounts"]["urn:ietf:params:jmap:mail"]
        self._drafts_id = None
        self._identity_id = None

    def call(self, *method_calls: list) -> list:
        body = {"using": USING, "methodCalls": list(method_calls)}
        response = self.session.post(self.api_url, json=body, timeout=self.timeout)
        response.raise_for_status()
        return response.json()["methodResponses"]

    @property
    def email_count(self) -> int:
        query = {"accountId": self.account_id, "calculateTotal": True, "limit": 1}
        return self.call(["Email/query", query, "0"])[0][1]["total"]

    @property
    def drafts_id(self) -> str:
        if not self._drafts_id:
            mailboxes = self.call(["Mailbox/get", {"accountId": self.account_id}, "0"])[0][1]["list"]
            self._drafts_id = next(m["id"] for m in mailboxes if m.get("role") == "drafts")
        return self._drafts_id

    @property
    def identity_id(self) -> str:
        if not self._identity_id:
            identities = self.call(["Identity/get", {"accountId": self.account_id}, "0"])[0][1]["list"]
            self._identity_id = identities[0]["id"]
        return self._identity_id

    def submit(self, to: list[str], subject: str) -> tuple[bool, str]:
        """Creates and submits one message, destroying the draft on success. Returns whether the
        cluster accepted it, and its refusal when it did not."""

        draft = {
            "mailboxIds": {self.drafts_id: True},
            "keywords": {"$draft": True},
            "from": [{"email": self.email}],
            "to": [{"email": address} for address in to],
            "subject": subject,
            "messageId": [f"{uuid.uuid4()}@load.test"],
            "bodyValues": {"body": {"value": f"Load test message sent at {time.time()}."}},
            "textBody": [{"partId": "body", "type": "text/plain"}],
        }
        submission = {"identityId": self.identity_id, "emailId": "#draft"}
        responses = self.call(
            ["Email/set", {"accountId": self.account_id, "create": {"draft": draft}}, "0"],
            [
                "EmailSubmission/set",
                {
                    "accountId": self.account_id,
                    "create": {"send": submission},
                    "onSuccessDestroyEmail": ["#send"],
                },
                "1",
            ],
        )
        result = responses[1][1]
        if result.get("created", {}).get("send"):
            return True, ""
        refusal = (result.get("notCreated") or {}).get("send") or responses[1]
        if draft_id := (responses[0][1].get("created") or {}).get("draft", {}).get("id"):
            self.call(["Email/set", {"accountId": self.account_id, "destroy": [draft_id]}, "0"])
        return False, str(refusal)[:300]
