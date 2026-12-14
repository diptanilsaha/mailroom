# Suppression enforcement

A Mail Suppression records an address that hard-bounced mail from one tenant, and counts its bounces ([API](api/suppressions.md)). Once the count reaches **Hard Bounces Before Suppression** in Mailroom Settings (1 by default), Stalwart refuses that address at RCPT TO when the same tenant submits mail to it again. Below the limit the address is only watched. The client gets the refusal while it is still submitting, for that recipient alone. Every other recipient of the message, and every other tenant's mail to the address, goes out as before.

The code is in `mailroom/mail_service/cluster/suppression.py` (the RCPT rule, the Sieve script and the keys). The hooks that queue a key sync are on Mail Suppression, Mail Domain and Mail Tenant.

An [external cluster](../README.md#an-external-cluster) does not enforce the list. Its RCPT stage belongs to its operator, so its plan holds no rule and it gets no keys. Its tenants' suppressions are still recorded.

## How Stalwart refuses the address

| Object | What Mailroom writes |
| --- | --- |
| SieveSystemScript `mailroom-suppressed` | `reject "550 5.1.1 Recipient address suppressed after a hard bounce";` |
| MtaStageRcpt `script` | Runs that script when `!is_empty(authenticated_as) && key_exists('mailroom-suppressed', key_get('mailroom-domain-tenant', sender_domain) + '\|' + rcpt)` |
| MemoryLookupKey, namespace `mailroom-suppressed` | One key per suppression at the limit: `<tenant>\|<address>` |
| MemoryLookupKeyValue, namespace `mailroom-domain-tenant` | One key per domain of a tenant that has a suppression at the limit: the domain, with the tenant as its value |

Stalwart has no notion of a Mailroom tenant, so the rule finds the tenant from the sender's domain. A signed-in sender can only send from its own addresses, and each domain belongs to one tenant. A sender whose domain has no key looks up `|<address>`, which is never a key. Mail from a session that did not sign in is never checked.

The keys are a copy. Mail Suppression and Mail Domain own the data, and the keys follow them:

- A suppression reaching the limit, or deleted at it, syncs the keys of the tenant's cluster. So does deleting a tenant that had suppressions, and adding or deleting a domain of a tenant that has one at the limit. A new limit syncs every cluster Mailroom deployed. The sync runs in a job after commit, one waiting job per cluster, under the cluster's push lock. A failure shows on the cluster as **Last Config Sync Error**.
- A sync reads both namespaces and creates, updates or deletes keys until they match Mailroom. A config push (**Sync Config**) runs the same sync, which also repairs a cluster that lost or gained keys.
- Stalwart reads keys only after `ReloadLookupStores`, which a sync runs when it changed a key.

A sync reads every key in both namespaces of the cluster, so its cost grows with the number of suppressions on the cluster.

## What the client sees

| Client | Suppressed recipient |
| --- | --- |
| SMTP submission | `550 5.1.1 Recipient address suppressed after a hard bounce` in reply to that `RCPT TO`. The other recipients get `250`, and the message goes to them |
| JMAP (`EmailSubmission/set`) | The submission is **created**, not refused. `EmailSubmission/get` right after shows the recipient in `deliveryStatus` with `delivered: "no"` and `smtpReply: "550 5.1.1 Recipient address suppressed after a hard bounce"`. The other recipients show `queued`, then `unknown` once Stalwart has sent the message. With no other recipient, `undoStatus` is already `final` |

Stalwart sends no bounce for the refused recipient, in either case. A JMAP client, such as Suite Mail, must read `deliveryStatus` after it submits to tell the user. A refusal at DATA, such as the [outbound spam scan](outbound-spam-scan.md), is different: it fails the whole submission with `notCreated`.

## Measured on Stalwart 0.16.27

Measured against the pinned binary on 2026-12-14, with an out-of-repo probe on `RealStalwart`. `TestSuppressedRecipients` in `mailroom/mail_service/tests/test_delivery.py` keeps checking the main results.

| Question | Result |
| --- | --- |
| Can an RCPT-stage expression build a key from the sender and the recipient? | Yes. `+` joins strings, and `key_get` nests inside `key_exists`. `concat(...)` does not exist: Stalwart refuses the expression when it is saved |
| What reply does a Sieve `reject` at RCPT send? | A reason that starts with a reply code is sent as is: `550 5.1.1 …` |
| Is the address matched in any case? | Yes. `BAD@Far.Example.NET` and a `MAIL FROM` domain in mixed case both matched the lowercase key |
| Does a refusal slow or end the session? | No. Eight suppressed recipients in one session were each refused at once, with no wait from `waitOnFail` (5 s). The session did not end at `maxFailures` (5), and the next recipient was accepted |
| Does JMAP refuse the submission? | No. It is created, and the refusal shows only in `deliveryStatus`. No bounce reaches the sender's mailbox |

Measure again after a Stalwart upgrade.
