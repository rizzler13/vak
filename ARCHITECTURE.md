# Vāk — Current Architecture & System State

**Generated:** 2026-09-30  
**Repository:** `rizzler13/vak`  
**Purpose:** Baseline technical audit of what exists in the repository before revamping into a voice-first commitment agent.

---

## 1. System Overview

Vāk was originally structured as a voice-first reflective "thinking partner" with a dark-mode landing page, audio recording orb, anti-sycophantic conversational persona, and experimental session reports. 

The application is split into two primary layers:
1. **Frontend (`web_test/`)**: Single-page application using vanilla HTML5, vanilla JavaScript, Tailwind CSS (via CDN), and the Web Audio API. Communicates with the backend via WebSockets (`/ws/voice`) and REST endpoints.
2. **Backend (`backend/app/`)**: FastAPI application in Python 3.10+ handling speech-to-text (STT), LLM streaming & synthesis, text-to-speech (TTS), session persistence in AWS S3, and public Firebase configuration delivery.

---

## 2. Technology Stack

| Layer | Component | Technology / Library | Version / Details |
|---|---|---|---|
| **Backend Framework** | Web Server & APIs | `FastAPI`, `uvicorn[standard]` | FastAPI >= 0.115.0, Uvicorn >= 0.34.0 |
| **Realtime Transport** | Voice WebSockets | `websockets` | >= 15.0, endpoint `/ws/voice` |
| **Configuration** | Settings management | `pydantic-settings` | BaseSettings loaded from root `.env` |
| **STT (Cloud)** | Speech-to-Text | Deepgram Nova-2 (`deepgram-sdk`) | SDK >= 4.0.0, API key based |
| **STT (Local)** | Local Offline STT | `mlx-whisper` (macOS Apple Silicon) | Subprocess fallback calling system Python |
| **TTS (Local)** | Local Speech Synthesis | `kokoro-onnx`, `soundfile`, `numpy` | 82M param model, CPU execution, `af_heart` voice |
| **TTS (Cloud)** | Streaming Cloud TTS | Cartesia (`cartesia`) | Model `sonic-2`, low-latency PCM streaming |
| **LLM Routing** | Inference Clients | `groq` SDK, `httpx` async HTTP | Groq (primary), Cerebras (fallback), OpenRouter (fallback) |
| **Storage & Cloud** | Object Storage | `boto3`, `botocore` | AWS S3 for session JSONs, local disk fallback |
| **Auth** | User Authentication | Firebase Auth (Web Compat v10.8.0) | Google OAuth + Email/Password + Local Guest Mode |
| **Frontend** | UI & Audio Capture | HTML5, Vanilla JS, Tailwind CDN | Web Audio API (`MediaRecorder`, `AudioContext`) |
| **Deployment** | Infra / Hosting | AWS EC2 (AL2 / systemd) + CloudFront + S3 | CloudFront CDN routing to S3 and EC2 origin |

---

## 3. Hosting & Deployment Infrastructure

The `deploy/` directory defines an AWS infrastructure footprint:
- **Compute (Backend)**: AWS EC2 instance (Amazon Linux 2023 / Ubuntu) provisioned with systemd unit `deploy/vak.service` running `uvicorn app.main:app --host 0.0.0.0 --port 8000`.
- **Static Assets (Frontend)**: AWS S3 bucket (`vak-frontend`), synced via `deploy/deploy_frontend.sh`.
- **CDN & Edge Routing**: AWS CloudFront distributions (`d3bxrzk8mr4zou.cloudfront.net`, `d3f5ad0ivrina5.cloudfront.net`):
  - Default cache behavior (`/*`): Routes to S3 static bucket (`web_test/` files).
  - API and WebSocket behaviors (`/ws/*`, `/health`, `/sessions/*`, `/proxy-test`): Forwarded directly to the EC2 public DNS origin with caching disabled, forwarding all headers and query strings.
- **Automation Scripts**:
  - `deploy/provision_aws.sh`: Provisions EC2 security groups, IAM roles, S3 buckets, and EC2 instance.
  - `deploy/deploy_frontend.sh`: S3 sync and CloudFront invalidation.
  - `deploy/configure_cloudfront.py`: Automates CloudFront origin and cache behaviors.
  - `deploy/user_data.sh`: EC2 cloud-init bootstrap script for system packages and systemd service.

