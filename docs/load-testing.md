# Load testing

`mailroom.load_test` loads a Mailroom site and its cluster the way tenants and Suite do: many tenants through the tenant API, the client API, large mailing lists, JMAP submission, and Suite's queue worker sending over JMAP. It finds where the API and the cluster break, and how they behave at their limits.

Run it only on a site whose every active cluster is under `.test`. `fixtures.create_client` refuses any other site. The load tenants belong to a client user of their own, `load-client@mailroom.test`, and `teardown` archives them with their data.

## Run it

From `apps/mailroom` of a bench that holds a test Mailroom site, a test Stalwart cluster and, for `suite-worker`, a Suite site connected to that Mailroom:

1. Give the load its own web process, so the bench's runner (which also runs every site's jobs, and restarts after 5000 requests) is left alone and cannot restart mid-run. It runs no jobs: `systemd-run --user --unit=mailroom-loadtest-web --working-directory=<bench>/sites <bench>/env/bin/python -m frappe.runner --port=8001 --queue=loadtest-unused --job-threads=0 --restart-after-requests=0 --restart-idle-seconds=0`. Stop it with `systemctl --user stop mailroom-loadtest-web` when done.
2. Create the client and its keys: `bench --site <mailroom-site> execute mailroom.load_test.fixtures.create_client`.
3. Write a state file outside the repository, since it will hold tenant secrets: `{"url": "http://127.0.0.1:8001", "host": "<mailroom-site>", "jmap_url": "<cluster JMAP URL>", "client": {"api_key": "…", "api_secret": "…"}}`.
4. Run the scenarios with `../../env/bin/python -m mailroom.load_test.run --state <file> <scenario>`. Each prints a JSON summary: requests, statuses, latency percentiles, errors.

| Scenario | What it does |
| --- | --- |
| `setup --tenants 50 --accounts 20` | Creates the tenants through the client API in parallel, a domain each one at a time, then the accounts in parallel |
| `concurrent-domains --tenants 8` | That many tenants add a domain at the same moment, without retries |
| `tenant-limit --per-second 8 --seconds 90` | One tenant calls `tenant.ping` at a fixed pace above its limit while a second tenant reads once a second |
| `client-limit` | The same against `client.ping` |
| `many-tenants --tenants 50 --per-second 1 --seconds 60` | Each tenant reads accounts, domains, lists and `ping` at that pace, `0` as fast as answered |
| `big-list --recipients 1000` | Grows the last tenant to that many accounts, creates a list of them in one call, pages it, sends it one message over JMAP and times its arrival at 25 members |
| `submission --senders 20 --messages 100` | Each sender submits over JMAP as fast as the cluster accepts |
| `suite-worker --site <suite-site> --senders 3 --per-sender 60 [--others 30] [--wait 1500]` | New Suite members queue newsletter (Batch) mail, and one `process_pending_emails` call sends it, as the worker's job does. `--wait` then follows the site's scheduler sending the rest, so the bench's runner must run the same Suite code |
| `teardown` | Archives the load tenants and deletes their data |

`setup` saves the tenants to the state file even when it fails. The client retries a 508 (a deadlock the server rolled back) and a 429 (refused before any work, so it waits for the next minute); every attempt stays in the samples.

## Results on the local test chain, 2026-12-13

One Stalwart 0.16.27 node on loopback (`mail.example.test`, submission rate 90), and one `frappe.runner` web process with 8 threads on a 4-CPU machine that also runs Stalwart, MariaDB and the load. MAIL-13 has no multi-node cluster yet, so the absolute throughput below is this machine's, not production's. The limits, failure modes and ratios carry over.

### Many tenants on one cluster

| Step | Result |
| --- | --- |
| 50 tenants through the client API, 8 at a time | 50 × 201, p50 131 ms |
| 50 domains, one at a time | 50 × 201, p50 581 ms |
| 1000 accounts, 8 tenants at a time | 1000 × 201 at 28/s, p50 276 ms, p99 436 ms |
| Reads, 1 per second per tenant | 10 tenants p50 98 ms / p99 221 ms; 25 tenants 151 / 291 ms; 50 tenants 223 / 434 ms; no errors |
| Reads as fast as answered | 118 requests/s whether 10 or 50 tenants; with 50, p50 419 ms and p99 519 ms, no errors |
| Reads while 50 senders submit mail | 48 requests/s, p50 1188 ms; the machine's CPUs are shared with Stalwart and the load |

The web process is the ceiling: one process with 8 threads serves about 118 requests/s, while 50 tenants at their limit could send 250/s. It slows every tenant evenly and returns no errors.

### Rate limits

