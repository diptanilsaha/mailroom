# Suppressions

Module `mailroom.api.mail.suppressions`. The conventions are in the [overview](README.md). When a receiving server refuses one of the tenant's messages because the address is dead, a hard bounce, Mailroom puts the address on the tenant's suppression list and counts its bounces. The address is suppressed once its count reaches the operator's **Hard Bounces Before Suppression** (Mailroom Settings, 1 by default, so the first hard bounce suppresses it). Below that it is listed with `is_suppressed: false`, and mail still goes to it. Bounces count until the address is removed. The list is per tenant: an address one tenant's mail bounced from is not suppressed for another.

| Method | Verb | Purpose |
| --- | --- | --- |
| `mail.suppressions.list_suppressions` | GET | A page of the listed addresses, suppressed or not yet, newest first bounce first |
| `mail.suppressions.remove_suppression` | DELETE | Takes an address off the list, and clears its count |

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

Anything else suppresses nothing: a policy or reputation refusal (`5.7.x`), a full mailbox, a reply without an enhanced code, and a message that expired in the queue. The address keeps its first bounce; a later one adds to `bounce_count` and sets `last_bounced_at`. A bounce Stalwart reports again counts once.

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
      "bounced_at": "2026-12-14T11:10:27Z",
      "bounce_count": 2,
      "last_bounced_at": "2026-12-14T15:42:03Z",
      "is_suppressed": true
    }
  ],
  "total": 1
}
```

`sender`, `status_code`, `details` and `bounced_at` describe the first bounce: the address that sent the bounced message, the enhanced code, the remote server's reply as Stalwart reported it, and when. `bounce_count` counts every hard bounce since, and `last_bounced_at` is the latest. `is_suppressed` is true once `bounce_count` reaches the operator's limit, and only then is mail to the address refused.

## `remove_suppression`

Takes `email`. Answers 204, or 404 when the address is not on the tenant's list. Remove an address when its owner says it works again: its count starts again from the next hard bounce.
