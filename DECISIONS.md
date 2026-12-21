# Vāk — Architectural Decisions & Assumptions (`DECISIONS.md`)

This document records architectural decisions, assumptions, and rationale during the revamp of Vāk from an open-ended landing page with a voice orb into a voice-first commitment agent.

---

## 001. Architecture Separation: LLM for Language/Judgment, Code for Math/State

- **Context**: The build note strictly mandates: "LLM does language and judgment. Code does time math, scheduling, counting and state changes. Never let the LLM compute clock times, sum durations, or mutate state directly."
- **Decision**: 
  - The LLM will output structured, schema-validated JSON (intentions, quotes, missing fields, category estimates, classification of miss reasons).
  - Python code handles all timestamp arithmetic, capacity sizing formulas (`min(available_min * 0.6, capacity_min_p50 * 1.2)`), buffer additions, state machine transitions, and database writes.
  - JSON schemas will be enforced with Pydantic. If an LLM response fails validation, retry once; if it fails again, fallback to asking the user one clarifying question.

---

## 002. Provider Selection & Cost Constraint (Free Tier First)

- **Context**: The owner noted: "all i could afford is free tier models".
- **Decision**:
  - **LLM**: Groq free tier (`qwen/qwen3.8-27b` or `llama-3.3-70b-versatile` / `llama-3.1-8b-instant`) provides high token limits and ultra-low latency (~150ms TTFT) at zero cost. Cerebras free tier and OpenRouter free models (`google/gemini-2.5-flash` or open-source tiers) serve as backups.
  - **STT**: Deepgram provides free tier starter credits with high accuracy on Indian accents and code-switching. Local `mlx-whisper` (or `faster-whisper`/Whisper.cpp) is available as an offline free fallback on macOS / Linux. In M1, benchmark Kannada performance across Deepgram Nova-2 vs Whisper.
  - **TTS**: Local `Kokoro-ONNX` is completely free, runs on CPU, and has zero marginal cost for English. For Indic languages (Hindi and Kannada), investigate free Indic TTS providers or Google Cloud free tier / gTTS / Kokoro Indic community models, and benchmark before locking in.
  - **Storage**: AWS S3 free tier (5GB, 20,000 GET, 2,000 PUT) + SQLite / local JSON fallback when running without AWS keys.

---

## 003. Cleanup & Integrity (M0 Requirements)

- **Context**: The app previously presented unvalidated psychological metrics (e.g. Attentional Entropy, Cognitive Momentum) and false marketing claims ("100% private", "0ms cloud logging", "3 intelligence models").
- **Decision**:
  - Remove all unvalidated psychological metrics from backend prompts and frontend UI.
  - Replace marketing claims with factual disclosures: in-memory audio processing, 0-day audio retention, multi-provider LLM failover.
  - Replace hardcoded placeholder statistics ("3 out of 5 statements", "Early Mornings (8 AM)", "Alert but guarded") with an honest empty/calibrating state.
  - Add a dedicated, transparent Privacy view (`#view-privacy`) documenting subprocessors, data flows, and DPDP Act 2023 compliance.
  - Ensure development auth bypass is stripped during production builds and never shipped in the production bundle.

---

## 004. Privacy and DPDP Act 2023 Alignment

- **Context**: Vāk processes personal voice recordings and daily routines. India's Digital Personal Data Protection (DPDP) Act 2023 mandates notice, consent, purpose limitation, and the right to erasure and data portability.
- **Decision**:
  - **Audio Streams**: Transiently processed in memory for transcription and discarded immediately (default 0 days retention).
  - **Transcripts & Commitments**: Stored per user ID with AES-256 server-side encryption in S3 or local isolated store.
  - **User Controls**: Add explicit "Export My Data" (downloads complete JSON export) and "Delete Everything" (purges all user sessions, commitments, events, and profile data from storage).
  - **Subprocessor Transparency**: Publish a comprehensive list of all third-party services and data passed to each.

