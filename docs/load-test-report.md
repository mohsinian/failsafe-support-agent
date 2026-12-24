# Load test report

24 December 2026. Script: `scripts/load_test.py`.

## What it does

The real app runs in its own process with four refund workers, on a fresh database, against the client's unchanged payment mock (which fails and answers late at random). A stand-in plays the language model and takes 1 second per answer.

1. 200 messages, each from its own customer: order lookups, cancellations (prepaid, so each opens an automatic refund), refund requests above the approval limit, and requests for a person. Every fourth message is delivered three times at once. 300 deliveries, 50 in flight.
2. Two approvers approve every waiting refund at the same moment.
3. It waits for the workers, then checks the database against the provider's records.

It fails if a message was handled twice, its copies got different replies, two approvers did not produce exactly one decision, an order was paid twice, or a refund was left unfinished.

## Result: passed

| Measure | Value |
|---|---|
| Deliveries (200 messages, with duplicates) | 300 |
| Orders cancelled / refunds created | 50 / 100 |
| Refunds decided by two approvers at once | 50, one decision each |
| Payments at the provider | 100, none twice |
| Refunds succeeded / needing a person | 100 / 0 |
| Told "still working, send again" (202) / "send it again" (503) | 7 / 0 |

## Speed, and what limits it

Measured on a PC in Bangladesh with the database in Singapore, about 65 ms away for every query:

| Measure | Value |
|---|---|
| Messages per second | 2.9 |
| Reply time, median / 95th percentile / slowest | 10.4 s / 12.6 s / 15.2 s |
| Time to pay all 100 refunds after approval | 73 s |

These times are **not** what a deployment would show, and they miss the 8 second target. A message takes a few dozen queries, so at 65 ms each it holds a database connection for seconds, and 50 messages queue for the 10 connections. The first limit is therefore the database connections, not the threads (100) or the model.

With the app and the database in the same region, a query takes a millisecond or two, so the same work holds a connection for well under a tenth of a second. CI runs this test on every push with Postgres on the same machine; the numbers are in the `test` job's `load-test.md` artifact.

## What it does not show

- A real model's rate limits. Free tiers allow only some requests a minute, so a real burst of 50 would push most messages to keyword rules or a person.
- The free hosting plan's limits (memory, sleeping services).
- More than one copy of the app. The database rules (one row per message and per order, conditional updates, `SKIP LOCKED`) are what would keep that safe, but it was not run.
