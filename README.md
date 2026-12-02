# NutriSafe AI

**An AI-assisted clinical intelligence platform for food analysis, laboratory
report interpretation, medical resource discovery and emergency response.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

NutriSafe AI is a local-first health-insight application built with **FastAPI**,
**SQLite** and a pluggable AI layer (Google **Gemini 3.8 Flash** by default;
DeepSeek and any OpenAI-compatible **FreeLLMAPI** gateway are optional). It analyses meal
photos, extracts biomarkers from laboratory reports, finds real nearby medical
facilities through OpenStreetMap, and demonstrates a clearly labelled emergency
alert workflow.

Every clinical value shown in the interface comes from the local API or from a
real external service. The project deliberately **does not fabricate** meals,
lab markers, hospitals or success messages. When AI is not configured, analysis
is refused with an explicit `503 ai_unavailable` response instead of returning
sample data.

> **Not a medical device.** NutriSafe AI does not diagnose, treat, prescribe or
> dispatch help. In a real emergency, call your local emergency number.

---

## Overview

Most health demos look convincing because they ship hard-coded sample data.
NutriSafe AI takes the opposite approach: it is honest about what it knows.

- **No key, no analysis.** Food and lab endpoints return a clear error and write
  nothing.
- **No facility data, no facility list.** The map shows an explicit unavailable
  state rather than invented hospitals.
- **No dispatch service, no dispatch claim.** The SOS flow creates a genuine
  local alert with the real device location and selected facility, and says so
  on every surface.

The result is a small, readable reference application for building
clinical-intelligence interfaces that do not mislead their users.

---

## Objectives

1. Demonstrate a complete, real-data health workflow with a small Python stack.
2. Keep all personal health data on the local machine by default.
3. Integrate external AI and geospatial services only when the user asks for
   them, and fail visibly when they are unavailable.
4. Provide a responsive, accessible interface that runs on low-resource devices
   such as an Android phone running Termux.
5. Document the architecture, API and operating procedures well enough for
   another developer to run and extend the project.

---

## Features

## Features

| Area | What it does |
|---|---|
| **Food intelligence** | Upload a meal photo; the AI identifies the dish, estimates the portion and returns calories, protein, carbohydrates, fat, fibre, visible ingredients, a plain-language summary, practical suggestions and a confidence score. Results are stored locally. |
| **Lab interpretation** | Upload a report image or PDF; the AI extracts every test name, value, unit and reference range, flags values outside the printed range, recommends a specialty and suggests foods linked to the findings. Reported values are reproduced exactly, PII is scrubbed, and nothing is diagnosed. |
| **Provider layer** | `ai_providers.py` owns model IDs, credentials, timeouts, retries and error classification. A missing model, bad key, quota or outage becomes a structured error with a retry hint — never a substitute model or an invented answer. |
| **Medical network** | Finds real hospitals, clinics and pharmacies within 3 km using OpenStreetMap (Overpass, with a Nominatim fallback), sorted by distance and linked to OSM/Google Maps. |
| **Emergency SOS** | Requires a real device location and a facility selected from the live lookup, then records a genuine local alert and updates contact statuses. If an `sms_webhook` is configured in Settings, the alert message is delivered to that webhook; otherwise the alert is local-only with an honest "no webhook configured" status. |
| **Responder view** | Read-only page that displays the single telemetry row. It shows “No telemetry” until a position is posted and never invents movement. |
| **Contacts and settings** | Five editable contact slots, provider key management with a live connection check, webhook field and WhatsApp auto-open preference, all stored in SQLite. |
| **Real-data dashboards** | `/` and `/dashboard` are bound to the API with loading, empty, success, error and retry states, plus duplicate-submission guards. `/classic` preserves the original UI for rollback. |
| **Local-first delivery** | Self-hosted fonts, local icon sprite, gzip, cache headers and no third-party origin before first paint on `/`. |

---

## Architecture

