# Suppressions

Module `mailroom.api.mail.suppressions`. The conventions are in the [overview](README.md). When a receiving server refuses one of the tenant's messages because the address is dead, a hard bounce, Mailroom puts the address on the tenant's suppression list. The list is per tenant: an address one tenant's mail bounced from is not suppressed for another.

| Method | Verb | Purpose |
| --- | --- | --- |
| `mail.suppressions.list_suppressions` | GET | A page of suppressed addresses, newest bounce first |
| `mail.suppressions.remove_suppression` | DELETE | Takes an address off the list |

## What happens to mail sent to a suppressed address

The tenant's cluster refuses the address while the client is still submitting, for that recipient alone. The other recipients get the message, and so does the address when another tenant sends to it. No bounce is sent ([details](../suppressions.md)).

| Client | What it gets for the suppressed recipient |
| --- | --- |
| SMTP submission | `550 5.1.1 Recipient address suppressed after a hard bounce` in reply to its `RCPT TO` |
| JMAP | `EmailSubmission/set` creates the submission. Its `deliveryStatus` shows the recipient with `delivered: "no"` and that reply in `smtpReply`. Read it with `EmailSubmission/get` after submitting |

A removed address takes mail again once a background job has updated the cluster, normally moments after the removal. An [external cluster](../../README.md#an-external-cluster) records suppressions but does not enforce them.

## What counts as a hard bounce

Stalwart reports each recipient it gives up on, with the remote server's reply. Mailroom reads the enhanced status code (RFC 3463) in the reply, and suppresses the address only for a code that says the address itself is dead:

| Code | Meaning |
| --- | --- |
| `5.1.1` | No such mailbox |
| `5.1.2` | No such domain or mail system |
| `5.1.3` | The address is malformed |
| `5.1.6` | The mailbox has moved |
| `5.1.10` | The domain accepts no mail (null MX) |
| `5.2.1` | The mailbox is disabled |

Anything else suppresses nothing: a policy or reputation refusal (`5.7.x`), a full mailbox, a reply without an enhanced code, and a message that expired in the queue. The address keeps its first bounce; a later one changes nothing.

Spam complaints do not suppress an address here. A complaint names the recipient who made it, and only operators read complaints ([Reports](reports.md)).

## `list_suppressions`

| Parameter | Type | Default | Meaning |
| --- | --- | --- | --- |
| `search` | string | | Matches the address |
| `start` | integer | 0 | Offset |
| `limit` | integer | 50 | Page length, at most 500 |

```json
{
  "items": [
    {
      "email": "gone@example.com",
      "sender": "alice@acme.example",
      "status_code": "5.1.1",
      "details": "Unexpected response for RCPT TO:<gone@example.com>: Code: 550, Enhanced code: 5.1.1, Message: No such user",
      "bounced_at": "2026-12-14T11:10:27Z"
    }
  ],
  "total": 1
}
```

`sender` is the address that sent the bounced message, and `details` the remote server's reply as Stalwart reported it.

## `remove_suppression`

Takes `email`. Answers 204, or 404 when the tenant does not suppress the address. Remove an address when its owner says it works again: the next hard bounce suppresses it again.