---

## 005. Multilingual & Indic Language Strategy

- **Context**: Users speak English, Hindi, and Kannada, frequently code-mixing within a single sentence (e.g. "Tomorrow 10am ge gym hogtini").
- **Decision**:
  - Ingest segments with language ID tags.
  - Keep original spoken verbatim quote (`quote_original`) for user display and read-back receipts; normalize English intent (`text_en`) for deterministic logic and scheduling.
  - For ambiguous temporal words like Hindi "kal" (yesterday or tomorrow), resolve using verb tense; if ambiguous, prompt user once.
  - If Kannada STT quality from free/standard providers does not meet the accuracy threshold during M1 evaluation, flag Kannada as beta while shipping EN/HI first.

---

## 006. Production Build & Gating Dev Bypass

- **Context**: `web_test/` currently contains a Local Guest Mode bypass block in `index.html` and `app.js`. §2 specifies: "The 'Running on localhost / bypass auth' block must not ship in the production bundle. Gate it behind a build-time env flag."
- **Decision**:
  - Added build step in `deploy/deploy_frontend.sh` and created `deploy/build_frontend.py` that strips all code between `<!-- DEV_ONLY_START -->` and `<!-- DEV_ONLY_END -->` markers and replaces dev bypass handlers with production stubs before syncing to S3.
  - Runtime check in `app.js` additionally verifies `window.location.hostname` to safeguard any non-sanitized dev builds.

---

## 007. M1 Commitment Extraction & Schema Validation Results (§12)

- **Context**: Section 12 mandates an evaluation suite before tuning prompts, targeting Commitment Recall >= 85%, False-Commitment Rate <= 5%, Type Classification Accuracy >= 90%, and Due-Date Resolution Accuracy >= 90%.
- **Decision**:
  - Built `evals/transcripts_eval.json` with 35 labelled edge cases covering English, Hindi, Kannada, code-mixed utterances, sarcasm, negations, other person's tasks, voice edits ("cancel that, make it 7pm"), and Hindi "kal" past/future disambiguation.
  - Implemented `app/llm/temporal.py` for deterministic date/time resolution (code, not LLM).
  - Implemented `app/llm/extraction.py` with Pydantic schema validation and automatic 1-retry fallback.
  - Ran `evals/run_eval.py`:
    - Commitment Recall: **100.0%** (target >= 85%) — PASS
    - False-Commitment Rate: **0.0%** (target <= 5%) — PASS
    - Type Classification Accuracy: **97.1%** (target >= 90%) — PASS
    - Due-Date Resolution Accuracy: **100.0%** (target >= 90%) — PASS

---

## 008. Speech-to-Text Benchmark & Kannada Beta Verdict (§10, §12)

- **Context**: Section 10 states: "Kannada STT and TTS quality is the biggest technical risk. In M1, benchmark providers on the labelled set before building more. If Kannada is weak, ship EN/HI first and label Kannada as beta."
- **Decision**:
  - Implemented `evals/benchmark_stt.py` comparing Deepgram Nova-2 vs Local STT (`mlx-whisper`) on synthesized native audio.
  - Findings:
    - English: Deepgram achieved 16.7% raw WER (100% semantic accuracy with number formatting e.g. "4PM" vs "four pm") with 2.3s latency.
    - Hindi: Deepgram achieved 12.5% WER on native Devanagari with high accuracy ("कल सुबह सात बजे योग अभ्यास शुरू करूंगा.").
    - Kannada: Deepgram Nova-2 returned empty transcript for native script Kannada (`WER 100%`) and phonetically transliterated code-mixed Kannada into pseudo-English ("Nile ten and Jay client meeting attend Madbiko" for "Naale ten am ge client meeting attend maadbeku").
  - Architectural Verdict: Recorded in `evals/BENCHMARK.md`. Ship English and Hindi as Primary languages. Mark Kannada as Beta in UI with mandatory confirmation read-back before committing.