```text
Browser
  ├─ /              real-data dashboard      (templates/index.html + home.js)
  ├─ /dashboard     alternate shell          (templates/dashboard.html + app.js)
  ├─ /responder     telemetry view           (templates/responder.html)
  └─ /classic       legacy rollback UI       (inline MASTER_UI_HTML)
        │
        │  same-origin JSON
        ▼
FastAPI (nutrisafeee.py)
  ├─ /api/state, /api/ai-status, /api/scan-food, /api/analyze-lab
  ├─ /api/nearby-medical, /api/emergency-dispatch, /api/cancel-emergency
  ├─ /api/ambulance-telemetry, /api/save-settings, /api/reset-api-key
  ├─ /health, central exception handlers, gzip, cache headers
  └─ /static/*, templates
        │
        ├──▶ SQLite (config, meals, lab_reports, contacts, ambulance_telemetry)
        ├──▶ ai_providers.py ──▶ Gemini, DeepSeek or FreeLLMAPI   (key required, on upload)
        │      gemini-3.8-flash by default, GEMINI_MODEL overrides
        └──▶ OpenStreetMap             (Overpass + Nominatim fallback)
```

The application is a single Uvicorn process with no worker, queue, cache server
or authentication layer. That is intentional for an educational, local-first
project. Full component and request-flow details are in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.10+, FastAPI, Starlette, Uvicorn |
| Validation | Pydantic v2, FastAPI form/body validation |
| Storage | SQLite via the standard-library `sqlite3` module |
| AI (key required) | `ai_providers.py` → `google-genai` (Gemini, JSON output), DeepSeek Chat, or an OpenAI-compatible FreeLLMAPI gateway |
| Geospatial | OpenStreetMap Overpass API, Nominatim fallback, haversine distance |
| Frontend | Server-rendered HTML, vanilla JavaScript, modern CSS |
| Visualisation | Chart.js (CDN, on demand), Leaflet (CDN, on demand) |
| Fonts and icons | Self-hosted WOFF2, local SVG sprite |
| Tests | Python standard-library `unittest` |

No Node.js, bundler, frontend framework or database server is required.

---

## Repository layout

```text
.
├── nutrisafeee.py            FastAPI app, SQLite schema, API and page routes
├── ai_providers.py           Provider layer: models, keys, timeouts, retries, errors
├── uploads.py                Chunked upload-to-disk, magic bytes, limits, cleanup
├── media.py                  Pillow image resizing and pypdf text extraction
├── requirements.txt          Runtime dependencies
├── .env.example              Environment template (placeholders only)
├── .gitignore                Secrets, databases, backups and caches
├── Procfile                  Start command for Render/Railway/Heroku-style hosts
├── LICENSE                   MIT License
├── README.md                 This file
├── docs/
│   ├── ARCHITECTURE.md       Components, request flows and data model
│   ├── API.md                Endpoint reference with examples
│   ├── DEPLOYMENT.md         Public hosting, key safety and proxy rules
│   └── SETUP.md              Installation, operation and troubleshooting
├── templates/
│   ├── index.html            Real-data dashboard at /
│   ├── dashboard.html        Alternate dashboard shell
│   └── responder.html        Telemetry view
├── static/
│   ├── css/                  Tokens, base, components, app and font styles
│   ├── js/                   API client, UI helpers, page controllers, charts
│   ├── fonts/                Self-hosted WOFF2 files
│   └── img/                  Icon sprite and local image
├── tests/
│   ├── test_api.py           API, upload streaming, geometry, SOS and settings tests
│   ├── test_ai.py            Provider, schema, pipeline, migration and security tests
│   ├── test_media.py         Image resizing and PDF extraction tests
│   ├── test_image_utils.py   Client-side resize helper tests
│   └── fixtures.py           Real image and PDF builders shared by tests
├── REAL_DATA_AUDIT.md        What was fabricated and what replaced it
└── PERFORMANCE.md            Measured delivery numbers
```

`nutrisafe_master.db`, `backups/` and `.env` are created or kept locally and are
excluded from version control.

---

## Getting started

