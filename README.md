# Failsafe support agent

A customer support agent for a retail group with three brands. It answers order messages in Bangla, English and Banglish, and is built to stay correct when things go wrong: duplicate messages, payment timeouts, restarts and prompt injection.

**Status: in progress.** The orders export is cleaned, [reported on](docs/orders-cleaning-report.md) and loaded into Postgres, where one customer cannot read another's rows. The brands' policies are stored as versions with a start date.

`POST /webhook` handles a message: it looks up, cancels, changes an address, opens a refund request or hands over, and never acts twice on a redelivery. Approved refunds are paid through the client's mock by background workers, and people approve them on a page or an API. A language model reads each message, with a second one as fallback; without either, keyword rules only look orders up or hand over.

## Run it locally

Needs Python 3.11. Commands are PowerShell, run from the repo root.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

Then start the app and the payment mock in two terminals:

```powershell
.venv\Scripts\python -m uvicorn app.main:app --reload
```

```powershell
.venv\Scripts\python assignment\fde-data-pack\mock_payments.py
```

| URL | What it tells you |
|---|---|
| `http://localhost:8000/health` | The app is running |
| `http://localhost:8000/ready` | The app can reach its database (503 if none is configured) |
| `http://localhost:9000/refunds` | Refunds the mock has recorded |

To rebuild the orders cleaning report: `.venv\Scripts\python -m app.orders_report`.

To use a database, copy `.env.example` to `.env`, set `DATABASE_URL`, and set the database up once (running it again changes nothing):

```powershell
.venv\Scripts\python -m app.setup_db
```

Use a development database for this, never the live one: a running app pays whatever refunds are approved in its database, through whatever `PAYMENTS_URL` points at.

The database tests need Postgres. With `TEST_DATABASE_URL` or `DATABASE_URL` set, they create a database of their own and drop it afterwards. With neither, they are skipped. The crash test works the same way. It kills the app in the middle of paying 60 refunds, three times, and checks that none is paid twice or left unfinished:

```powershell
.venv\Scripts\python scripts\crash_test.py
```

The load test sends 200 messages, 50 at once with duplicates, then has two approvers decide every refund together, and checks that nothing happened twice ([results](docs/load-test-report.md)):

```powershell
.venv\Scripts\python scripts\load_test.py
```

With Docker instead, `docker compose up --build` starts the app, the mock and Postgres, with an approver `reviewer` / `local-demo-token-change-me`.

## Send a message

With the app running on a database:

```powershell
curl.exe -H "Content-Type: application/json" -d '@message.json' http://localhost:8000/webhook
```

`message.json` holds one line of `assignment/fde-data-pack/events.jsonl`. The same `event_id` sent again returns the stored reply with `"duplicate": true`.

## The models

Set `ZAI_API_KEY` (a Z.ai Standard API key, for GLM-5.3-Flash, asked first) and `GEMINI_API_KEY` (for Gemini 3.5 Flash-Lite, asked if GLM fails) in `.env`. Either alone works, and with neither the app still runs.

GLM-5.3-Flash needs a paid Z.ai balance. Without one, every message falls through to Gemini. `ZAI_MODEL=glm-4.7-flash` is free, but often too busy to answer.

**What a model does.** It gets the message, today's date, this customer's orders (no phone number) and the brand's policy, and answers with a small JSON form: what is wanted, in which language, which order. It cannot do anything. The code decides from the database and the brand's rules, and picks the order to change from what the customer wrote. The only model-written text a customer sees is an answer to a policy question, and it is sent only if every number in it can be traced to the policy or their orders.

**When a model fails.** Slow (8 seconds, then 6), down, blocked, cut short or not the shape asked for: the next model is tried. If none answers, one that said it was overloaded is tried once more. With none left, or after `LLM_DAILY_BUDGET_USD` is spent in a day, keyword rules take over. They change nothing: an order can be looked up, and everything else goes to a person, which the reply says. Every request is recorded in `llm_calls` with its tokens, cost and time.

To check the real models against the cases they should understand (it calls them, so it costs money, though well under a US cent):

```powershell
.venv\Scripts\python scripts\evaluate.py
```

Add `--only zai` or `--only google` to try one model alone, or `--only none` to see what happens with both down. The results are in the [evaluation report](docs/evaluation-report.md). In CircleCI the same run is started by hand: Trigger Pipeline with `evaluate_models` set to `true`, with `GEMINI_API_KEY` in the project's settings.

## Approve a refund

Approvers are listed in the `APPROVERS` setting (see `.env.example`) and see only their own brands. Open `/approvals` and sign in with the name and token, or use the API:

```powershell
curl.exe -u reviewer:local-demo-token-change-me http://localhost:8000/api/refunds
```

```powershell
curl.exe -u reviewer:local-demo-token-change-me -H "Content-Type: application/json" -d '@decision.json' http://localhost:8000/api/refunds/1/decision
```

