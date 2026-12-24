# AI usage log

The submission must say which AI coding tools were used and where they were wrong. Append an entry whenever a suggestion is wrong or gets corrected.

**Tools used:** Claude Code (Anthropic), for planning and the project scaffold.

## Where the AI was wrong

| Date | What it said | What was right | How it was caught |
|---|---|---|---|
| 2026-12-23 | Offered Cloudflare Workers as a possible host before reading the brief. | The payment mock is a plain Python server that must run unchanged, and refunds need long-running background work, so Workers does not fit. | Reading the brief and `mock_payments.py`. |
| 2026-12-23 | Recommended one Render service running both the app and the payment mock, to stay within free hours. | Two services. Killing the app must not also wipe the provider's memory, and the free hours do cover two services for this period. | Rechecking the crash-safety requirement and the hours arithmetic. |
| 2026-12-23 | Described the incident from the tail of the log as "two workers paying the same order", implying one cause. | There are two causes and 12 double refunds, 7 of which show only one success line in the log. | Reading the whole log against `incident/report.txt`. |
| 2026-12-23 | Showed row-level security SQL (`ENABLE ROW LEVEL SECURITY` plus a policy) and called it the layer that makes a leak impossible. | As written it could filter nothing: Postgres skips RLS for the table's owner, and Neon's default role also has `BYPASSRLS`. The app needs its own SQL-created role that owns no tables, `FORCE ROW LEVEL SECURITY`, and a test that proves other customers' rows are hidden. | Checking Neon's role documentation while scaffolding, before any table existed. |
| 2026-12-23 | Planned policy versions as stored text only. | Code enforces rules such as when cancelling is allowed, so a new text alone would change nothing without a redeploy. A version needs machine-readable rules as well as the text. | Writing the detailed spec. |
| 2026-12-23 | Said a refund still being sent when the payment provider restarts would go to a human. | The service has no way to detect that the provider restarted. It can only rely on the provider remembering idempotency keys, which is a stated limit. | Writing the detailed spec. |
| 2026-12-24 | Wrote a test for "the customer setting does not carry over" that assumed the pool would hand back the same connection. | It handed back a different one, where there is nothing to carry over, so the test would have proved nothing. It now uses a pool of exactly one connection. | The test's own check of the connection's process id failed on the first run. |
| 2026-12-24 | Wrote a kill-and-restart test that killed the app as soon as one payment was unrecorded, and it passed. | Each kill landed on the first payment after a start, so the app never got far before dying: the pass proved much less than it seemed. Each round now finishes at least 10 refunds before the kill. | Reading the test's own counts: every refund was still unfinished after each kill. |
| 2026-12-24 | Said the owner's Z.ai key would not work for the app if it came with a Coding Plan subscription. | The key works on the general API (`/api/paas/v4`). The real limit is narrower: Z.ai's terms forbid using the subscription itself (the coding endpoint) outside supported tools. "Allowed" and "works" are different claims. | The owner had called the model directly before, and one test request confirmed it. |
