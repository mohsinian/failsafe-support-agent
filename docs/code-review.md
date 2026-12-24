# Code review: "Add refund endpoint" (`pr/refund.py`)

**Verdict: please don't merge this yet.** Thank you for putting it up. The shape is easy to follow and the approval limit is a named constant. But as written it can pay a customer twice, tell them they were paid when they were not, and let anyone skip approval. None of this shows up when testing locally, where the provider always answers quickly. Let's go through it together; I'm happy to pair on the rewrite.

## Blockers: money or data can be lost

**1. A retry can pay twice** (lines 12–20)
> If the provider moves the money and the answer is slow or lost, we get an exception and send it again, as a new refund. Please send an `Idempotency-Key` that is the same on every attempt for one order (`refund:{tenant}:{order_id}`), and before retrying, ask the provider whether it already has a refund for this order.

**2. It reports success when every attempt failed** (lines 21–24)
> After three failures we still mark the order `refunded` and return `ok`. The customer is told the money is on its way, and nothing will ever retry it. Only mark it refunded on a confirmed success; otherwise leave it "not finished" for a retry or a person.

**3. The caller decides whether it is approved** (lines 7, 10)
> `approved=True` is all it takes to refund any amount. Approval has to be something we look up: a record of who approved this refund, written by the approval screen.

**4. The amount comes from the caller** (lines 9–11)
> We never compare it with the order's total, so a refund can be larger than the order, or negative. `float("nan")` even passes the limit check, because `nan > 2000` is false. Please take the amount from our database, as a whole number of taka, never a float.

**5. SQL injection** (lines 8, 21)
> `order_id` is pasted into the query. With `' OR '1'='1` the `UPDATE` marks **every order of every brand** as refunded. Use parameters: `execute("... WHERE order_id = ?", (order_id,))`.

**6. Another brand's order** (lines 8, 21)
> `tenant` is accepted and then ignored, and order numbers repeat across brands. We can refund or change the wrong brand's order. Every query needs `tenant`, and the customer's phone when a customer is asking.

**7. The order is read and never looked at** (line 8)
> `row` is unused: no check that the order exists, was paid, or is not already refunded. Calling this twice refunds twice.

**8. The payment key is in the code and in the logs** (lines 3, 23)
> Anyone with the repo or the logs can move money. Read it from the environment, never print it, and **treat this one as leaked: it has to be replaced**, because it stays in git history even after we delete the line.

## Should fix before merge

**9. Nothing is saved before we call the provider** (lines 12–22)
> If the process dies mid-call, we don't know the refund was ever attempted. Save the refund as `sending` and commit first; then call; then record the result.

**10. Failures are all treated the same** (lines 13–20)
> No `timeout=`, so one stuck request can hang the worker for good. `except Exception: pass` hides our own bugs too. A 400 will never succeed on retry, and a 429 needs a pause. Set a timeout, catch `requests` errors only, back off, and stop after a limit with a person told.

**11. Two calls at once both pay** (lines 5, 7–22)
> Two requests for one order can pass the checks together. A unique row per order, or a conditional `UPDATE ... WHERE status = 'approved'`, lets only one through. The single SQLite connection shared across threads (`check_same_thread=False`) is not safe either.

## Worth changing

**12. No record of who did what** (line 23)
> Finance will ask. Write an audit row (who, order, amount, result, when) in the same transaction as the change, and use `logging` instead of `print`.

**13. No tests** 
> "Tested locally" only tries the good path. Please add tests with a fake provider that times out, answers 500, and answers late: each should end with one payment or a clear "needs a person".

**14. Small things** (line 10): `not approved` rather than `== False`; return the provider's refund id so it can be checked later.

## The shape I'd aim for

```text
refund(tenant, order_id):
    order  = our database, by tenant and order_id        # amount comes from here
    refund = the one refund row for this order           # create it, or stop if it exists
    if it needs approval and none is recorded: stop
    mark it "sending" and commit
    if the provider already has it: record that
    else: send, with the order's idempotency key and a timeout
    confirmed  -> "succeeded"
    unclear    -> try again later, same key; after N tries, a person
```
