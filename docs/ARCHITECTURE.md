# Architecture

This document describes how NutriSafe AI is put together: the runtime
components, the request flows, the SQLite data model, the frontend modules, the
external services, and the security boundaries.

> **Not a medical device.** NutriSafe AI does not diagnose, treat, prescribe, or
> dispatch emergency services. The emergency flow is a local simulation.

---

## 1. System context

NutriSafe AI is a **single-process, local-first web application**. One FastAPI
process serves the HTML pages, the JSON API and the static assets. State lives
in a SQLite file on the same machine. The only outbound network calls are:

1. **The configured AI provider** (Google Gemini by default, DeepSeek when
   `NUTRISAFE_AI_PROVIDER=deepseek`) — only when a key is configured and a user
   uploads a food photo or lab report, or asks to verify the connection.
2. **OpenStreetMap** (Overpass, with a Nominatim fallback) — only when a user
   asks for nearby medical facilities.
3. **CDNs** — Chart.js and Leaflet, loaded on demand by the dashboard. The
   landing page and first paint use no third-party origin.

```text
                    ┌─────────────────────────────────────────────┐
                    │              Browser (same origin)           │
                    │  /            /dashboard      /responder     │
                    │  index.html   dashboard.html  responder.html │
                    │        static/js/*.js, static/css/*.css      │
                    └──────────────────────┬──────────────────────┘
                                           │ HTTP / JSON
                    ┌──────────────────────▼──────────────────────┐
                    │           FastAPI (nutrisafeee.py)           │
                    │  pages · /api/* · static mount · gzip/cache  │
                    └───────┬───────────────────────────┬──────────┘
                            │                           │
              ┌─────────────▼─────────────┐   ┌─────────▼─────────────┐
              │  SQLite (nutrisafe_*.db)  │   │  External services    │
              │  config · meals · labs    │   │  Gemini / DeepSeek    │
              │  contacts · telemetry     │   │  Overpass/Nominatim   │
              └───────────────────────────┘   └───────────────────────┘
```

There is no worker process, message queue, cache server, or authentication
service. That is deliberate: the project is an educational, local-first
clinical-intelligence demo, not a hospital deployment.

---

## 2. Runtime components

### 2.1 `nutrisafeee.py`

A single module that contains:

| Area | Responsibility |
|---|---|
| Configuration | `.env` loader, environment overrides, paths, upload limits, CORS origins |
| Database | schema creation, additive column migration, one-time removal of untouched seed rows, connection helpers |
| Schemas | Pydantic request/response models for food and lab analysis, upload content sniffing |
| AI analysis | calls `ai_providers`, validates the returned JSON, scrubs PII, persists the result |
| Error handling | central handlers for `AIError`, `HTTPException` and unexpected exceptions |
| Geo lookup | Overpass query, Nominatim fallback, concurrent race with a deadline, in-memory cache |
| Emergency simulation | local contact status updates and telemetry upsert; nothing is sent |
| Pages | `/`, `/dashboard`, `/responder` served from `templates/`; `/classic` served from an inline legacy string |
| Delivery | gzip for text responses, long-lived cache headers for immutable static assets |

Key startup behaviour:

1. `.env` is read (if present) without overwriting existing environment variables.
2. `init_db()` creates the schema with `CREATE TABLE IF NOT EXISTS`, inserts
   a single `config` row if the table is empty, and **adds** any columns added
   since the schema was first created (`meals.analysis_json`,
   `meals.confidence`, `lab_reports.analysis_json`, `lab_reports.confidence`).
   Existing rows are never dropped or rewritten.
3. `clear_seed_placeholders()` removes the old, untouched demo contacts and
   telemetry row once. Edited or user-created rows are never removed.
4. The app mounts `/static` and registers the API routes and exception
   handlers.

### 2.1b `ai_providers.py`

The single place where provider knowledge lives. Routes never import the
provider SDK directly.

| Area | Responsibility |
|---|---|
| Configuration | `NUTRISAFE_AI_PROVIDER`, `GEMINI_MODEL`, `GEMINI_API_MODE`, timeouts, attempt count, total budget |
| Credentials | key resolution helpers; no key is ever returned to a client or written to a log |
| Transport | Gemini `generate_content`, opt-in Google Interactions API, DeepSeek chat completions |
| Errors | `AIError` with HTTP status, stable `code`, `retryable`, provider, model and hint |
| Classification | maps status/body/exception → `invalid_api_key`, `model_unavailable`, `quota_exceeded`, `upstream_unavailable`, `content_blocked`, `ai_timeout`, `ai_network` |
| JSON | `parse_json()` tolerates fenced and prose-wrapped output; unusable output raises instead of guessing |
| Probing | `verify_key()` and `probe()` (free metadata call, cached by the route) |