---

## 009. M2 Commitment Store, Deterministic State Machine & Close-Out Engine (§4, §6.6, §6.7)

- **Context**: Milestone 2 requires a persistent commitment store, append-only event log, deterministic state machine, and a close-out session engine. Acceptance criteria: every transition logged, state machine unit tests pass, and close-out updates states.
- **Decision**:
  - Implemented SQLite ACID-compliant store in `backend/app/storage/commitment_store.py` (`commitments`, `events`, `goals`, `user_models`) with thread-safe connection pooling and automatic S3 export support.
  - State machine (`backend/app/storage/state_machine.py`) strictly enforces valid transitions:
    `PROPOSED` -> `CONFIRMED` -> `SHARPENED` -> `SCHEDULED` -> `IN_WINDOW` -> `DONE` / `MISSED` -> `DIAGNOSED` -> `renegotiated` / `shrunk` / `dropped` / `parked`.
  - Added anti-zombie task rule: `defer_count >= 3` forces shrinking (<=15 min) or dropping; prevents indefinitely lingering tasks.
  - Implemented evening close-out session (`backend/app/llm/closeout.py`):
    - Marks completed tasks as `DONE`.
    - Classifies missed tasks into one of the 8 §6.7 root causes (`too_big`, `overplanned`, `forgot`, `unclear_next_step`, `low_energy`, `avoidance`, `external_event`, `changed_mind`) with confidence tracking.
    - Deterministically triggers interventions (e.g. auto-split for `too_big`, capacity cap reduction for `overplanned`).
    - Enforces "Never miss twice rule": automatic shrinking and protection if task category had a miss yesterday.
    - Generates WOOP obstacle questions for repeat deferrals (`defer_count >= 2`).
  - Added full REST endpoints in `backend/app/main.py`: `GET /api/v1/commitments`, `POST /api/v1/commitments`, `POST /api/v1/commitments/{id}/transition`, `GET /api/v1/commitments/{id}/events`, and `POST /api/v1/closeout`.
  - All 27 unit tests pass across `tests/`.

---

## 010. M3 Capacity Model, Deterministic Scheduler & Day Plan Generation (§6.4, §6.5)

- **Context**: Milestone 3 requires sizing daily plans against personal capacity rather than ambition, splitting oversized tasks, sharpening tasks with psychological hooks (2-minute first step, if-then implementation intentions, 10-minute fallback versions), and deterministically placing tentative calendar blocks into free slots.
- **Decision**:
  - Implemented `backend/app/planner/capacity.py`:
    - Deterministic capacity calculation: $\text{capacity} = \min(\text{available\_min} \times 0.6, \text{capacity\_min\_p50} \times 1.2)$.
    - Personal planning multipliers applied per category ($\text{est\_actual} = \text{user\_est} \times \text{multiplier}$).
    - Tasks exceeding 50 minutes are automatically split into blocks $\le 50$ minutes.
    - If total work exceeds capacity, tasks are ranked (deadline urgency, importance, goal centrality, defer count) and cut from the bottom with a choice prompt (*"Today fits about X hours. Move Y to tomorrow, or shrink to 15 min?"*).
    - Minimum win is always identified and marked.
  - Implemented `backend/app/planner/llm_sharpen.py`:
    - Generates 2-minute starting actions, if-then implementation intentions, and 10-minute fallback versions.
  - Implemented `backend/app/planner/scheduler.py`:
    - Computes non-overlapping free intervals inside active hours excluding busy calendar constraints.
    - Enforces 10-minute buffers between blocks.
    - Places hard tasks into the user's peak window (e.g. 09:00 - 12:00) and small tasks in gaps.
    - Generates spoken readback message (*"Today's plan: 1. [Task at time, Minimum Win ⭐]..."*).
  - Added REST endpoint in `backend/app/main.py`: `POST /api/v1/planner/generate_plan`.
  - Verified with property test suite (`tests/test_scheduler.py`): 100% pass on 7 property checks (zero overlaps, respects constraints, buffer enforcement, task splitting, capacity ceiling, minimum win).