### Termux (Android)

```bash
pkg update && pkg upgrade
pkg install python git

git clone https://github.com/Adityachoudhary67/Nutrisafe-ai.git
cd nutrisafe-ai

python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` includes `google-genai`. A valid Gemini key is still required
for live analysis.

### Standard Python (Linux, macOS, Windows)

```bash
git clone https://github.com/Adityachoudhary67/Nutrisafe-ai.git
cd nutrisafe-ai

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

The full installation and troubleshooting guide is in
[`docs/SETUP.md`](docs/SETUP.md).

---

## Configuration

Copy the template and edit it locally:

```bash
cp .env.example .env
```

`.env` is git-ignored. Existing shell variables take precedence.

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | empty | Gemini key for food and lab analysis |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Model to call; never substituted silently |
| `GEMINI_API_MODE` | `generate_content` | `generate_content` or `interactions` (Interactions API) |
| `GEMINI_TIMEOUT_SECONDS` | `45` | Per-attempt timeout, 5–300 s |
| `GEMINI_MAX_ATTEMPTS` | `3` | Attempts per analysis, including the first |
| `NUTRISAFE_AI_BUDGET_SECONDS` | `70` | Hard ceiling for one analysis including retries |
| `NUTRISAFE_AI_PROBE_TTL_SECONDS` | `120` | Cache for the key/model probe |
| `NUTRISAFE_AI_PROVIDER` | `gemini` | `gemini`, `deepseek` or `freellmapi` (Settings can override) |
| `DEEPSEEK_API_KEY` | empty | DeepSeek key, only when the provider is `deepseek` |
| `DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek model ID |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com/v1` | DeepSeek endpoint |
| `DEEPSEEK_VISION` | `0` | `1` allows sending images to a text-only API |
| `FREELLM_API_KEY` | empty | FreeLLMAPI Bearer token, or save it in Settings |
| `FREELLM_BASE_URL` | `http://127.0.0.1:3001/v1` | OpenAI-compatible FreeLLMAPI endpoint |
| `FREELLM_MODEL` | `auto` | FreeLLMAPI model ID (or `auto`) |
| `FREELLM_TIMEOUT_SECONDS` | `45` | Per-attempt timeout for FreeLLMAPI |
| `FREELLM_MAX_ATTEMPTS` | `3` | Attempts per FreeLLMAPI analysis |
| `NUTRISAFE_DB` | `nutrisafe_master.db` | SQLite database path |
| `NUTRISAFE_HOST` | `0.0.0.0` | Bind address for `python nutrisafeee.py` |
| `NUTRISAFE_PORT` | `8000` | Port for `python nutrisafeee.py` |
| `NUTRISAFE_LOG_LEVEL` | `INFO` | Logging level; keys and uploads are never logged |
| `NUTRISAFE_CORS_ORIGINS` | empty | Comma-separated allowed origins; empty means same-origin only |
| `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE` | `20` | AI analysis requests per client IP per minute; `0` disables |
| `NUTRISAFE_AI_CONCURRENCY` | `1` | Maximum simultaneous AI generations (1–4); keeps large images from overlapping |

For a server reachable only from the same device, set
`NUTRISAFE_HOST=127.0.0.1`.

`NUTRISAFE_AI_BUDGET_SECONDS` must stay below the browser timeouts in
`static/js/api.js` (90 s for a food scan, 120 s for a lab report) so the client
always receives a structured JSON error instead of a dropped connection.

### AI provider

All model IDs, credentials, timeouts, retries and provider errors live in
[`ai_providers.py`](ai_providers.py); routes never call a provider directly.

Live AI requires a valid API key. `requirements.txt` installs the
`google-genai` package for Gemini; DeepSeek and FreeLLMAPI use plain HTTPS.
Choose the provider and configure its credentials in either place:

1. **Dashboard Settings** — the provider choice, Gemini key, FreeLLMAPI key,
   base URL and model are stored in the local SQLite `config` table. A stored
   provider choice overrides `NUTRISAFE_AI_PROVIDER`.
