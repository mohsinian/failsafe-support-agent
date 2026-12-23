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