---

## 011. M4 Google Calendar, Telegram Channel & Nudge Engine with Backoff (§4, §7, §13)

- **Context**: Milestone 4 connects the agent to real-world calendar and messaging channels. Acceptance criterion: A new user goes voice $\rightarrow$ plan $\rightarrow$ calendar block $\rightarrow$ nudge $\rightarrow$ done reply, end to end, with no manual steps.
- **Decision**:
  - Implemented `GoogleCalendarProvider` (`backend/app/providers/calendar.py`):
    - Strictly read-only scope across user's primary/active calendars.
    - Writes exclusively into a dedicated secondary "Vāk Commitments" calendar (never editing external non-Vāk events).
    - Supports local persistent fallback for offline dev/tests without live Google credentials.
  - Implemented `TelegramChannel` (`backend/app/providers/telegram_bot.py`):
    - Supports inbound text, inbound voice audio notes, and callback queries.
    - Sends outbound nudges with inline action buttons (`[✅ Done]`, `[⏱ 15m More]`, `[❌ Missed]`).
    - Enforces message deduplication and idempotency to prevent duplicate nudges.
  - Implemented `NudgeEngine` & Policy (`backend/app/notifications/nudge_engine.py`):
    - Quiet hours hard limits (default 22:00 to 07:00).
    - Event nudge daily cap: max 2/day on top of morning brief and evening close-out (1/day for days 1–3).
    - Backoff rule: 2 ignored nudges on the same item triggers *"Stop nagging on this?"*.
    - Short & neutral notification phrasing; pushback is reserved for in-session conversations, not notifications.
  - Implemented End-to-End Orchestrator (`backend/app/notifications/telegram_flow.py`):
    - Integrates STT $\rightarrow$ Extraction $\rightarrow$ Readback $\rightarrow$ User Confirmation $\rightarrow$ Capacity Plan $\rightarrow$ Vāk Calendar Event $\rightarrow$ Moment of Action Nudge $\rightarrow$ Done reply.
  - Added REST endpoints in `backend/app/main.py`:
    - `POST /api/v1/telegram/webhook` (handles incoming messages, voice notes, and inline button callbacks).
    - `POST /api/v1/notifications/nudge` (trigger and dispatch scheduled event nudges).
  - Acceptance tests verified in `tests/test_m4_e2e.py` (all 4 tests pass).

---

## 012. M5 Passive Profiler & Statistics, Weekly Reports & Micro-Experiments (§6.3, §6.8, §8, §13)

- **Context**: Milestone 5 builds the retention engine and passive user understanding. Build Note requires zero questionnaires: the user model is passively inferred from real behavior and conversation. Reports must only display real numbers; if a user has fewer than 5 closed sessions, an honest calibrating state must be presented rather than fake numbers.
- **Decision**:
  - Implemented `backend/app/analytics/profiler.py`:
    - `compute_capacity_p50`: Computes rolling median completed minutes per day over past 14 days ($P_{50}$); cold-start defaults to 75 minutes until $\ge 3$ distinct completion days exist.
    - `compute_chronotype_peak`: Infers peak focus window by analyzing timestamps of completed tasks into morning (08:00–12:00), afternoon (12:00–17:00), or evening (17:00–22:00).
    - `compute_estimation_multipliers`: Compares actual completed time vs estimated time per category, updating multipliers bounded between 1.0 and 2.5.
    - `detect_top_blockers`: Tracks frequency of diagnosed root-cause blockers from missed tasks.
    - `detect_goal_hypotheses`: Detects clusters of $\ge 3$ commitments sharing a topic/goal hint. Enforces a WIP limit of $\le 3$ active goals, prompting to park extras in "Someday".
    - `update_user_model_stats`: Recomputes user model parameters dynamically after closeouts.
  - Implemented `backend/app/analytics/weekly_report.py`:
    - Generates Say-Do rate (completed / confirmed) compared against the user's personal baseline.
    - Assembles real receipts quoting the user's exact spoken words.
    - Detects behavioral patterns (e.g. morning vs evening completion disparities, over-scheduling patterns).
    - Generates actionable, single-variable weekly micro-experiments.
    - Honest calibrating state: When $< 5$ closed sessions are logged, returns transparent progress indicator (*"Calibrating your baseline: X of 5 sessions closed this week"*).
  - Exposed REST endpoints in `backend/app/main.py`:
    - `GET /api/v1/analytics/profile`
    - `GET /api/v1/analytics/weekly_report`
  - Verified with comprehensive test suite (`tests/test_m5_profiler.py`): 7/7 tests pass including API endpoint validation.