2. **Environment** — `GEMINI_API_KEY`, `DEEPSEEK_API_KEY` or `FREELLM_API_KEY`
   (plus the matching `*_MODEL` / `*_BASE_URL` variables) in `.env` or the shell.

For Gemini the key resolution order is: request form field → stored key →
environment. A blank Settings field never erases a stored key. Values containing
spaces or unexpected characters are rejected instead of being sent to Google.

In the Settings panel the **AI provider** selector switches between Gemini,
FreeLLMAPI and DeepSeek. **Save key** stores the pasted credential (and the
FreeLLMAPI base URL/model), **Test key** asks the selected provider whether it
works, **Check connection** runs `GET /api/ai-status?probe=true` to confirm the
key *and* the configured model are usable right now, and **Reset key** clears the
database copy after confirmation. Reset does not remove a server-side
`GEMINI_API_KEY`, `DEEPSEEK_API_KEY` or `FREELLM_API_KEY` environment variable.

Paste damage is cleaned up automatically: surrounding quotes, a copied
`GEMINI_API_KEY=` prefix and line breaks from a wrapped terminal paste are
removed. Ordinary spaces are not removed — a key with spaces is rejected with a
message saying so, because a real key is one continuous string. Saving is
followed by a live provider check, so the dashboard tells you whether the key was
accepted instead of claiming AI is active when it is not.

| Condition | Behaviour |
|---|---|
| Package missing or no key | `503 ai_unavailable`; nothing is uploaded, saved or invented |
| Provider and key present | The configured model analyses the upload; a complete result is saved locally |
| Model missing for this key | `404 model_unavailable`, naming the model; no silent substitution |
| Invalid key | `401 invalid_api_key` |
| Rate limit or daily quota | `429 quota_exceeded`, including the provider's own reset hint |
| Provider 5xx or overload | `502 upstream_unavailable`, retried automatically |
| Deadline or timeout | `504 ai_timeout` |
| Malformed or incomplete JSON | `502 ai_incomplete`; nothing is saved |
| Image not recognised / report unreadable | `422 food_not_identified` / `no_readable_results`; nothing is saved |

Every failure body has the same shape — `code`, `message`, `provider`, `model`,
`retryable` — and `retryable: true` tells the UI to offer a **Retry** button.

`GET /api/state` reports `ai_available` and a plain-language `ai_reason`; the
dashboards use those fields to disable analysis and explain why.
`GET /health` and `GET /api/ai-status` report the active provider, model and
database state for monitoring.

#### DeepSeek

Set `NUTRISAFE_AI_PROVIDER=deepseek` and `DEEPSEEK_API_KEY` to route text
analysis to DeepSeek. DeepSeek Chat is text-only: with `DEEPSEEK_VISION=0`
(the default) image and PDF uploads are refused with `provider_no_vision`
rather than sent to a model that cannot read them. There is no bundled key —
the placeholder in `.env.example` is intentionally empty.

#### FreeLLMAPI

FreeLLMAPI is an OpenAI-compatible gateway. Select **FreeLLMAPI** in Settings
(or set `NUTRISAFE_AI_PROVIDER=freellmapi`) and provide:

| Setting | Default | Notes |
|---|---|---|
| Base URL | `http://127.0.0.1:3001/v1` | Must expose `GET /models` and `POST /chat/completions` |
| Bearer key | empty | Saved in Settings, or `FREELLM_API_KEY` |
| Model | `auto` | Sent as the `model` field; `auto` lets the gateway choose |

The connection test calls `GET /models` with the Bearer token (no tokens spent)
and reports `invalid_api_key`, `model_unavailable`, `ai_network` or `ai_timeout`
with a clear message. Chat requests send OpenAI-style `image_url` data URLs, so
vision-capable models work out of the box; PDF lab reports use the OpenAI `file`
part. Keys are stored server-side only and are never returned by `/api/state`,
`/api/ai-status`, the logs or an error message.

### OpenStreetMap

