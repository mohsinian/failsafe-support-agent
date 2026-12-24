# Team plan: two junior engineers, two weeks

**Goal:** ByteKart (whose policy is the most complete) live with real customers by the end of week 1, watched closely; Aurora and GreenLeaf at the end of week 2 if that week went well.

**Money and isolation stay mine:** the refund worker, the database rules and roles, and anything that decides a payment. The juniors may change them only with me pairing.

## Split

| | Junior A: the customer's side | Junior B: the operator's side |
|---|---|---|
| Week 1 | Connect the chat channel: verify its signature, take messages, send replies from an outbox with retries. | A list of customers waiting for a person, to mark as done; alerts on model failures and waiting approvals. |
| Done when | A repeated or unsigned delivery does nothing; a failed send is retried and never doubled. | A support agent sees a handover within a minute; stopping the model in staging raises an alert. |
| Week 2 | Answering a waiting customer from that list, through the same outbox. | A daily reconciliation with the payment provider; real, anonymised messages added to the model cases. |
| Done when | A handover is cleared without a database query. | A planted double refund is reported the next morning. |

Both, on Friday of week 2: a rehearsal of a model outage and a provider outage in staging.

## What we will not build

- A free-chatting agent that can call tools by itself.
- More automatic refunds than today's one case.
- Voice messages, or a model that approves anything from a photo.
- Fine-tuning, a vector database, per-brand code, or a JavaScript front end.

## How I check their work

- **The failure test comes first.** Before a feature, they write the test that shows how it could go wrong (a duplicate, a timeout, another customer's data).
- **Small pull requests**, reviewed by me the same day. The checklist is short: is anything paid or sent twice on a retry? is it saved before the outside call? where does the brand and phone come from? are secrets or phone numbers logged?
- **CI is the gate, not my memory:** tests, the kill test and the load test must pass to deploy; the real-model cases before a release.
- **A 15-minute demo every second day**, ending with them breaking their own feature in front of me.
- Each explains one piece of the money path back to me by the end of week 1. If they cannot, we pair before they go on.
