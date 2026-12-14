# Tenant sending review

A tenant whose mail bounces or draws complaints hurts the reputation of the addresses every tenant sends from. Each day Mailroom reads every Active tenant's last days of mail and flags one over a limit for an operator to review. It only flags: it never suspends or slows a tenant. The abuse policy (MAIL-06, not written yet) will set the final numbers and what follows a flag; until then the defaults are conservative and an operator decides.

The code is in `mailroom/mail_service/tenancy/sending_review.py` (the daily job and the mail), `Mail Tenant.validate_sending_review` (who may change the flag) and `mailroom/templates/operator_emails/sending_review.html`.

## The limits

Mailroom Settings holds them in its Tenant Sending Review section, beside the IP Warm-up rates. A new site starts with the defaults, and the patch `set_sending_review_defaults` sets them on a site that predates them.

| Setting | Default | Rule |
| --- | --- | --- |
| **Tenant Max Bounce Rate** | 5% | The recipients that failed for good (Mail Usage `failed`, expiry included), of those the tenant sent (`sent`) |
| **Tenant Max Complaint Rate** | 0.3% | The ARF reports of type `abuse` or `fraud` attributed to the tenant that Mailroom received, of the recipients it sent. 0.3% is the spam rate Gmail asks bulk senders to stay under |
| **Sending Review Window (Days)** | 7 | The UTC days before today that the job reads; today is left out, since it is not over. At least 1 |
| **Min Recipients for Sending Review** | 500 | A tenant that sent fewer recipients in the window is not judged |

A rate is over its limit only when it is above it: 25 failed of 500 is 5%, not over. The rates are those the [IP warm-up](ip-warmup.md) backs off at, with the same math (`warmup.is_over_rate`), but each is set on its own.

Why 500: below a few hundred recipients one complaint is a large share (1% of 100), so a rate says little. At 500, one complaint is 0.2% and never flags a tenant, and two (0.4%) do; a flag needs 26 failed recipients. A tenant on the first [Tenant Limit Step](sending-limits.md#new-tenants), 50 recipients a day, sends at most 350 in the window and is not judged, but its low limit already bounds the harm. From the step at 7 days (250 a day) it reaches 500 in two days.

## The daily job

`sending_review.review_tenants` runs daily. For each Active tenant not already flagged, it sums the tenant's Mail Usage over the window, its accounts and groups together and deleted ones included, and counts its complaints received in the window. Each tenant is its own transaction: one that fails gets an Error Log, and the others go on.

| Case | Effect |
| --- | --- |
| Under the minimum volume, or no mail | Nothing |
| Both rates at or under their limits | Nothing |
| A rate over its limit | **Sending Review** is set to Flagged on the Mail Tenant, with **Flagged On** (the UTC day), **Limits Crossed** (a line per rate over its limit), and the window's **Recipients Sent**, **Bounce Rate** and **Complaint Rate**. The Server Alert Recipients of Mailroom Settings get one mail. A mail that cannot go out gets an Error Log, and the flag stands |
| Already Flagged | Skipped: the flag keeps the numbers it was raised with, and no second mail goes out |
| Suspended or Archived | Skipped |

## Clearing a flag

The flag is on the Mail Tenant, in its Sending Review section, and the list filters on it. A tenant back under the limits stays flagged: an operator reviews it and sets **Sending Review** to Cleared, which records **Cleared On**. From then on the job reads only the days after that, so the days already reviewed do not flag the tenant again; a later day over a limit does, with a new mail. Only the job sets Flagged, and an operator can only set Cleared. The tenant and its client cannot see or change any of it.

What an operator does with a flagged tenant is MAIL-06's to set. Suspending a tenant stops its mail: a job gives its accounts and groups a role that cannot sign in or send, and cancels its queued mail. See [stopping a tenant's mail](stopping-a-tenant.md) for the steps. Turning its domains off alone would not, since Stalwart 0.16.27 ignores a domain's `isEnabled` for mail.

## Accepted gaps

| Case | Effect |
| --- | --- |
| Bounces | A recipient counts as failed on the day the delivery failed for good, which may be after the day it was sent |
| Complaints | Counted on the day Mailroom received the ARF report, often a day or more after the mail. A report Mailroom could not attribute to a tenant counts for none |
| An external cluster | No Mail Usage, so its tenants are never judged |
| Mail sent today | Read the next day |
