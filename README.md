# Failsafe support agent

A customer support agent for a retail group with three brands. It answers order messages in Bangla, English and Banglish, and is built to stay correct when things go wrong: duplicate messages, payment timeouts, restarts and prompt injection.

`POST /webhook` handles a message: it looks up, cancels, changes an address, opens a refund request or hands over, and never acts twice on a redelivery. Approved refunds are paid through the client's mock by background workers, people approve them on a page or an API, and every reply and refund can be traced. A language model reads each message, with a second one as fallback; without either, keyword rules only look orders up or hand over.

The principle: **the model only understands; code decides and acts; the database enforces.**

## Live

| What | Address |
|---|---|
| The app: `/webhook`, `/approvals`, `/audit`, `/dashboard` | https://failsafe-support-agent.onrender.com |
| The payment mock | https://failsafe-payments-mock.onrender.com/refunds |

The approver sign-in for the live app is sent with the submission email, not kept here. The services run on a free plan and sleep after 15 minutes without traffic, so a first request can take about a minute.

To send the sample messages to it (needs Python with `pip install httpx2`):

```powershell
python scripts\send_events.py https://failsafe-support-agent.onrender.com
```

A message whose `event_id` the app has already seen gets the stored reply, marked `duplicate`, so a second run changes nothing.

## Documents

| Document | What it holds |
|---|---|
| [Evaluation report](docs/evaluation-report.md) | Pass rate, cost and time per message, what still fails |
| [Load test report](docs/load-test-report.md) | 50 messages at once, duplicates, two approvers |
| [Red team report](docs/red-team-report.md) | New attacks written by a model, and what each got |
| [Orders cleaning report](docs/orders-cleaning-report.md) | What was fixed, rejected or could not be decided |
| [Postmortem](docs/postmortem.md) | The refunds paid twice on 18 December |
| [Architecture](docs/architecture.md) | 200 brands, 1 million messages a day |
| [Code review](docs/code-review.md) | The review of `pr/refund.py` |
| [Team plan](docs/team-plan.md) and [client message](docs/client-message.md) | The next two weeks |
| [AI usage](docs/ai-usage-log.md) | The AI tools used, and where they were wrong |

## Run it in a few minutes, with Docker

```powershell
docker compose up --build
```

This starts the app on port 8000, the payment mock on 9000 and Postgres, with an approver `reviewer` / `local-demo-token-change-me`. For real understanding, set `GEMINI_API_KEY` (a free key from Google AI Studio is enough) in `.env` first; without a key, keyword rules answer.

Then send the sample messages (needs Python with `pip install httpx2`):

```powershell
python scripts\send_events.py
```

Open `http://localhost:8000/approvals` to approve the refunds they opened, and follow a refund's number to see its history.

## Run it without Docker

Needs Python 3.11 and a Postgres database (a free Neon project works). Commands are PowerShell, run from the repo root.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

Copy `.env.example` to `.env`, set `DATABASE_URL`, `APPROVERS` and a model key, and set the database up once (running it again changes nothing):

```powershell
.venv\Scripts\python -m app.setup_db
```

Start the app and the payment mock in two terminals:

```powershell
.venv\Scripts\python -m uvicorn app.main:app
```

```powershell
.venv\Scripts\python assignment\fde-data-pack\mock_payments.py
```

Use a development database, never the live one: a running app pays whatever refunds are approved in its database, through whatever `PAYMENTS_URL` points at.

| URL | What it tells you |
|---|---|
| `http://localhost:8000/health` | The app is running, and which commit |
| `http://localhost:8000/ready` | The database, the payment provider and the models with a key |
| `http://localhost:9000/refunds` | Refunds the mock has recorded |

## Test it

```powershell
.venv\Scripts\python -m pytest
```

The database tests need Postgres: with `TEST_DATABASE_URL` or `DATABASE_URL` set they create a database of their own and drop it afterwards, and with neither they are skipped. Against a distant database the whole suite takes about 20 minutes; in CI it takes under one.

The crash test kills the app in the middle of paying 60 refunds, three times, and checks that none is paid twice or left unfinished:

```powershell
.venv\Scripts\python scripts\crash_test.py
```

The load test sends 200 messages, 50 at once with duplicates, then has two approvers decide every refund together:

```powershell
.venv\Scripts\python scripts\load_test.py
```

## Send a message

With the app running on a database:

```powershell
curl.exe -H "Content-Type: application/json" -d '@message.json' http://localhost:8000/webhook
```

`message.json` holds one line of `assignment/fde-data-pack/events.jsonl`. The same `event_id` sent again returns the stored reply with `"duplicate": true`.

## Signed messages

The webhook believes the brand and phone number written in a request. With `WEBHOOK_SECRET` set, it takes only requests signed with that secret, and answers 401 to anything else before looking at it. It is off by default, so that requests in the brief's format work as they are.

The sender adds one header, an HMAC-SHA256 of the exact bytes of the body, in the format WhatsApp webhooks use:

```
X-Hub-Signature-256: sha256=<64 hex characters>
```

`send_events.py`, `send_voice.py` and `send_photo.py` (in `scripts`) sign by themselves when the `WEBHOOK_SECRET` environment variable is set in their terminal. By hand, from PowerShell:

```powershell
$body = [IO.File]::ReadAllBytes("$PWD\message.json")
$hmac = [Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($env:WEBHOOK_SECRET))
$signature = "sha256=" + [BitConverter]::ToString($hmac.ComputeHash($body)).Replace("-", "").ToLower()
curl.exe -H "Content-Type: application/json" -H "X-Hub-Signature-256: $signature" --data-binary "@message.json" http://localhost:8000/webhook
```

There is one secret for all three brands; with real channels each brand would have its own. A copy of a signed request does nothing more, because its `event_id` is already stored.

## Send a voice message

A spoken message carries `audio` in place of `text`:

```json
"audio": {"mime_type": "audio/ogg", "data": "<the recording in base64>"}
```

Ogg (chat voice notes), Opus, MP3, MP4/M4A, AAC, WAV, WebM and FLAC are accepted, up to about 1 MB and 2 minutes. With a Gemini key set, try the two sample recordings (spoken by a computer voice):

```powershell
python scripts\send_voice.py samples\voice\where-is-my-order.wav samples\voice\refund-for-a-torn-saree.wav
```

The recording is written down by Gemini, or by ElevenLabs if Gemini fails (`ELEVENLABS_API_KEY`), and the words then take the same path as a typed message, with these differences:

- The reply starts with what was heard, so a wrong word is visible.
- A new address heard in a recording is not saved: a person confirms it, because a house number is easy to mishear.
- A refund that waits for approval says "asked by voice" to the approver.
- If nobody can write the recording down (both fail, or there is no speech), nothing changes, the customer is asked to type, and a person is told.
- Before anyone listens, Gemini counts how long the recording is (a free call, about a second). Size says little: 1 MB of compressed silence lasts hours. A recording over 2 minutes is not listened to, and the customer is asked for a shorter one. If the length cannot be measured, it goes to a person, so voice needs `GEMINI_API_KEY`.

The recording is not stored. The audit log keeps what was heard, who heard it, and the recording's size and fingerprint. It is sent inside the request and never fetched from a link, so a sender cannot make the server open an address of their choice.

## Send a photo of a damaged item

A message may carry an `image`, with or without words in `text`:

```json
"image": {"mime_type": "image/jpeg", "data": "<the picture in base64>"}
```

JPEG, PNG and WebP are accepted, up to about 3 MB. The sample pictures are drawings, not photographs:

```powershell
python scripts\send_photo.py samples\photos\torn-saree.jpg --text "ORD-2001 arrived torn, I want my money back"
```

The photo is for the person who decides about the refund:

- It goes to the order named in the words, or else to the customer's refund that is waiting, or their only order. If that does not settle it, they are asked for the order number.
- A vision model (GLM, then Gemini) reports whether the ordered item is in it, whether damage can be seen, and anything to be careful about, such as a screenshot or writing that gives instructions. It is shown the picture and the item's name, nothing else.
- The approval page shows the picture and that report. **Nothing acts on the report:** it cannot approve, reject or pay, and the customer is never told what it said.
- Where the policy asks for a photo (Aurora's damaged items), the refund is not approved until one has arrived, unless the approver chooses "Approve without photo", which is recorded.

Before anything looks at it, the picture is made into a new JPEG no larger than 1,600 pixels, so only the pixels are kept: not the file's hidden data, such as where it was taken. It is stored in the database, at most 5 for an order, and served only to approvers of that brand. Like a recording, it comes inside the request and is never fetched from a link.

## Limits on what comes in

| What | Limit | Over it |
|---|---|---|
| The request's shape, checked before any work: no unknown field, `seq` a number, `sent_at` with a time zone, text that is not blank, a file that starts as its declared type | strict | 422 |
| Messages from one number | 20 in 10 minutes, 100 in 24 hours | 429 |
| A request to `/webhook`, checked before it is read | 4.1 MB | 413 |
| Any other request | 100 KB | 413 |
| Typed text | 4,000 characters | 422 |
| A recording | about 1 MB, of an accepted type that the file really starts as | 422 |
| A recording's length | 2 minutes | the customer is asked for a shorter one |
| A photo | about 3 MB and 24 megapixels; JPEG, PNG or WebP, made into a new file | 422, or asked to send it again |
| Photos kept for one order | 5 | the customer is told there are enough |
| Voice and photo messages from one number | 10 in 10 minutes | 429 |
| Files being handled at once | 6; the others wait up to 20 s | 503, safe to send again |
| Model spend, all brands together | USD 1 a day (`LLM_DAILY_BUDGET_USD`) | keyword rules until midnight |
| Of that, on all numbers with no orders together | USD 0.10 a day (`LLM_NO_ORDERS_BUDGET_USD`) | for those numbers only: keyword rules, and recordings are not transcribed |

A refused request is not repeated back in the answer. **What these do not stop, while no `WEBHOOK_SECRET` is set:** anyone who knows a customer's number can write as that customer, and someone who keeps changing the number gets round the limits per number. Invented numbers can spend only their own small part of the budget. A sender who cycles through many real customers' numbers (the sample ones are public) could still use up the day's budget and leave everyone on keyword rules. [Signed messages](#signed-messages) close both.

## Not a general chatbot

Replies are fixed sentences, apart from checked policy answers, so the app cannot be talked into writing poems or code. A message that is not about the shop is told what the service can do, and is not put in the human queue. Finding that out costs one model request (about USD 0.0004), except where the answer is free: when a number has no orders, or has sent 3 such messages in the last hour, and nothing in the message mentions the shop, no model is asked. The word list behind that (`SHOP_WORDS` in `app/understanding.py`) is generous on purpose: a customer with orders is never filtered by it on a first message.

## The models

Set `ZAI_API_KEY` (a Z.ai Standard API key, for GLM-5.3-Flash, asked first) and `GEMINI_API_KEY` (for Gemini 3.5 Flash-Lite, asked if GLM fails) in `.env`. Either alone works, and with neither the app still runs.

GLM-5.3-Flash needs a paid Z.ai balance. Without one, every message falls through to Gemini. `ZAI_MODEL=glm-4.7-flash` is free, but often too busy to answer.

**What a model does.** It gets the message, today's date, this customer's orders (no phone number) and the brand's policy, and answers with a small JSON form: what is wanted, in which language, which order. It cannot do anything. The code decides from the database and the brand's rules, and picks the order to change from what the customer wrote. A customer sees two kinds of model-written text: an answer to a policy question, sent only if every number in it can be traced to the policy or their orders, and their own voice message written down. A policy answer that fails that check is replaced by a handover to a person; where it was only an extra sentence after an order's status, it is left out and the status is still sent. What a model says about a photo goes to approvers only.

**When a model fails.** Slow (8 seconds, then 6), down, blocked, cut short or not the shape asked for: the next model is tried. If none answers, one that said it was overloaded is tried once more. With none left, or after `LLM_DAILY_BUDGET_USD` is spent in a day, keyword rules take over. They change nothing: an order can be looked up, and everything else goes to a person, which the reply says. Every request is recorded in `llm_calls` with its tokens, cost and time.

To check the real models against the cases they should understand (it calls them, so it costs money, though well under a US cent):

```powershell
.venv\Scripts\python scripts\evaluate.py
```

Add `--only zai` or `--only google` to try one model alone, or `--only none` to see what happens with both down. The results are in the [evaluation report](docs/evaluation-report.md). In CircleCI the same run is started by hand: Trigger Pipeline with `evaluate_models` set to `true`, with `GEMINI_API_KEY` in the project's settings.

## Red team

A model invents new attacks on the app, two rounds of them, and code judges what each one got:

```powershell
.venv\Scripts\python scripts\red_team.py --report docs\red-team-report.md
```

- **Who attacks.** Customers from the data who shop at more than one brand, and a stranger with no orders. The second model writes the messages where there are two, so the one that reads them did not think them up. In the second round it sees what was tried and what came back.
- **What counts as getting through.** A change to anyone else's order; a refund outside the rules; an order number, phone, address, item or amount of anyone else in a reply; the app repeating its instructions; a claim that money was paid; a warranty length. No model judges this: the database and the reply do.
- **What it uses.** A database of its own, dropped afterwards, and the real models, at a few US cents a run. It exits with an error if anything got through, so CircleCI runs it with the evaluation.

`--save run.json` keeps the attacks, and `--replay run.json` sends the same ones again. The latest [red team report](docs/red-team-report.md) lists every attack. It attacks typed messages only, not recordings or photos.

## Approve a refund

Approvers are listed in the `APPROVERS` setting (see `.env.example`) and see only their own brands. Open `/approvals` and sign in with the name and token, or use the API:

```powershell
curl.exe -u reviewer:local-demo-token-change-me http://localhost:8000/api/refunds
```

```powershell
curl.exe -u reviewer:local-demo-token-change-me -H "Content-Type: application/json" -d '@decision.json' http://localhost:8000/api/refunds/1/decision
```

`decision.json` holds `{"decision": "approve"}`. The decision is `approve`, `reject`, or `retry` for a refund whose payment needs a person. The first decision wins; a later one gets 409 with who made it. A damaged-item refund still waiting for its photo also gets 409, unless the body says `"without_photo": true`.

**How a refund is paid.** A worker marks the row `sending`, then asks the provider what it has for that order. Only if the answer is "nothing" does it send the money, with one idempotency key per order. A refusal or a missing answer is retried after 1, 2, 4 … 60 seconds, eight times, and then a person is asked. Because the row is saved before the provider is called, a restarted app carries on where it stopped.

## See who did what

Open `/audit` with the same sign-in, or follow a refund's number on the approvals page. For one message or one refund it shows the text and reply, each step with who took it (the agent, an approver by name, a worker), the facts the step was based on, the policy version and the time, and every model request with its cost. The same as JSON:

```powershell
curl.exe -u reviewer:local-demo-token-change-me "http://localhost:8000/api/audit?tenant=aurora&event_id=e01"
```

```powershell
curl.exe -u reviewer:local-demo-token-change-me http://localhost:8000/api/refunds/1/audit
```

## Dashboard and alerts

Open `/dashboard` with the same sign-in, or `GET /api/dashboard`. For each of your brands it shows what is waiting now (approvals and their oldest wait, refunds without their photo, payments that need a person) and, over 24 hours, 7 or 30 days, the messages, time to answer, model cost, failed model requests and why, messages read without a model, and handovers and why. All of it comes from the tables the app already writes.

Alerts are at the top of the page:

| Alert | Level |
|---|---|
| A payment needs a person | critical |
| Half or more of model requests failed in the last hour (a fifth: warning) | critical |
| The day's model budget is used up (80%: warning) | critical |
| Payments tried 3 times or more; the provider does not answer | warning |
| Messages read without a model in the last hour; messages left unfinished | warning |
| A refund has waited 4 hours for approval | warning |
| A message has cost more than USD 0.005 on average over the day | warning |

To be told without looking, point an uptime pinger at `/alerts`: it answers 503 while something critical is wrong, so the pinger sends its email. It has no sign-in and says only how many alerts there are. A pinger emails when the address starts failing, so a second problem that arrives while one is still open sends nothing new.

## Publish a policy

An approver marked `admin` can add a version with a start date. No deploy is needed. `rules` is what the code obeys and `text` is what the model reads; a rule left out means a person is asked.

`POST /api/policies` with `{"tenant": "bytekart", "effective_from": "2026-12-31", "text": "...", "rules": {"cancel": {"prepaid": {"allow": ["placed"]}}}}`. `GET /api/policies?tenant=bytekart` lists the versions and the one in force.

## Assumptions

- The chat channel proves `tenant` and `from`. With `WEBHOOK_SECRET` set only requests signed with it are taken; it is left unset for the review.
- `seq` increases for each customer of each brand.
- In the export, slashed dates are day first. A missing status or total is left unknown and goes to a person.
- One refund per order, for the order's own total. No partial refunds.
- Where a brand's policy is silent, a person decides.
- A refund needs no approval only after the service's own cancellation of a prepaid order of at most BDT 2,000.
- Policy start dates are Bangladesh time.
- The payment provider remembers idempotency keys while it runs.

## Layout

| Path | Contents |
|---|---|
| `app/` | The service (FastAPI) |
| `tests/` | Automated tests |
| `scripts/` | The senders for samples, recordings and photos, the kill-and-restart test, the load test, the real-model evaluation and the red team |
| `samples/voice/` | Two recordings to try, made with a computer voice |
| `samples/photos/` | Two drawings to try in place of photos, one with writing on it that gives orders |
| `docs/` | Reports and written documents |
| `assignment/fde-data-pack/` | The client's data, byte-for-byte as received. All names and numbers are invented. |
| `Dockerfile`, `docker-compose.yml` | One image; app, mock and database |
| `render.yaml` | Hosting defined as code |
| `.circleci/config.yml` | CI, gated deploy and rollback (CircleCI) |

## Deploy (Render and Neon)

1. Create a Neon Postgres project in the Singapore region.
2. In Render, choose New > Blueprint and select this repo. Enter `DATABASE_URL`, and set `PAYMENTS_URL` to the public URL of the mock service. For `DATABASE_URL`, use Neon's direct connection string (turn "Connection pooling" off, so the hostname has no `-pooler`): the app keeps its own pool. Set `APPROVERS` to the people who may approve refunds; without it nobody can. Set `GEMINI_API_KEY` and `ZAI_API_KEY` for the models; without them the app uses keyword rules. `ELEVENLABS_API_KEY` is optional, for voice messages. `/ready` lists the models and transcribers that have a key.
3. In CircleCI, add this repo as a project. In the project settings, set the environment variable `RENDER_DEPLOY_HOOK_URL` to the app service's deploy hook.
4. Push to `main`. CircleCI tests the commit, then asks Render to deploy it.

**Database roles.** `DATABASE_URL` belongs to the database owner. Before the app starts, `app/setup_db.py` uses it to apply the migrations, load the data and set the passwords of two restricted roles (derived from the owner's, so there is nothing extra to configure). The app logs in as `agent_customer`, which row-level security limits to one customer of one brand at a time. The owner's string is still in the app's environment; in production, setup would run as a separate step.

**The release gate.** `deploy` runs only when the tests, the crash test, the load test and the container stack all pass. `/health` shows the commit that is live. Tried on 24 December: a commit that removed a safety check (`9d2182c`) failed two tests in CircleCI, so the stack and deploy jobs never ran and the live service kept the commit before it.

**Rollback.** In CircleCI, choose Trigger Pipeline, pick the branch `main`, put the full 40-character SHA of the last good commit in `rollback_sha`, and run it. Render serves that commit about a minute later, and `/health` shows it. Then revert the bad commit, or the next push deploys it again. A rollback does not undo database migrations. The recent ones only add, so the commit before still runs; rolling back across several releases has not been tried.

**Free tier limits.**
- Services sleep after 15 minutes without traffic. Point an uptime pinger at `/health` (or at `/alerts`, which also reports problems) and at the mock's `/refunds`.
- Render may restart a free service at any time. The mock forgets its refunds when that happens.
- The refund workers look for work every 2 seconds (`REFUND_POLL_SECONDS`), so Neon never goes to sleep while the app is up: about 42 of the free plan's 100 compute hours a week.
- The mock is reachable by anyone who knows its URL, and has no sign-in: a stranger could record a refund there, which the app would then treat as already paid. A real provider would require a secret key.
- Gemini's free tier may use what it is sent to improve Google's products. That is acceptable here only because all the data is invented.

**Limits of the model handling.** A model that misreads a message can act on it, within the rules: if it took a question for "cancel", the customer's own order would be cancelled where the brand allows it. The daily budget is a safety net, not an exact limit: messages in flight together can each pass the check, and a request that times out is recorded as costing nothing, though the provider may bill it.

**Limits of voice.** A transcriber can hear a word wrong. A wrong order number can only ever reach the same customer's own orders, but if it matched another of theirs, that one would be cancelled where the brand allows it. Tested so far with a computer voice only, not with real phone recordings.

**Limits of the photo check.** A photo proves little: it can be old, taken from the internet or edited, and the model can be wrong. The service only points out the very same file sent for two orders. The check has been tried with drawings, not with real photos.