---

## 4. Authentication Architecture

- **Client-Side SDK**: Frontend loads Google Firebase SDK (`firebase-app-compat.js` and `firebase-auth-compat.js`).
- **Dynamic Config**: Client calls `GET /sessions/auth-config` on the backend, which returns Firebase public project identifiers (`projectId`, `appId`, `apiKey`, etc.) from environment variables without hardcoding them in source control.
- **Auth Providers**:
  - Google Identity (Popup flow).
  - Email & Password (Sign-in & Registration).
  - Dev Bypass: "Local Guest Mode" available when running on `localhost`/`127.0.0.1` (bypasses Firebase login and stores state in browser `localStorage`).
- **Session Association**: Client passes `uid` query parameter on WebSocket connect (`/ws/voice?session_id=...&uid=...`) and REST calls (`/sessions?uid=...`), scoping all storage operations to that user ID.

---

## 5. Storage & Persistence Layer

Located in `backend/app/storage/s3.py`:
- **Engine**: `S3HistoryStore` using `boto3.client("s3")` executed inside a Python `ThreadPoolExecutor` to prevent blocking the async event loop.
- **S3 Bucket Structure**:
  - Bucket: Defined in `AWS_S3_BUCKET` (default: `vak-session-history`).
  - Transcripts: `vak/sessions/{user_id}/{session_id}.json`
  - Insights: `vak/insights/{user_id}.json`
  - Reports: `vak/reports/{user_id}/{session_id}.json`
- **Local Fallback**: If AWS credentials are not set, falls back automatically to local filesystem storage under `backend/data/` (`sessions/`, `insights/`, `reports/`).

---

## 6. STT, LLM & TTS Providers

### Speech-to-Text (STT)
1. **DeepgramSTT (`backend/app/voice/stt.py`)**:
   - SDK: `deepgram-sdk` (v4+ `AsyncDeepgramClient`).
   - Endpoint: `listen.v1.media.transcribe_file`.
   - Settings: Model `nova-2`, language `en`, smart format, automatic punctuation.
2. **LocalSTT (`backend/app/voice/stt.py`)**:
   - Subprocess invoking system Python with `mlx_whisper.transcribe()`.
   - Model options: `base`, `small`, `medium` (`mlx-community/whisper-*-mlx`).
   - Targeted for Apple Silicon macOS offline execution.

### Text-to-Speech (TTS)
1. **KokoroTTS (`backend/app/voice/tts.py`)**:
   - Local offline TTS using ONNX runtime (`kokoro-onnx`).
   - ~82MB model automatically downloaded to `~/.cache/vak/` (`kokoro-v1.0.onnx`, `voices-v1.0.bin`).
   - Voice: `af_heart` (American female preset), CPU generation via `asyncio.to_thread`.
2. **CartesiaTTS (`backend/app/voice/tts.py`)**:
   - Cloud streaming TTS using Cartesia SDK (`AsyncCartesia`).
   - Model: `sonic-2`, voice ID `a0e99841-438c-4a64-b679-ae501e7d6091`.
   - Produces 24kHz PCM WAV bytes.

### Large Language Model (LLM) Router
Located in `backend/app/llm/llm_router.py`:
- Implements cascading multi-provider routing:
  1. **Groq**: Primary streaming engine via `groq` SDK. Default model: `qwen/qwen3.8-27b` (ultra-low time-to-first-token ~150ms).
  2. **Cerebras**: First fallback via direct `httpx` streaming. Model: `qwen-3.8-27b`.
  3. **OpenRouter**: Secondary fallback via direct `httpx` streaming. Model: `google/gemini-2.5-flash`.
- Provides helper `stream_sentences` to feed completed sentences into TTS for pipelined voice streaming.
- Also contained legacy unvalidated cognitive report generators (`generate_session_report`) and user profile synthesizers (`generate_insights`).

---

## 7. Environment Variables Inventory

Settings are declared in `backend/app/config.py` and read from `.env` at the repository root:

| Variable | Required? | Default / Example | Purpose |
|---|---|---|---|
| `GROQ_API_KEY` | Optional* | `gsk_...` | Groq LLM API access |
| `GROQ_MODEL` | No | `qwen/qwen3.8-27b` | Groq model selection |
| `CEREBRAS_API_KEY` | Optional* | `csk_...` | Cerebras LLM fallback API access |
| `CEREBRAS_MODEL` | No | `qwen-3.8-27b` | Cerebras model identifier |
| `OPENROUTER_API_KEY` | Optional* | `sk-or-...` | OpenRouter LLM fallback access |
| `OPENROUTER_MODEL` | No | `google/gemini-2.5-flash` | OpenRouter model identifier |
| `DEEPGRAM_API_KEY` | Optional** | `...` | Deepgram Nova-2 STT API key |
| `USE_LOCAL_STT` | No | `false` | When true, forces `mlx-whisper` |
| `WHISPER_MODEL` | No | `base` | Model size for `mlx-whisper` |
| `USE_LOCAL_TTS` | No | `true` | When true, uses Kokoro-ONNX locally |
| `KOKORO_VOICE` | No | `af_heart` | Kokoro voice preset |
| `CARTESIA_API_KEY` | Optional | `...` | Cartesia cloud TTS API key |
| `CARTESIA_VOICE_ID` | No | `a0e99841-...` | Cartesia voice ID |
| `CARTESIA_MODEL_ID` | No | `sonic-2` | Cartesia model ID |
| `HOST` | No | `0.0.0.0` | FastAPI server bind address |
| `PORT` | No | `8000` | FastAPI server port |
| `ENVIRONMENT` | No | `development` | Set to `production` in AWS deploy |
| `AWS_ACCESS_KEY_ID` | Optional*** | `...` | AWS IAM credentials for S3 |
| `AWS_SECRET_ACCESS_KEY` | Optional***| `...` | AWS IAM secret key for S3 |
| `AWS_REGION` | No | `us-east-1` | AWS region |
| `AWS_S3_BUCKET` | No | `vak-session-history`| S3 persistence bucket |
| `AWS_S3_PREFIX` | No | `vak/` | S3 key prefix |
| `FIREBASE_API_KEY` | Optional | `AIza...` | Firebase public client API key |
| `FIREBASE_PROJECT_ID` | No | `project-vak` | Firebase project ID |
| `FIREBASE_APP_ID` | No | `1:953057699349:web:...` | Firebase web app ID |
| `FIREBASE_AUTH_DOMAIN` | No | `project-vak.firebaseapp.com` | Firebase auth domain |
| `FIREBASE_STORAGE_BUCKET`| No | `project-vak.firebasestorage.app` | Firebase storage bucket |
| `FIREBASE_MESSAGING_SENDER_ID`| No | `953057699349` | Firebase sender ID |
| `FIREBASE_MEASUREMENT_ID` | No | `G-NLEF91M6S1` | Google Analytics ID |

*\*At least one LLM key is required for conversation responses.*  
*\*\*Required if `USE_LOCAL_STT=false`.*  
*\*\*\*Optional if running on an EC2 instance with an attached IAM role or using local filesystem fallback.*

---

## 8. Gaps & Path to Commitment Agent (M0 → M6)

To transform Vāk into the target voice-first commitment agent:
1. **Cleanup (M0)**:
   - Purge unvalidated psychological metrics (Attentional Entropy, Emotional Granularity, Narrative Coherence, Attentional Avoidance, Cognitive Momentum, Distraction Fingerprint, Breakthrough Moments).
   - Correct false marketing claims ("100% private", "0ms cloud logging", "3 intelligence models") and install an honest Privacy view with subprocessor disclosures.
   - Strip development auth bypass from production deploy bundles.
   - Clean up placeholder data shown as real ("Early Mornings (8 AM)", "Alert but guarded", "3 out of 5 statements").
2. **Commitment Engine**:
   - Replace open-ended therapy / philosophy prompt with the deterministic reasoning pipeline (§6): Extraction into structured JSON schema, confirm read-back loop, sharpening into if-then plans, capacity sizing, calendar scheduling.
   - Build provider-agnostic interfaces (`STTProvider`, `LLMProvider`, `TTSProvider`, `CalendarProvider`, `MessageChannel`).
   - Add multilingual Indic support (Kannada, Hindi, English, code-switching, verb tense disambiguation for "kal").
   - Implement persistent event log, commitment state machine, and capacity scheduler.