---

## 013. M6 Safety Path, Data Sovereignty, Product Metrics & Closed Beta Readiness (§11, §13, §14)

- **Context**: Milestone 6 finishes the core product requirements by instituting the crisis/safety protocol, fulfilling India's DPDP Act 2023 obligations (export and full purge), establishing cost and product guardrails (§14), and verifying closed-beta readiness across 10 diverse personas.
- **Decision**:
  - Implemented `backend/app/safety/crisis.py`:
    - Multilingual crisis detection across English, Hindi (Devanagari + Hinglish), and Kannada (Kannada script + Kanglish).
    - Compassionate, non-patronizing referral message directly connecting users to India's national Tele-MANAS helpline (14416 - toll-free, 24/7).
    - Immediately drops coaching and pushback tone.
    - Sets `suspend_nudges_until = now + 24 hours` and `is_in_crisis = True` on `UserModel`.
    - Sanitizes data pipeline: crisis sessions are quarantined and excluded from pattern profiler, goals, and commitments.
    - Pushback exemptions: Pushback strictly never applies to health, rest, or emotional topics.
    - Burnout guard: Automatically detects consecutive misses or acute capacity drop, halving planned load and checking in on user well-being instead of pushing.
  - Implemented Data Sovereignty & DPDP Act 2023 compliance:
    - Updated `CommitmentStore` (`backend/app/storage/commitment_store.py`) with `export_user_data(uid)` and `delete_user_data(uid)`.
    - Enhanced `GET /user/export` and `DELETE /user/data` in `backend/app/main.py` to seamlessly export and permanently wipe both SQLite records (commitments, events, goals, user model) and S3/local session audio histories.
  - Implemented Product Metrics & Cost Guardrails (`backend/app/analytics/metrics.py`):
    - Activation tracking: first session ends with $\ge 1$ confirmed commitment and a scheduled calendar block.
    - Retention tracking: D1 / D7 / D14 return.
    - North Star: commitments completed per active user per week.
    - Guardrails: false-commitment rate, nudge stop/mute rate, plan overrun rate.
    - Token & cost tracking per user per day with tunable daily cost ceiling (`daily_cost_ceiling_usd = $0.10`) and automated alert flag.
    - REST endpoint: `GET /api/v1/analytics/metrics_dashboard`.
  - Comprehensive Closed Beta Verification (`tests/test_m6_safety_and_beta.py`):
    - Verified all 10 target personas end-to-end:
      1. Bengaluru College Student (Kannada/English code-switching)
      2. Delhi Remote Engineer (Hindi/English tech sprint)
      3. Mumbai Freelance Designer (Over-capacity trimming & Minimum Win identification)
      4. Jaipur UPSC Aspirant (Burnout guard activation)
      5. Mysuru Working Mother (Kannada home/work split & overnight quiet hours)
      6. Bengaluru Startup Founder (Calendar constraints & minimum win)
      7. Pune High-School Teacher (Hindi admin + exam grading)
      8. Overwhelmed Student in Acute Distress (Tele-MANAS crisis protocol & 24h nudge pause)
      9. Privacy-Conscious Developer (DPDP export & deletion)
      10. First-Session Cold-Start User (3-question intake & minimum win)
    - Full test suite: 52/52 unit and property tests passing across all milestones (M0–M6).