`GET /api/nearby-medical?lat=&lng=` queries Overpass for hospitals, clinics and
pharmacies within 3 km. Overpass and Nominatim run concurrently with a 12-second
deadline; the first useful result wins. Successful results are cached in memory
for 5 minutes per rounded coordinate, failures for 60 seconds.

If both services fail, the endpoint returns `source: "unavailable"` with an
empty list, an error and a hint. It never returns placeholder facilities. A
descriptive `User-Agent` is sent, as required by the OSM usage policy.

---

## Running the server

```bash
python nutrisafeee.py
```

Or explicitly:

```bash
python -m uvicorn nutrisafeee:app --host 127.0.0.1 --port 8000
```

The first start creates the SQLite schema automatically. No migration or seed
step is needed.

### Dashboard access

| URL | Purpose |
|---|---|
| <http://localhost:8000/> | Real-data dashboard: overview, food, labs, insights, network, SOS, contacts, settings |
| <http://localhost:8000/dashboard> | Alternate six-section dashboard shell |
| <http://localhost:8000/responder> | Read-only telemetry view |
| <http://localhost:8000/classic> | Legacy interface, retained for rollback |
| <http://localhost:8000/docs> | FastAPI interactive API documentation |
| <http://localhost:8000/openapi.json> | OpenAPI schema |

The dashboards are responsive: a sidebar on desktop and a bottom navigation bar
on mobile. Geolocation requires HTTPS or `localhost`.

---

### Public deployment

GitHub stores the code; it does not run FastAPI. To make the app reachable by
other people, deploy it to a host such as Render, Railway, Fly.io or a VPS and
provide `GEMINI_API_KEY` as a **secret environment variable**. Visitors then use
the server-side key and never need their own.

**Never commit the key to the repository.** A key in a public repo is a leaked
key: it can be scraped and abused, and GitHub secret scanning may revoke it.

The current app has no built-in authentication. For a public demo, use a fresh
database with no personal data, restrict the settings/contacts/emergency routes
at a reverse proxy, keep the AI rate limit enabled, and serve over HTTPS. The
included `Procfile` starts the app with proxy headers for hosting platforms.

Full instructions, environment variables and proxy examples:
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

---

## Public demo (GitHub Pages)

A static, mobile-responsive demo of the NutriSafe AI interface is hosted on
GitHub Pages, serving from `docs/demo/` on the `main` branch:

**Live demo:** <https://adityachoudhary67.github.io/Nutrisafe-ai/demo/>

### What the demo shows
The demo mirrors the four workflows — Food Intelligence, Lab Reports, Medical
Network and Emergency SOS — using clearly labelled sample data only. It is a
purely static HTML/CSS/JavaScript page hosted by GitHub Pages; it has **no
backend**, does **not** collect personal health information, does **not** run AI
analysis, does **not** fetch real GPS locations, and makes **no** emergency calls,
SMS messages or dispatch requests.