Rules enforced here: no silent model substitution, no retry on a permanent
error, no invented content when a provider fails.

### 2.1c `uploads.py` and `media.py`

The upload pipeline is split from the routes so it can be tested without a
provider.

| Module | Responsibility |
|---|---|
| `uploads.py` | Validate the declared type, sniff magic bytes, stream 1 MiB chunks to a per-request temp directory, enforce the 1 GiB acceptance limit and free-space floor, return an `UploadedFile`, and clean up partial files on every error path |
| `media.py` | `process_image`: Pillow decode with EXIF orientation, pixel ceiling, 1600 px resize, JPEG re-encode; `extract_pdf_text`: pypdf page-by-page extraction with page/time/character/AI-context limits |

Both modules raise `HTTPException` (directly or via `MediaError`) with stable
codes, so a failed upload never reaches a provider and never leaves temp files
behind.

### 2.2 SQLite

The database file defaults to `nutrisafe_master.db` next to `nutrisafeee.py`.
It can be relocated with `NUTRISAFE_DB`. The file is intentionally git-ignored:
it can contain personal contacts and a plain-text Gemini key.

### 2.3 Frontend

Plain HTML, CSS and ES2017-era JavaScript. No build step, bundler, framework or
package manager. Pages are served as static text and fetch JSON from the same
origin.

| Module | Used by | Responsibility |
|---|---|---|
| `static/js/api.js` | `/`, `/dashboard` | `fetch` wrapper: JSON parsing, readable errors, in-flight GET de-duplication, per-endpoint timeouts (90 s scan, 120 s lab), `aiStatus()` |
| `static/js/ui.js` | `/`, `/dashboard` | DOM helpers, HTML escaping, number/date formatting, toasts, theme, `describeApiError()` and `renderError()` with a Retry button |
| `static/js/home.js` | `/` | Controller for the real-data dashboard, including in-flight guards and retry handlers |
| `static/js/app.js` | `/dashboard` | Controller for the alternate six-section shell, including in-flight guards and retry handlers |
| `static/js/charts.js` | `/dashboard` | Chart.js wrappers; plots only values returned by the API |
| `static/js/responder.js` | `/responder` | Polls telemetry; shows a neutral map until a position exists |
| `static/js/landing.js` | none | Legacy helper, no longer loaded by any page |

The two dashboards (`/` and `/dashboard`) call the same API and are kept as
separate presentation shells. `/classic` is the original single-page interface,
retained for rollback; it is not the supported dashboard.

---

## 3. Request flows

### 3.1 Food analysis — `POST /api/scan-food`

```text
Browser ──multipart image──▶ FastAPI
                              ├─ resolve key (request → DB → env)
                              ├─ if no key or provider package missing → 503 ai_unavailable
                              ├─ stream upload to a per-request temp dir:
                              │    type + 1 GiB limit + magic bytes
                              ├─ Pillow: EXIF orientation, 1600 px, JPEG 0.85
                              ├─ ai_providers.generate_json (deadline budget + retries)
                              ├─ validate the 7 required keys → 502 ai_incomplete
                              ├─ empty food_items → 422 food_not_identified
                              ├─ INSERT INTO meals (+ analysis_json, confidence)
                              ├─ remove the temp dir (success, failure or timeout)
                              └─ 200 honest schema + derived aliases, saved: true
```

Nothing is written before a complete, valid provider response exists. A missing
key, missing package, invalid key, missing model, quota, provider outage,
timeout or incomplete JSON produces a structured error and leaves the database
unchanged. The browser shows the error with a **Retry** button whenever the
error is marked `retryable`.

### 3.2 Lab report analysis — `POST /api/analyze-lab`

Same shape as food analysis. The upload may be JPEG, PNG, WebP or PDF. The
provider returns `metrics[]`, `pathology_code`, `recommended_specialty`,
`ai_clinical_analysis`, `report_summary`, `recommended_foods[]` and
`confidence`. `out_of_range` is derived from `status`, not trusted from the
model. Stored text passes through `scrub_pii()` first. The metrics and foods
arrays are stored as JSON text in `lab_reports`; the dashboard parses them back
into objects.

The most recent report supplies the `required_specialty` and `pathology_code`
shown on the Medical Network page, and is also passed to the food-analysis
prompt as context.

### 3.3 Nearby facilities — `GET /api/nearby-medical?lat=&lng=`

