# Postmortem: refunds paid twice, 18 December 2026

**Summary.** Between 02:00 and 02:28, **12 of 60 refunds were paid twice**. **BDT 16,510** left the account that was not owed (BDT 89,100 sent for BDT 72,590 of refunds). There were two separate causes. Nothing in the system noticed: Finance heard about it afterwards.

## Which orders

| Cause A: message handled twice | BDT extra | Cause B: retried after a timeout | BDT extra |
|---|---|---|---|
| ORD-3007 | 1,900 | ORD-3004 | 820 |
| ORD-3020 | 1,600 | ORD-3013 | 1,600 |
| ORD-3033 | 1,900 | ORD-3022 | 1,450 |
| ORD-3046 | 1,600 | ORD-3031 | 1,900 |
| ORD-3059 | 650 | ORD-3040 | 820 |
| | | ORD-3049 | 820 |
| | | ORD-3058 | 1,450 |
| **5 orders** | **7,650** | **7 orders** | **8,860** |

## Root causes

**A. The queue gave one message to two workers.** Five model calls took 41 seconds (every other one took under 2.5). The queue waits 30 seconds for a worker to finish, then hands the message to another. The second worker paid; the first then finished its model call and paid again. *In the log: two `queue.receive` lines and two successful payments for one order.*

**B. A timeout was treated as a failure.** The payment client gave up after 5 seconds. The provider completes slow requests, at about 8 seconds, so the money had moved when the worker sent it again. *In the log: a `ReadTimeout`, then `attempt=2`. Only one success is logged for each, so counting successes misses all 7.*

**Why either one could cost money.** No step asked "has this order already been refunded?" before paying: not the worker, which saved nothing before calling the provider, and not the provider, which took the second request as a new refund (nothing in the log shows an idempotency key was sent).

## What is certain, and what is not

Cause A is certain: the provider answered success twice. Cause B rests on the finance report's statement that slow requests are completed. **Confirm the 12 against the provider's records before contacting customers or reversing anything.**

## Immediate fix

1. Turn automatic refunds off and let a person send them until step 4 is live.
2. Get the provider's records; confirm these 12, and search earlier nights for the same two patterns.
3. Finance decides how to recover BDT 16,510, telling each customer before any reversal.
4. Patch: send the same idempotency key (one per order) on every attempt; wait longer than the provider takes; raise the queue's timeout above the slowest model call. The last two only narrow the window; the key closes it.

## What stops it happening again

The new service does not depend on timing being lucky:

- **One refund row per order**, enforced by the database, saved as "sending" *before* the provider is called.
- **Ask first:** before every attempt it asks the provider what it already has for that order.
- **One key per order** on every attempt. A timeout means "unknown", never "failed".
- **A message is acted on once**, however often it arrives: tests replay cause A (a redelivery while the model is still thinking) and cause B (a payment that answers late), and get one payment.
- Model calls are cut off after 8 seconds (6 for the fallback).

Still to add before real money: a **daily reconciliation** with the provider that alerts on any order with two refunds, and confirmation that the real provider honours idempotency keys and keeps them.
