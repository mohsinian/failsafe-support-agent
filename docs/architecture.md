# Growing to 200 brands and 1 million messages a day

1 million a day is **12 messages a second on average**; I plan for **120 a second** at the evening peak. The rules that keep today's version safe stay: the model only *understands*, code *decides*, the database *enforces*, and nothing depends on a message arriving once.

```mermaid
flowchart LR
  CH[Chat channels] -->|signed webhook| IN[Ingress API<br/>verify, deduplicate, store]
  IN --> Q[[Queue, ordered per<br/>brand and customer]]
  Q --> W[Message workers<br/>scale with queue age]
  W <--> MG{{Model gateway<br/>primary, fallback, rules<br/>circuit breaker, budgets}}
  W <--> DB[(Postgres<br/>row-level security<br/>partitioned by brand)]
  W --> OB[[Reply outbox]] --> CH
  RW[Refund workers] <--> DB
  RW -->|one key per order| PAY[Payment provider]
  AP[Approvers] --> ADM[Approvals and audit] <--> DB
  DB --> MON[Metrics, alerts,<br/>daily reconciliation]
```

## Data isolation

- **Identity comes from the channel, proven.** Each brand's webhook is signed with its own secret. Today one secret for all brands can be required (`WEBHOOK_SECRET`); without it, the brand and phone in the request body are trusted.
- **The same three layers.** Code builds a scope of one brand and one phone from that identity; Postgres row-level security allows only those rows; the model is shown only that customer's orders and that brand's policy.
- **Brand first in every key and partition**, so no query can be written without it, and a large brand can be moved to its own database later.
- **One brand cannot harm another:** per-brand rate limits and model budgets; approvers sign in through the company's single sign-on and see their own brands.
- CI keeps failing if any table lacks row-level security.

## Queues and ordering

- The ingress only verifies, records the event (unique per brand and id) and queues it, then answers at once. Replies go back through the channel from an **outbox** table, so a crash cannot lose or repeat one.
- The queue is **first-in first-out per brand and customer** (SQS FIFO message groups, or Kafka keys): one customer's messages are handled in turn, different customers in parallel.
- Queues deliver **at least once**. That is safe here because the event is claimed once and its action, audit row and reply commit together. This is the failure behind the past double refunds.
- The `seq` check stays: the queue keeps arrival order, not the order the customer sent.
- A message that keeps failing goes to a dead-letter queue and becomes a handover.
- Refund workers are their own service, paced to the provider's rate limit.
- A connection pooler in transaction mode works unchanged, because the app sets brand and phone per transaction.

## Models and monthly cost

Primary GLM-5.3-Flash, fallback Gemini 3.5 Flash-Lite, then keyword rules that change nothing. Two companies, so one outage does not take both. At list prices and about 800 tokens in and 65 out, 30 million messages a month cost:

| Item | USD a month (estimate) |
|---|---|
| Primary model, USD 0.00015 a message | 4,500 |
| The same, caching the fixed part of the prompt | about 3,000 |
| Fallback for 3% of messages | 400 |
| Containers, database with a replica, queue, logs | 1,000 to 2,000 |
| **Total** | **about 4,500 to 7,000** |

The model is the largest line, and stays far under USD 0.005 a message. The first change needed at this size is a **circuit breaker**: today each message waits out a failing provider's timeout, which at 120 a second would fill every worker. The model call should also get its own concurrency limit and each provider a paid quota agreed in advance.

## Monitoring

Today `/dashboard` shows most of this from the database. Queue age and reconciliation are not built.

Per brand, with alerts:

- queue age and reply time (95th percentile);
- model errors, share of messages on the fallback and on the rules;
- handover rate, and replies blocked by the check (a jump means the model or prompt changed);
- cost per message and the day's spend against budget;
- refunds needing a person, and approvals waiting too long;
- **a daily reconciliation with the provider: any order with two refunds pages someone.**

## Rollback

- Images are built once per commit; a release goes to 5% of brands first and rolls back by itself if errors or handovers jump.
- Database changes only add in one release and remove in a later one, so the previous version always runs.
- A new prompt or model is a release: the real-model cases must pass before it goes out.
- A wrong policy is data: publish the previous version with today's date. No deploy.

## The two choices I am least sure about

1. **One shared database with row-level security for all brands.** It is cheap and simple, and the database itself refuses cross-brand reads. But one mistake, such as a new table without a policy, affects every brand at once. A brand that requires separation, or grows to a large share of traffic, would change my answer.
2. **One small model call per message, with no memory of the conversation.** It is cheap, fast and has nothing to misuse. But real customers answer "yes" or "the other one", and today those reach a person. If that handover rate is high, we would need conversation state, which is the riskiest thing to add to an isolation design. I would measure it on one brand before building.