```text
FastAPI
  ├─ read latest lab specialty (or "General Physician")
  ├─ cache hit for rounded coordinates? → return cached payload
  ├─ race two workers with a 12 s deadline:
  │     Overpass  (hospitals/clinics/pharmacies within 3 km)
  │     Nominatim (bounded "hospital" search, 1.1 s rate limit)
  ├─ first useful result wins; empty result is a short-gap fallback
  └─ return top 3 by haversine distance, or an explicit "unavailable" payload
```

Successful responses are cached for 5 minutes per rounded coordinate;
failures for 60 seconds. A failure returns `source: "unavailable"`, an empty
list, an `error` and a `hint` — never placeholder facilities.

### 3.4 Emergency alert — `POST /api/emergency-dispatch`

The client must supply a real device location **and** a facility selected from
the live OpenStreetMap lookup. The server:

1. rejects missing location (`400 location_required`);
2. rejects a missing facility (`400 facility_required`);
3. builds a human-readable alert message containing both map links;
4. updates `contacts.last_status` for every configured contact, setting the
   status to reflect the notification outcome:
   - `Webhook accepted (HH:MM:SS)` — webhook endpoint responded with `2xx`.
   - `Webhook failed (HH:MM:SS)` — webhook configured but failed (non-2xx or network error).
   - `Alert created (HH:MM:SS)` — no webhook configured.
5. upserts the single `ambulance_telemetry` row with the user's location and
   facility, and records the delivery status (`webhook_accepted`,
   `webhook_failed`, or `alert_created`);
6. returns `simulated: false`, `webhook_accepted` (boolean),
   `delivery_confirmed` (boolean — only true with actual delivery receipt from SMS provider),
   the `dispatched` array with per-contact statuses, and a `notice`
   summarising the outcome.

**No WhatsApp message, SMS, phone call or dispatch request is made by the app
itself.** There is no integration with emergency services. A configured
`sms_webhook` URL can forward the alert message to a third-party service; the
response records whether the webhook responded successfully (`2xx`) or failed.
If no webhook is configured, the alert is local-only and both `webhook_accepted` and
`delivery_confirmed` are `false`.

### 3.5 Telemetry

| Endpoint | Description |
|---|---|
| `GET /api/ambulance-telemetry` | Reads the single telemetry row and returns its status. |
| `POST /api/cancel-emergency` | Resets contact statuses to "Standby (Confirmed Safe)" and the telemetry row status to "Standby". |

### 3.5 State and settings

`GET /api/state` is the read model for both dashboards: configuration flags,
the AI block (provider, model, timeouts), the last 20 meals, all lab reports,
all contacts and the telemetry row.
`POST /api/save-settings` is the write model: it updates the key only when a
non-blank key is supplied, upserts contact slots, and deletes a slot when both
name and phone are cleared. `POST /api/reset-api-key` clears the database copy
of the provider key; an environment key is left to the server operator.
`POST /api/verify-api-key` asks the provider whether the key and the configured
model are usable; it never stores a key on its own.
`GET /api/ai-status` reports the effective AI configuration and, with
`?probe=true`, runs the same check with a TTL cache so repeated refreshes cost
nothing.
`GET /health` is a dependency-free liveness probe for hosting platforms.

---

## 4. Data model

Schema (the original tables, plus additive columns):

```sql
config(id INTEGER PRIMARY KEY, gemini_key TEXT, sms_webhook TEXT, auto_open_wa INTEGER)

meals(id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, dish_name TEXT,
      portion_grams REAL, calories REAL, protein_g REAL, carbs_g REAL, fat_g REAL,
      iron_mg REAL, fiber_g REAL, organ_synergy TEXT, clinical_summary TEXT,
      analysis_json TEXT, confidence REAL)          -- added, nullable

lab_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, report_date TEXT, metrics_json TEXT,
            ai_clinical_analysis TEXT, recommended_specialty TEXT, pathology_code TEXT,
            recommended_foods_json TEXT,
            analysis_json TEXT, confidence REAL)    -- added, nullable

contacts(slot INTEGER PRIMARY KEY, name TEXT, relation TEXT, phone TEXT, last_status TEXT)

ambulance_telemetry(id INTEGER PRIMARY KEY, lat REAL, lng REAL, status TEXT, updated_at TEXT)
```

Notes:

- `config` and `ambulance_telemetry` are single-row tables (`id = 1`).
- `metrics_json` and `recommended_foods_json` are JSON-encoded text columns.
- `contacts.slot` is the stable key used by the settings upsert.
- Tables are created with `IF NOT EXISTS`. Column additions are **additive and
  non-destructive**: `init_db()` adds `meals.analysis_json`,
  `meals.confidence`, `lab_reports.analysis_json` and `lab_reports.confidence`
  when they are missing and never drops or rewrites existing rows, so running
  the app against an older database preserves every record.

