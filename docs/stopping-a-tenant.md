# Stopping a tenant's mail

For the on-call person: a tenant sends spam or other abuse, and its mail must stop now. Suspending the tenant stops it within minutes and keeps its data, and resuming gives it all back. The abuse policy (MAIL-06, not written yet) decides who may suspend and when; these steps are how.

The code is in `mailroom/mail_service/tenancy/status_sync.py`. `test_tenant_status` and `test_external_stalwart` (against a real Stalwart 0.16.27) prove each effect below.

## Suspend

1. Find the tenant. A Sending Review flag, a complaint or a sender address leads to it: the sender's domain is a **Mail Domain**, and its **Tenant** is the one.
2. Open the **Mail Tenant**, set **Status** to Suspended, and save. A client app does the same with [`suspend_tenant`](api/client.md#suspend_tenant-resume_tenant-archive_tenant).
3. Within a minute, reload the form: **Status on Cluster** reads Suspended once the cluster has taken it.

What the suspension does:

| When | Effect |
| --- | --- |
| On save | The tenant API and the client API's calls for the tenant answer 403. Nothing new can be added to the tenant |
| Once **Status on Cluster** is Suspended | Its accounts and groups cannot sign in: SMTP AUTH gets `550 5.7.1`, JMAP 403, IMAP is refused. Mail sent to its accounts, groups and lists bounces. Mail it sent that was still in the queue is cancelled, with no notice to the sender |
| Never | Other tenants on the cluster: they keep sending and receiving. Mailboxes, passwords and DNS records stay as they were |

### What still gets out

Stalwart checks the suspension at sign-in only. An SMTP session that signed in before the cluster took the status keeps sending until it ends: at most 10 messages or 10 minutes, Stalwart's defaults, and within the account's own send limit. What it sends after the queue was cleared is not cancelled. To catch it, wait 10 minutes after **Status on Cluster** reads Suspended, then in Stalwart's web admin open **Queued Messages**, filter **Sender** by the tenant's domain, and **Cancel All**. The filter matches part of the address and is case sensitive.

### If Status on Cluster does not change

The job runs again every five minutes until the cluster takes the status. Each failed run leaves an **Error Log** titled `mailroom.mail_service.tenancy.status_sync.sync_tenant`. The tenant API is already stopped, but its mail is not until the job succeeds, so fix the cause: usually the cluster is unreachable, or its API key is wrong.

## Tell the tenant

In Suite, the admin overview shows "Mail is suspended: People cannot read or send mail. Contact support to restore it." A call Suite makes to Mailroom for the site answers "Mail is suspended for this site. Contact your administrator." Mailroom sends the tenant no mail of its own.

## Resume

Set **Status** back to Active and save, or call `resume_tenant`. When **Status on Cluster** reads Active, its accounts, groups and lists have back what they had: they sign in, send and receive again. An account that was disabled before the suspension stays disabled. Cancelled mail does not come back.

## Archive

When the tenant must never send again, set **Status** to Archived, or call `archive_tenant`. Its mail stops as for a suspension, and it cannot be resumed. With `delete_data`, the client API also deletes its domains and mailboxes; that cannot be undone.
