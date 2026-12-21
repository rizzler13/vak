# Vāk

A voice-first commitment agent. You talk through your day, Vāk pulls out the
things you actually committed to, reads them back for confirmation, and turns
them into a plan that fits the time you have. It follows up with nudges and
an evening close-out, and when something slips it tries to work out why.

It supports English and Hindi, including code-mixed speech. Kannada works but
is in beta (see [Languages](#languages)).

## How it works

```
voice ──► STT ──► extraction (LLM) ──► read-back & confirm
                                            │
                                            ▼
        close-out ◄── nudges ◄── calendar ◄── capacity plan
```

One rule runs through the whole design: **the LLM handles language and
judgment, and code handles time math, scheduling and state.** The model
returns schema-validated JSON (what you said, what kind of commitment it is,
what's missing). Plain Python does the rest: resolving "tomorrow 7pm", sizing
the day, placing blocks, moving commitments between states.

- **Extraction**: commitments are parsed into a Pydantic schema. If
  validation fails it retries once, then asks you a clarifying question.
- **Temporal resolution**: deterministic, including Hindi "kal"
  (yesterday/tomorrow), which is resolved from verb tense.
- **Planning**: daily capacity is `min(available × 0.6, your p50 × 1.2)`.
  Tasks over 50 minutes get split, and anything that doesn't fit is cut
  from the bottom of the list. Every plan has one marked "minimum win".
- **State machine**: `PROPOSED → CONFIRMED → SHARPENED → SCHEDULED →
  IN_WINDOW → DONE / MISSED → DIAGNOSED`. Every transition is logged.
  A commitment deferred 3 times has to be shrunk or dropped.
- **Close-out**: missed tasks are classified into one of eight causes
  (`too_big`, `overplanned`, `forgot`, `low_energy`, …), each with a
  matching intervention.
- **Nudges**: delivered via Telegram, with quiet hours, a daily cap,
  and a backoff after two ignored nudges.
- **Profile**: built passively from what you actually do, with no
  questionnaires. Until there are 5 closed sessions, reports show a
  calibrating state instead of made-up numbers.
- **Safety**: crisis language (EN/HI/KN) suspends coaching and nudges for
  24 hours and points to Tele-MANAS (14416).

The longer reasoning behind these choices is in [DECISIONS.md](DECISIONS.md).

## Stack

| | |
|---|---|
| Backend | Python, FastAPI, WebSockets, SQLite (Turso in production) |
| STT | Deepgram Nova-2, or local `mlx-whisper` on Apple Silicon |
| LLM | Groq, with fallback to Cerebras and then OpenRouter |
| TTS | Cartesia if keyed, else Edge-TTS (EN/HI/KN); Kokoro for local dev |
| Frontend | Vanilla HTML/JS, Tailwind, Web Audio API |
| Auth | Firebase (Google + email) |
| Integrations | Google Calendar + Gmail drafts (per-user OAuth), Telegram, Notion |
| Hosting | Render free web service (Docker) + Turso |

The stack is picked so everything can run on free tiers.

## Getting started

Requires Python 3.10+.

```bash
git clone https://github.com/rizzler13/vak.git
cd vak

python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

cp backend/.env.example .env   # the app reads .env from the repo root
```

Fill in at least one LLM key (`GROQ_API_KEY` is the default) and
`DEEPGRAM_API_KEY`. To skip Deepgram on a Mac, set `USE_LOCAL_STT=true`.
Everything else is optional:

- No Turso credentials: everything is stored in `backend/data/commitments.db`.
- No Google credentials: the calendar falls back to a local store.
- No Telegram token: nudges are not sent.

The full list of settings is in [`backend/app/config.py`](backend/app/config.py).

Then run:

```bash
cd backend
python run.py
```

Open http://localhost:8000. On localhost you can sign in as a guest without
setting up Firebase.

The first run downloads the Kokoro TTS model (~80 MB) to `~/.cache/vak/`.

## Tests and evals

```bash
pip install pytest
pytest tests
```

The tests cover the state machine, temporal resolver, scheduler properties,
close-out, the Telegram end-to-end flow, the profiler and the safety path.
None of them call external APIs.

There are two eval scripts, and both need API keys:

```bash
python evals/run_eval.py        # extraction against 35 labelled transcripts
python evals/benchmark_stt.py   # Deepgram vs Whisper across languages
```

## Languages

English and Hindi are the primary languages. Kannada is **beta**: in
benchmarks, Deepgram returned nothing for Kannada script and mangled
code-mixed Kannada ("Naale ten am ge…" → "Nile ten and Jay…"). Because of
this, Kannada input always shows the transcript for confirmation before
anything is committed. Full results are in
[evals/BENCHMARK.md](evals/BENCHMARK.md).

## Deployment

Runs free on Render (Docker web service, no card) with data in Turso
(hosted SQLite). `render.yaml` describes the service.

One-time setup:

1. Create a Turso database and put its URL and token in `.env`:
   ```bash
   turso db create vak
   turso db show --url vak          # -> TURSO_DATABASE_URL
   turso db tokens create vak       # -> TURSO_AUTH_TOKEN
   ```
2. On render.com: New → Blueprint → pick this repo. Paste the keys from
   `.env` when asked (or Environment → "Add from .env").
3. Add `<service>.onrender.com` to Firebase → Authentication → Authorized domains.
4. On cron-job.org, ping `https://<service>.onrender.com/health` every 10 minutes.
   Free services sleep after 15 idle minutes and take about a minute to wake.

Every push to `main` redeploys. Check a deploy with the voice smoke test:

```bash
python deploy/test_ws.py https://<service>.onrender.com
```

The `Dockerfile` builds the production frontend with `deploy/build_frontend.py`,
which strips the localhost guest login, and serves it from the same container.
The free instance has 512MB RAM, so Kokoro is off there; TTS uses Cartesia if
`CARTESIA_API_KEY` is set, otherwise free Edge-TTS voices.

## Agent and Google

Each voice turn runs an agent loop: the LLM can call tools, code executes them,
and only the final answer is spoken. Dates and times are always resolved by
`temporal.py`, never by the model.

- **Commitments**: proposed first, read back, and confirmed only on a later turn
  (enforced in code).
- **Calendar**: reads your events; writes only to a separate "Vāk Commitments"
  calendar the app creates.
- **Gmail**: search, read and create drafts. There is no send tool.

To enable Google, create an OAuth client (Google Cloud console → APIs & Services):

1. Enable the Google Calendar API and Gmail API.
2. OAuth consent screen: External, Testing mode, add yourself (and up to 100
   testers) as test users. Testing mode has no review, but sign-ins expire
   after 7 days and users reconnect.
3. Credentials → OAuth client ID → Web application. Redirect URI:
   `https://<service>.onrender.com/api/v1/google/callback`
4. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and
   `PUBLIC_BASE_URL=https://<service>.onrender.com` on Render. `APP_SECRET` is
   generated by Render and encrypts stored tokens.

Then use **Connect Google** on the Today page.

In production every user-data route requires a Firebase ID token; the server
takes the user id from the token, not from request parameters.

## Privacy

- Audio is processed in memory and not kept.
- Transcripts and commitments are stored per user.
- `GET /user/export` returns all of your data.
- `DELETE /user/data` wipes it.

Third-party processors (Deepgram, Groq, etc.) are listed in the app's
Privacy view.

## Project layout

```
backend/app/
  llm/            extraction, temporal resolution, confirm loop, close-out, LLM router
  planner/        capacity model, scheduler, task sharpening
  storage/        SQLite/Turso store: commitments, sessions, state machine
  providers/      Google Calendar, Telegram, Notion
  notifications/  nudge engine, Telegram flow
  analytics/      profiler, weekly report, metrics
  safety/         crisis detection
  voice/          STT, TTS, realtime pipeline
web_test/         frontend
evals/            extraction eval set, STT benchmark
tests/            unit, property and end-to-end tests
deploy/           frontend build, voice smoke test
```