---

## 5. External integrations

### AI provider (key required)

- One module owns this: `ai_providers.py`. Routes never call the SDK.
- Default: `gemini-3.8-flash` through `google-genai`, JSON output. Override
  with `GEMINI_MODEL`; `GEMINI_API_MODE=interactions` switches to Google's
  recommended Interactions API.
- Optional: `NUTRISAFE_AI_PROVIDER=deepseek` uses DeepSeek Chat. DeepSeek is
  text-only by default, so uploads are refused with `provider_no_vision`
  instead of being sent to a model that cannot read them.
- Key resolution order: request form field → `config.gemini_key` →
  `GEMINI_API_KEY` (or `DEEPSEEK_API_KEY`).
- Every attempt has a per-request timeout (`GEMINI_TIMEOUT_SECONDS`, default
  45 s) and transient errors are retried up to `GEMINI_MAX_ATTEMPTS` (default
  3). The whole request is capped by `NUTRISAFE_AI_BUDGET_SECONDS` (default
  70 s), which must stay below the browser timeout so the client always
  receives JSON.
- When unavailable, the API returns a structured error (`503 ai_unavailable`,
  `401 invalid_api_key`, `404 model_unavailable`, `429 quota_exceeded`, …);
  no sample data, and no silent substitution of a different model.
- Uploads are sent to the provider only when the user explicitly runs an
  analysis (or asks for a connection check).

### OpenStreetMap

- Overpass mirrors: `overpass-api.de` and `z.overpass-api.de`.
- Query: nodes and ways tagged `amenity=hospital|clinic|pharmacy` within 3 km.
- Fallback: Nominatim bounded search, rate-limited to one request per 1.1 s.
- A descriptive `User-Agent` is sent, as required by OSM usage policy.
- Results are cached in memory only; nothing is persisted.

### CDNs

- Chart.js and Leaflet are loaded from public CDNs by the dashboards on demand.
- If a CDN is unreachable, tables and the facility list still work; the map or
  charts show a plain message.
- Fonts are self-hosted; the icon sprite is local. `/` has no third-party origin
  before first paint.

---

## 6. Reliability and failure modes

| Failure | Behaviour |
|---|---|
| Provider package missing | 503 `ai_unavailable`; Analyse buttons disabled; reason shown in the UI |
| No key configured | 503 `ai_unavailable`; nothing saved |
| Key rejected by the provider | 401 `invalid_api_key`; nothing saved |
| `GEMINI_MODEL` not available to this key | 404 `model_unavailable`, naming the model; no substitution |
| Provider rate limit / daily quota | 429 `quota_exceeded` with the provider's reset hint; retried only if transient |
| Provider 5xx / overload | retried up to `GEMINI_MAX_ATTEMPTS`, then 502 `upstream_unavailable` |
| Deadline or network timeout | 504 `ai_timeout` / 502 `ai_network`; retryable in the UI |
| Model returns unusable JSON | 502 `ai_invalid_response` / `ai_incomplete`; discarded, nothing saved |
| Model honestly cannot read the upload | 422 `food_not_identified` / `no_readable_results`; nothing saved |
| File type or magic bytes wrong | 400 `invalid_file`; the provider is never called |
| Browser gives up first | prevented: the API budget is below the client timeout |
| Database write error | 500 `db_error`; the analysis result is not silently claimed as saved |
| Overpass and Nominatim both fail | `source: "unavailable"`, empty list, error + hint; no placeholders |
| Telemetry row absent | 404 `no_telemetry`; responder shows an empty state |
| Invalid telemetry coordinates | 400 with a plain message |
| Missing SOS location / facility | 400 `location_required` / `facility_required` |
| Template missing | 500 with the template name |
| Static asset stale after edit | cache headers (1 h for CSS/JS, 1 year for fonts/images); hard-refresh |

The application never substitutes fabricated clinical values for a failed
integration. That is a core design rule, not a fallback.

---

## 7. Security and privacy boundaries

- **Local-first by default.** The database stays on the machine. No analytics,
  telemetry or accounts are used.
- **No authentication.** Anyone who can reach the port can read and write the
  local data. Run it on `127.0.0.1` or a trusted network only.
- **CORS is same-origin by default.** No CORS middleware is installed unless
  `NUTRISAFE_CORS_ORIGINS` is set to a comma-separated allow-list, so a page on
  another origin cannot read API responses with the user's cookies.
