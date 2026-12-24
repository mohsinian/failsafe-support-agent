# Load test report

24 December 2026. Script: `scripts/load_test.py`.

## What it does

The real app runs in its own process with four refund workers, on a fresh database, against the client's unchanged payment mock (which fails and answers late at random). A stand-in plays the language model and takes 1 second per answer.

1. 200 messages, each from its own customer: order lookups, cancellations (prepaid, so each opens an automatic refund), refund requests above the approval limit, and requests for a person. Every fourth message is delivered three times at once. 300 deliveries, 50 in flight.
2. Two approvers approve every waiting refund at the same moment.
3. It waits for the workers, then checks the database against the provider's records.

It fails if a message was handled twice, its copies got different replies, two approvers did not produce exactly one decision, an order was paid twice, or a refund was left unfinished.

## Result: passed

The same checks passed in CI and on a PC.

| Measure | Value |
|---|---|
| Deliveries (200 messages, with duplicates) | 300 |
| Orders cancelled / refunds created | 50 / 100 |
| Refunds decided by two approvers at once | 50, one decision each |
| Payments at the provider | 100, none twice |
| Refunds succeeded / needing a person | 100 / 0 |

## Speed

| Measure | In CI: Postgres on the same machine | On a PC in Bangladesh, database in Singapore |
|---|---|---|
| Messages per second | 25.7 | 2.9 |
| Reply time, median | 1.14 s | 10.4 s |
| Reply time, 95th percentile | 1.50 s | 12.6 s |
| Reply time, slowest delivery | 1.72 s | 15.2 s |
| Told "still working, send again" (202) / "send it again" (503) | 0 / 0 | 7 / 0 |
| Time to pay all 100 refunds after approval | 103 s | 73 s |

Each reply includes the stand-in model's 1 second, so with the database next to the app the service itself adds about 0.14 s at the median. The target was a reply within 8 seconds at the 95th percentile; a real model adds its own time (5.6 s at the 95th percentile for Gemini, in the evaluation run).

The second column is **not** what a deployment would show. It is here because it shows the first limit: a message takes a few dozen queries, so at about 65 ms each it holds a database connection for seconds, and 50 messages queue for the 10 connections. Not the threads (100), and not the model. The time to pay depends mostly on how often the mock happens to answer late.

## What it does not show

- A real model's rate limits. Free tiers allow only some requests a minute, so a real burst of 50 would push most messages to keyword rules or a person.
- The free hosting plan's limits (memory, sleeping services).
- More than one copy of the app. The database rules (one row per message and per order, conditional updates, `SKIP LOCKED`) are what would keep that safe, but it was not run.