The full AI analysis stack (live Gemini/DeepSeek/FreeLLMAPI analysis, OpenStreetMap
facility lookup, SQLite storage, real GPS) requires the separately hosted FastAPI
backend described in [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

### Source and documentation
- Source repository: <https://github.com/Adityachoudhary67/Nutrisafe-ai>
- Project documentation: <https://github.com/Adityachoudhary67/Nutrisafe-ai/blob/main/README.md>
- Deployment guide: <https://github.com/Adityachoudhary67/Nutrisafe-ai/blob/main/docs/DEPLOYMENT.md>

---

## API documentation

The full endpoint reference — parameters, request bodies, response examples and
error codes — is in [`docs/API.md`](docs/API.md). The running server also exposes
FastAPI's generated documentation at `/docs`.

Summary:

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/state` | Meals, reports, contacts, telemetry and AI availability |
| `GET` | `/api/ai-status` | Provider, model, key state and optional live probe |
| `POST` | `/api/scan-food` | Analyse and save a meal photo |
| `POST` | `/api/analyze-lab` | Analyse and save a lab report |
| `GET` | `/api/nearby-medical` | Real facilities near a coordinate |
| `POST` | `/api/emergency-dispatch` | Record an emergency alert with real GPS and facility; notifies contacts via configured webhook if present |
| `POST` | `/api/cancel-emergency` | Reset statuses to standby |
| `GET` | `/api/ambulance-telemetry` | Read the telemetry row |
| `POST` | `/api/ambulance-telemetry` | Upsert the telemetry row |
| `POST` | `/api/save-settings` | Persist settings and contacts |
| `POST` | `/api/verify-api-key` | Ask Google whether the key actually works |
| `POST` | `/api/reset-api-key` | Clear the Gemini key stored in the local database |
| `GET` | `/health` | Liveness probe for hosting platforms |

Upload limits: **1 GiB for images and 1 GiB for PDFs**. Food images: JPEG, PNG,
WebP, GIF, BMP, TIFF. Lab reports additionally accept PDF. A 1 GiB upload is an
*acceptance* limit, not an AI request size: files are streamed to temporary disk
storage in bounded chunks, the read stops as soon as the limit is crossed, and
the original is never held in RAM or sent to a provider.

- **Images** are decoded with Pillow, EXIF orientation is applied, the longest
  edge is resized to 1600 px and the result is re-encoded as JPEG (quality 0.85,
  at most 8 MB) before the provider call.
- **PDFs** are read page by page with pypdf and reduced to extracted text before
  the provider call. Page, time, extracted-text and AI-context limits are
  enforced, so a 1 GiB PDF never reaches the provider as a document.
- **Scanned PDFs with no text layer** are rejected with `pdf_no_text`; OCR is not
  available.
- The browser downscales photos up to 25 MB before upload. Larger files skip
  client decoding and are processed on the server.
- Uploads report progress and can be cancelled; temporary files are removed
  after success, failure, timeout or cancellation.

### Memory requirements for large uploads

Although the 1 GiB acceptance limit does not allocate 1 GiB of RAM, practical
device and server memory constraints apply:

| Scenario | Recommended free RAM | Notes |
|---|---|---|
| **Server-side image processing** | ≥ 128 MiB | Pillow decodes the full image before resizing. A 100 MP image can need ~400 MiB temporarily. |
| **Server-side PDF text extraction** | ≥ 64 MiB | pypdf processes pages incrementally; large scanned PDFs with many pages may need more. |
| **Client-side (browser) decoding** | ≥ 64 MiB | The browser downscales images ≤ 25 MB; larger files bypass client decoding. |
| **Concurrent analyses** | Add ~100 MiB per slot | `NUTRISAFE_AI_CONCURRENCY` (default 1) serialises processing. Increase only if you have spare RAM. |

The upload pipeline enforces a free-space floor (`NUTRISAFE_UPLOAD_MIN_FREE_BYTES`,
default 64 MiB) and refuses uploads with `507 insufficient_storage` when the
device or server is low on disk. Temporary files are written to `NUTRISAFE_UPLOAD_TMP_DIR`
(or the system temp directory) and cleaned up on every code path.

The two AI endpoints are rate-limited per client IP; see
[`docs/API.md`](docs/API.md#rate-limiting).

---

## Emergency workflow

The emergency alert creates a **genuine local record** using the device's real
GPS location and a facility selected from the live OpenStreetMap lookup. The
interface is honest about what happens at every step.

1. The user must obtain a real device location from the Medical Network lookup
   (the browser's Geolocation API; requires HTTPS or `localhost`).
2. The user must select one of the real facilities returned by OpenStreetMap.
3. The app asks for confirmation and explains the notification outcome:
   - If an `sms_webhook` URL is configured in Settings, the alert message is
     **POSTed** to that webhook. The response distinguishes:
     - `webhook_accepted: true` + `delivery_confirmed: false` — webhook responded
       `2xx` (notification recorded at webhook endpoint).
     - `webhook_accepted: false` + `delivery_confirmed: false` — webhook configured
       but failed (non-2xx or network error).
   - If no webhook is configured, the alert is **local-only** with
     `webhook_accepted: false`, `delivery_confirmed: false`, and an honest notice.
4. `POST /api/emergency-dispatch` updates `contacts.last_status` for every
   configured contact and upserts the single `ambulance_telemetry` row with the
   user's location and facility.
5. The response contains `simulated: false`, the message text, and the
   `dispatched` array with per-contact statuses.
6. `/responder` reads the telemetry row and labels it with the delivery status.
   With no row it shows "No telemetry".

**No WhatsApp message, SMS, phone call or dispatch request is made by the app
itself.** There is no integration with emergency services. A configured webhook
can forward the message to a third-party service (e.g., a custom SMS gateway or
automation endpoint), but delivery to emergency services is not guaranteed.

### Emergency webhook setup, limitations and status meanings

To receive external notifications from the emergency alert, configure an
`sms_webhook` URL in Settings (or set it via `POST /api/save-settings`). The
webhook must accept `POST` requests with `application/x-www-form-urlencoded`
body containing:

| Field | Description |
|---|---|
| `message` | The full alert text with user location and facility map links. |
| `source` | Always `"NutriSafe AI"`. |

The server sends the request with a 10-second timeout and a descriptive
`User-Agent`.

**Response status meanings:**

| Field | Meaning |
|---|---|
| `webhook_accepted` | Whether the webhook endpoint acknowledged the POST (HTTP 2xx). Always `false` when no webhook is configured. |
| `delivery_confirmed` | `true` **only** when the actual SMS provider supplies a genuine delivery receipt or verified delivery callback. Always `false` with this integration — a 2xx from your own webhook endpoint does not mean the SMS was delivered. |

**Limitations:**
- The webhook is a **fire-and-forget** POST. The app does not retry on failure
  (the user sees the failure in the notice and can retry manually).
- `webhook_accepted` means the webhook endpoint received and acknowledged the
  request — it does **not** mean the message was delivered to the recipient,
  delivered via SMS carrier, or forwarded to an emergency service.
- `delivery_confirmed` remains `false` unless a real delivery receipt mechanism
  is integrated. Do not treat a webhook `2xx` response as proof of SMS delivery.
- HTTPS is required for the webhook URL if the dashboard is served over HTTPS
  (mixed-content blocking).
- There is no authentication on the webhook call; secure your endpoint
  independently (e.g., secret token in the URL, IP allowlist).

---

## Camera permissions and Android/Termux compatibility

The camera capture feature uses the browser's `navigator.mediaDevices.getUserMedia`
API with `facingMode: "environment"` (rear camera) by default, falling back to
`"user"` (front camera) if the environment camera is unavailable. On Android:

- **Chrome/Edge/Firefox**: Fully supported on HTTPS or `localhost`. Grant the
  "Camera" permission when prompted.
- **Termux WebView / standalone browsers**: Camera access requires the app to
  have the `CAMERA` Android permission. For Termux, run `termux-setup-storage`
  and ensure the browser/container has camera permissions in Android Settings.
- **File input fallback**: If `getUserMedia` is unavailable or denied, the
  camera UI provides a standard `<input type="file" accept="image/*" capture>`
  which opens the system camera or gallery.
- **Image processing**: Captured images follow the same pipeline as uploads —
  decoded with Pillow, EXIF orientation applied, longest edge resized to 1600 px,
  re-encoded as JPEG (quality 0.85, ≤ 8 MB) before the AI call.

No camera data is ever stored or transmitted beyond the single analysis request.

---

## Data and privacy

- Meals, reports, contacts, settings and telemetry stay in the local SQLite file.
- Device coordinates are sent to OpenStreetMap for the facility lookup and are
  included in the locally generated alert message.
- With a key configured, uploads are sent to the configured provider (Google by
  default, DeepSeek when selected) for analysis.
- Lab text returned by the model is passed through `scrub_pii()` before it is
  stored or shown: patient-name labels, dates of birth, record numbers, email
  addresses and phone numbers are removed. Reported test values are preserved
  exactly as printed.
- The provider key is stored in **plain text** in SQLite. Use a restricted key,
  keep the database private and rotate the key if it is exposed.
- Logs record provider, model, error code and retry counts. API keys, uploaded
  files and lab values are never written to a log line.
- The `sms_webhook` value is returned by `/api/state` for the settings form.
  Treat it as a secret.
- There is no authentication. Anyone who can reach the port can read and change
  the data. Run on `localhost` or a trusted network, or put the app behind an
  authenticated reverse proxy.
- `.gitignore` excludes `.env`, `*.db`, `*.sqlite*`, `backups/`, caches and
  virtual environments.

---

## Testing

```bash
python -m unittest discover -s tests -v
```

The suite uses a temporary database and stubs network calls, so real data is
never touched and no provider quota is spent. It covers geometry, Overpass
parsing, upload validation (type, size and magic bytes), AI-unavailable
responses, settings persistence, contact upserts, seed cleanup, the emergency alert
and facility caching (`tests/test_api.py`), plus the provider layer
(`tests/test_ai.py`):

- response schemas for food and lab results, including the derived legacy
  aliases and confidence normalisation;
- provider error classification: invalid key, missing model, quota with reset
  hint, 5xx overload, short deadline, network failure, malformed JSON;
- provider configuration: model from `GEMINI_MODEL`, provider switch, DeepSeek
  vision gating, budget below the browser timeout;
- `/api/ai-status` with a cached probe and a failed probe;
- food and lab analysis end to end with a mocked provider, verifying that a
  failure saves nothing and that reported values are stored verbatim;
- PII scrubbing of stored lab text;
- additive schema migration, re-run idempotency and legacy row survival;
- CORS restriction and error-handler registration.

Optional live smoke test against a running server:

```bash
NUTRISAFE_BASE_URL=http://127.0.0.1:8000 python -m unittest discover -s tests -v
```

A real end-to-end run (photo → `gemini-3.8-flash` → structured JSON → SQLite)
is verified manually; see the project report for the commands used.

---

## Performance

The real-data dashboard is self-contained: self-hosted fonts, a local icon
sprite, no editor runtime and no Google Fonts. A cold load of `/` transfers
about **14 KB of gzipped HTML** in six requests, with no third-party origin
before first paint. Leaflet and Chart.js load only when their sections are
opened.

Measured before/after numbers and the method are in
[`PERFORMANCE.md`](PERFORMANCE.md).

---

## Limitations

- Live analysis cannot run without a valid key; the app refuses rather than
  simulating. There is no demo or sample result path.
- The configured model must exist for the key. A missing model is reported as
  `model_unavailable`; the app never substitutes another model.
- Free-tier Gemini models are heavily rate limited (the default
  `gemini-3.8-flash` allows a small number of requests per day). A `429` is
  returned with the provider's own reset hint.
- CORS is same-origin by default; `NUTRISAFE_CORS_ORIGINS` must be set
  explicitly to allow another origin.
- The provider key is stored unencrypted in SQLite.
- There is no authentication, multi-user support or audit log.
- Facility search depends on public OpenStreetMap services and their rate
  limits.
- The emergency alert creates a genuine local record; it does not contact anyone.
- The project is not clinically validated and must not be used as a medical
  device.

## Roadmap

- Add optional API authentication and per-user databases.
- Encrypt or delegate storage of the Gemini key (OS keyring or secret manager).
- Add database migrations and a documented schema-version table.
- Add offline map tiles and a cached facility list.
- Expand automated tests to cover the browser controllers.
- Add Docker and reverse-proxy examples for small self-hosted deployments.

---

## License

Released under the [MIT License](LICENSE).

## Disclaimer

NutriSafe AI is an educational and portfolio project. It is **not** a medical
device, does not provide medical advice, and must not be used for diagnosis,
treatment or emergency response. Always consult a qualified healthcare
professional. In an emergency, call your local emergency number.