`decision.json` holds `{"decision": "approve"}`. The decision is `approve`, `reject`, or `retry` for a refund whose payment needs a person. The first decision wins; a later one gets 409 with who made it.

**How a refund is paid.** A worker marks the row `sending`, then asks the provider what it has for that order. Only if the answer is "nothing" does it send the money, with one idempotency key per order. A refusal or a missing answer is retried after 1, 2, 4 … 60 seconds, eight times, and then a person is asked. Because the row is saved before the provider is called, a restarted app carries on where it stopped.

## See who did what

Open `/audit` with the same sign-in, or follow a refund's number on the approvals page. For one message or one refund it shows the text and reply, each step with who took it (the agent, an approver by name, a worker), the facts the step was based on, the policy version and the time, and every model request with its cost. The same as JSON:

```powershell
curl.exe -u reviewer:local-demo-token-change-me "http://localhost:8000/api/audit?tenant=aurora&event_id=e01"
```

```powershell
curl.exe -u reviewer:local-demo-token-change-me http://localhost:8000/api/refunds/1/audit
```

## Publish a policy

An approver marked `admin` can add a version with a start date. No deploy is needed. `rules` is what the code obeys and `text` is what the model reads; a rule left out means a person is asked.

`POST /api/policies` with `{"tenant": "bytekart", "effective_from": "2026-12-31", "text": "...", "rules": {"cancel": {"prepaid": {"allow": ["placed"]}}}}`. `GET /api/policies?tenant=bytekart` lists the versions and the one in force.

## Layout

| Path | Contents |
|---|---|
| `app/` | The service (FastAPI) |
| `tests/` | Automated tests |
| `scripts/` | The kill-and-restart test, the load test and the real-model evaluation |
| `docs/` | Reports and written documents |
| `assignment/fde-data-pack/` | The client's data, byte-for-byte as received. All names and numbers are invented. |
| `Dockerfile`, `docker-compose.yml` | One image; app, mock and database |
| `render.yaml` | Hosting defined as code |
| `.circleci/config.yml` | CI, gated deploy and rollback (CircleCI) |

## Deploy (Render and Neon)

1. Create a Neon Postgres project in the Singapore region.
2. In Render, choose New > Blueprint and select this repo. Enter `DATABASE_URL`, and set `PAYMENTS_URL` to the public URL of the mock service. For `DATABASE_URL`, use Neon's direct connection string (turn "Connection pooling" off, so the hostname has no `-pooler`): the app keeps its own pool. Set `APPROVERS` to the people who may approve refunds; without it nobody can. Set `GEMINI_API_KEY` and `ZAI_API_KEY` for the models; without them the app uses keyword rules. `/ready` lists the models that have a key.
3. In CircleCI, add this repo as a project. In the project settings, set the environment variable `RENDER_DEPLOY_HOOK_URL` to the app service's deploy hook.
4. Push to `main`. CircleCI tests the commit, then asks Render to deploy it.

**Database roles.** `DATABASE_URL` belongs to the database owner. Before the app starts, `app/setup_db.py` uses it to apply the migrations, load the data and set the passwords of two restricted roles (derived from the owner's, so there is nothing extra to configure). The app logs in as `agent_customer`, which row-level security limits to one customer of one brand at a time. The owner's string is still in the app's environment; in production, setup would run as a separate step.

**The release gate.** `deploy` runs only when the tests, the crash test, the load test and the container stack all pass. `/health` shows the commit that is live. Tried on 24 December: a commit that removed a safety check (`9d2182c`) failed two tests in CircleCI, so the stack and deploy jobs never ran and the live service kept the commit before it.

**Rollback.** In CircleCI, choose Trigger Pipeline, pick the branch `main`, put the full 40-character SHA of the last good commit in `rollback_sha`, and run it. Render serves that commit about a minute later, and `/health` shows it. Then revert the bad commit, or the next push deploys it again. A rollback does not undo database migrations. The recent ones only add, so the commit before still runs; rolling back across several releases has not been tried.

**Free tier limits.**
- Services sleep after 15 minutes without traffic. Point an uptime pinger at `/health` and at the mock's `/refunds`.
- Render may restart a free service at any time. The mock forgets its refunds when that happens.
- The refund workers look for work every 2 seconds (`REFUND_POLL_SECONDS`), so Neon never goes to sleep while the app is up: about 42 of the free plan's 100 compute hours a week.
- The mock is reachable by anyone who knows its URL, and has no sign-in: a stranger could record a refund there, which the app would then treat as already paid. A real provider would require a secret key.
- Gemini's free tier may use what it is sent to improve Google's products. That is acceptable here only because all the data is invented.

**Limits of the model handling.** A model that misreads a message can act on it, within the rules: if it took a question for "cancel", the customer's own order would be cancelled where the brand allows it. The daily budget is a safety net, not an exact limit: messages in flight together can each pass the check, and a request that times out is recorded as costing nothing, though the provider may bill it.
