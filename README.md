# Failsafe support agent

A customer support agent for a retail group with three brands. It answers order messages in Bangla, English and Banglish, and is built to stay correct when things go wrong: duplicate messages, payment timeouts, restarts and prompt injection.

**Status: in progress.** The orders export is cleaned and [reported on](docs/orders-cleaning-report.md). `POST /webhook` validates a message and still returns `501 Not Implemented`.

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

To use a database, copy `.env.example` to `.env` and set `DATABASE_URL`.

With Docker instead, `docker compose up --build` starts the app, the mock and Postgres.

## Layout

| Path | Contents |
|---|---|
| `app/` | The service (FastAPI) |
| `tests/` | Automated tests |
| `docs/` | Reports and written documents |
| `assignment/fde-data-pack/` | The client's data, byte-for-byte as received. All names and numbers are invented. |
| `Dockerfile`, `docker-compose.yml` | One image; app, mock and database |
| `render.yaml` | Hosting defined as code |
| `.circleci/config.yml` | CI, gated deploy and rollback (CircleCI) |

## Deploy (Render and Neon)

1. Create a Neon Postgres project in the Singapore region.
2. In Render, choose New > Blueprint and select this repo. Enter `DATABASE_URL`, and set `PAYMENTS_URL` to the public URL of the mock service. For `DATABASE_URL`, use Neon's direct connection string (turn "Connection pooling" off, so the hostname has no `-pooler`): the app keeps its own pool.
3. In CircleCI, add this repo as a project. In the project settings, set the environment variable `RENDER_DEPLOY_HOOK_URL` to the app service's deploy hook.
4. Push to `main`. CircleCI tests the commit, then asks Render to deploy it.

**Database role.** When tables are added, the app must not connect as the database owner. Postgres skips row-level security for a table's owner, and Neon's default role can bypass it as well. Create a separate role with SQL for the app.

**Rollback.** In CircleCI, choose Trigger Pipeline, pick the branch `main`, put the full 40-character SHA of the last good commit in `rollback_sha`, and run it. Render serves that commit about a minute later. Then revert the bad commit, or the next push deploys it again.

**Free tier limits.**
- Services sleep after 15 minutes without traffic. Point an uptime pinger at `/health` and at the mock's `/refunds`.
- Render may restart a free service at any time. The mock forgets its refunds when that happens.
- The mock is reachable by anyone who knows its URL.