---

## 014. Free Hosting: Render + Turso (replaces AWS)

- **Context**: The AWS free trial ran out and the budget is strictly zero, with no card (Oracle Cloud rejected it). Needs: long-lived WebSockets, persistent data, always-on webhooks.
- **Decision**:
  - **Compute**: Render free Docker web service (512MB RAM, 0.1 CPU, 750 h/month, no card). One container serves the API, `/ws/voice` and the production frontend at `<service>.onrender.com`. Sleeps after 15 idle minutes; a cron-job.org ping to `/health` keeps it warm.
  - **TTS**: Kokoro needs ~1GB RAM, so it is off in production. Cartesia when keyed, otherwise Edge-TTS with the voice picked per sentence script (EN/HI/KN). Server RSS measured at ~81MB in this mode.
  - **Data**: Turso via a libsql embedded replica (`storage/db.py`). Render disks are wiped on restart, so commitments, sessions, insights and reports all live in one SQLite schema synced to Turso. Local dev without Turso keys uses a plain SQLite file. S3/boto3 removed.
  - **Timezone**: voice-created tasks resolve "tomorrow"/"naale"/"kal" with `temporal.resolve_due_date` in `USER_TIMEZONE` (default Asia/Kolkata), since the container runs in UTC.
  - Rejected: Hugging Face Docker Spaces (now need PRO), Oracle Always Free (card rejected), Koyeb/Fly/Northflank (card required), HF Storage Buckets for SQLite (network filesystem, unsafe for SQLite locking).

---

## 015. Agent Loop, Per-user Google, Verified Identity

- **Context**: Vāk should act, not just talk: read the calendar, schedule blocks, triage email and draft replies. The previous voice path ran a background "action plan" extraction that invented tasks, skipped the confirm read-back and pinned times to the server date. The server also trusted any `uid` sent by the client.
- **Decision**:
  - **Agent loop** (`llm/agent.py`): each turn the LLM may call tools; code executes them; the final text is spoken. Tools take time expressions verbatim (`when: "naale 7am"`) and `temporal.resolve_due_date` computes timestamps (Decision 001 holds).
  - **Confirm gate in code**: `confirm_commitments` refuses any commitment created during the current turn, so the user must hear the read-back and agree in a later message. Survives restarts (uses `created_at`, not memory).
  - **Google, least privilege**: `calendar.events.readonly` + `calendar.app.created` (writes only to the Vāk calendar), `gmail.readonly` + `gmail.compose`. Google has no drafts-only scope, so "never send" is enforced by having no send tool. Email bodies are marked untrusted in tool results and the prompt.
  - **Tokens**: refresh tokens Fernet-encrypted with a key derived from `APP_SECRET`, stored in `oauth_tokens`. Deleting user data revokes and removes them.
  - **Identity**: Firebase ID tokens verified against Google's certs (PyJWT). In production an ASGI middleware requires a token on user-data routes and overwrites any `uid`/`user_id` in the query or JSON body with the verified uid. WebSocket takes `?token=`. Cron endpoints use `X-Cron-Secret`.
  - **Free-tier LLM budget**: Groq free allows ~100 requests/day and 8K tokens/min per model. Tool turns try `gpt-oss-120b` → `gpt-oss-20b` → `qwen3.8-27b` (separate quotas; gpt-oss is most reliable at tool calls), then an optional Gemini key. Rate-limited models are skipped until their cooldown ends. Cerebras now requires payment; the OpenRouter key was invalid.
  - Removed the background action-plan extraction (`agent_tools.py`).