- **AI endpoints are rate-limited per client IP** (default 20 requests per
  minute, `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE`; `0` disables). The counter is
  in memory and per process. This protects the server-side provider key from
  casual quota abuse, not from a determined attacker.
- **Provider keys are stored in plain text** in SQLite (or supplied through the
  environment). Use a restricted key, keep the database private, and rotate the
  key if the file is exposed. Keys never appear in responses, logs or error
  messages; `ai_providers.redact()` strips them as a second line of defence.
- **The `sms_webhook` value is returned by `/api/state`** so the settings form
  can display it. Treat it as a secret and do not expose the server publicly.

The emergency alert supports an optional outbound webhook notification. The
webhook is a plain POST target (`application/x-www-form-urlencoded` with
`message` and `source` fields), sent with a 10-second timeout. The app records
`webhook_accepted` when the webhook responds with a `2xx` status; any other
outcome leaves the alert in `webhook_failed`. `delivery_confirmed` remains
`false` because no provider-side delivery receipt is tracked yet.
- **Uploads are validated** before any provider call: declared content type,
  a 1 GiB acceptance limit per file, and magic-byte inspection of the actual
  bytes (so a renamed executable cannot be uploaded as a PNG or PDF). Files are
  streamed in 1 MiB chunks into a per-request temporary directory; the read
  stops as soon as the limit is crossed, so an oversized upload is never fully
  buffered or held in RAM.
- **The 1 GiB limit is an acceptance limit, not an AI request size.** Images are
  resized to a 1600 px JPEG (at most 8 MB) and PDFs are reduced to extracted
  text (at most 60k characters) before the provider call. A provider never
  receives the original file.
- **PDFs are processed page by page** with independent page, time, extracted
  text and AI-context limits. Scanned PDFs without a text layer are rejected
  with `pdf_no_text`; there is no OCR. HEIC/HEIF is unsupported.
- **Temporary files are removed** after success, failure, timeout or
  cancellation. Each request gets its own directory, so a worker thread that
  outlives a cancellation cannot leave files behind. Insufficient disk space is
  reported as `507 insufficient_storage`.
- **No antivirus scanning** is performed.
- **Lab text is scrubbed of PII** (`scrub_pii()`) before it is stored or
  returned: patient-name labels, dates of birth, record numbers, e-mail
  addresses and phone numbers. Reported test values are preserved exactly.
- **Logs** contain the provider, model, error code and retry counts. Keys,
  uploaded content and lab values are never logged.
- **No TLS.** Put a reverse proxy in front of the app if it must be reached
  over an untrusted network.
- **No real emergency dispatch.** The SOS flow writes local rows only.

See the “Data and privacy” section of the README for the user-facing version.

---

## 8. Design decisions and non-goals

| Decision | Rationale |
|---|---|
| One Python module, no framework scaffolding | Keeps the educational project easy to read and run on Termux |
| SQLite, no ORM | Zero setup; the schema is small and explicit |
| No sample clinical data | A health tool must not present invented values as real |
| Server-rendered HTML + vanilla JS | No build step; works on low-resource devices |
| Gemini is key-gated | The package is installed, but no upload is sent to Google without a configured key |
| Simulation-only SOS | The project must not imply real emergency coverage |
| `/classic` retained | A rollback path for the original UI; clearly marked legacy |

Non-goals: multi-user accounts, HIPAA/GDPR compliance, clinical validation,
real dispatch integration, offline map tiles, and automated database migrations.

---

## 9. Extension points

- **New analysis type:** add a route that validates the upload, calls Gemini with
  a JSON schema, validates the required keys, then writes to a new table.
- **New data source:** implement a `lookup_*` function returning the same shape
  as `overpass_lookup`, then add it to the race in `lookup_nearby`.
- **New dashboard section:** add markup to `templates/index.html` and a render
  function in `static/js/home.js`; reuse `API.get` and `UI` helpers.
- **Deployment:** run behind a reverse proxy, set `NUTRISAFE_CORS_ORIGINS`,
  `NUTRISAFE_DB` and `NUTRISAFE_HOST`, and add authentication at the proxy.

---

## 10. Related documents

- [`../README.md`](../README.md) — overview, features and quick start
- [`SETUP.md`](SETUP.md) — installation and operation
- [`API.md`](API.md) — endpoint reference
- [`DEPLOYMENT.md`](DEPLOYMENT.md) — public hosting and key safety
- [`../REAL_DATA_AUDIT.md`](../REAL_DATA_AUDIT.md) — what was fabricated and what replaced it
- [`../PERFORMANCE.md`](../PERFORMANCE.md) — measured delivery numbers