| Limit | Behaviour |
| --- | --- |
| Tenant, 300 per minute | 300 accepted in each clock minute, then 429 `TooManyRequestsError`; a neighbouring tenant got 130 of 130 at the same time |
| Client, 300 per minute | 300 per clock minute, then 429. One client is one budget, so Suite Cloud gets 300 calls a minute across all its tenants |
| Fixed window | The windows start at each full minute, so 20 requests/s from second 45 got 542 accepted in 30 s (58 of the first window were already spent): up to twice the limit across a boundary |
| Cluster submission, 90 per minute per sender | Exactly 90 per sender, then `forbiddenMailFrom` "452 4.4.5 Rate limit exceeded". 20 senders at once got 90 each (1800, p99 268 ms); 50 senders over two minutes got 180 each, 91 and 89 per clock minute, so Stalwart's window rolls |

### Large mailing lists

| Step | Result |
| --- | --- |
| Create a list of 1000 accounts in one call | 271 ms |
| Page it, 200 a page | 6 calls of about 23 ms |
| Send it one message over JMAP | Accepted in under 0.1 s; all 25 sampled members had it within 1.2 s |
| Grow a list by 5000 a call to 20 000 | 1.08, 1.19, 1.29 and 1.47 s per call; reading it 20 ms; removing 5000 1.07 s; deleting it 0.66 s |
| 5001 in one call | 400 `InvalidInputError` "Send at most 5000 entries in one request." |

A list takes no address of another tenant on its cluster (404 "Address … is not available."), and Stalwart does not apply a domain's catch-all to list members: a list of unknown addresses on a catch-all domain bounced every one with "550 Mailbox not found".

### Suite's queue worker sending over JMAP

`process_pending_emails` sends Batch (newsletter) mail one row at a time from a single job.

| Run | Result |
| --- | --- |
| 3 senders × 60, idle cluster | 180 submitted in 1.3 s (140/s) |
| The same while 50 tenants read flat out | 180 submitted in 1.8 s (100/s) |
| The same while 50 senders also submit | 180 submitted in 4.7 s (38/s); a full batch of 2500 would take about 65 s, well inside the 1500 s timeout |
| 1 sender × 200 | 90 submitted, then 452. At 67 failures (33.5% of the batch) the job aborts; 43 rows stay Queued |
| 1 sender × 200, then 2 senders × 30 | 90 submitted, 86 failed, then the abort. The other two senders' 60 rows were never tried |

## Rechecked on the local test chain, 2026-12-14

The same chain, with Mailroom and Suite at `develop` after the changes for findings 1 and 2, and the bench's runner restarted on that code.

| Run | Before | After |
| --- | --- | --- |
| `concurrent-domains`, 16, 8 and 2 at once, three tries each | 12 of 16 and 4 of 8 failed with 508; p50 2.9 s at 16 | 78 of 78 created, no 508; p50 1.8–2.3 s at 16 |
| `suite-worker --senders 3 --per-sender 200 --others 30 --wait 1500` | Not run in this shape; 1 sender × 200 then 2 × 30 aborted and never tried the other senders' rows | The job did not abort: both other senders' 30 went out, and the first sender's 90, then 110 rows waited. The scheduler sent those in its next two runs: all 260 submitted 320 s after the job, no retries used |

## Findings

1. **Concurrent domain creates deadlock.** Tenants adding a domain at the same moment get 508 `QueryDeadlockError`: with random names, 1 of 4, 4 of 8 and 12 of 16 failed; two at once deadlocked in one try of two. InnoDB reports both requests holding a gap lock on the `parent` index of `tabMail Domain DNS Record` while inserting into it, so each waits for the other. The inserted rows have `modified` after `creation`, which points at the records being written a second time in the request, after `insert` (`after_insert` → `refresh_dns_records`). Sending the request again succeeds. Suite Cloud's client treats a 5xx as retryable, but whether Suite's add-domain path actually retries was not checked.
2. **One newsletter holds up everyone's batch mail.** The worker submits a sender's rows as fast as it can, so a newsletter of more than 90 messages from one sender meets the cluster's 90-per-minute limit. Rows past the limit fail with 452. Once failures pass a third of the batch (and 50), `process_pending_emails` aborts the job, and the rows it has not reached stay Queued, other senders' included. `enqueue_process_pending_emails` takes Queued rows again only after 30 minutes. The failed rows retry after 2, 6 and 12 minutes, and give up after 3 retries, so a long newsletter from one sender can fail for good.
3. **The client limit is shared by all of a client's tenants.** 300 calls a minute is Suite Cloud's whole budget for creating and managing every tenant.
4. **The fixed window lets twice the limit through in seconds** across a minute boundary. This follows from the design; a sliding window would not.
5. **A large archive can stop half-way.** Archiving the 67 load tenants (1335 accounts) with `delete_data` filled the bench's background queue: one tenant's `purge_directory` failed with `QueueOverloaded` ("Too many queued background jobs (1000)") and left its 1000-member list and its domain behind. Nothing ran it again. Running `purge_directory` by hand finished it, since it deletes one document at a time.
6. Minor: Mailroom accepted a catch-all address that was not an account.

## Not measured

A multi-node cluster and a node upgrade under load (MAIL-13), Mailroom behind more than one web process, whether a message to a list counts as one recipient or as its members against the daily send limit, the sending-usage WebHook under load, and JMAP push to Suite.
