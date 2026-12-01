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

1. **Google Gemini** — only when a key is configured and a user uploads a food
   photo or lab report.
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
              │  config · meals · labs    │   │  Gemini (optional)    │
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
| Database | schema creation, one-time removal of untouched seed rows, connection helpers |
| AI analysis | Gemini food-photo and lab-report analysis, JSON validation, persistence |
| Geo lookup | Overpass query, Nominatim fallback, concurrent race with a deadline, in-memory cache |
| Emergency simulation | local contact status updates and telemetry upsert; nothing is sent |
| Pages | `/`, `/dashboard`, `/responder` served from `templates/`; `/classic` served from an inline legacy string |
| Delivery | gzip for text responses, long-lived cache headers for immutable static assets |

Key startup behaviour:

1. `.env` is read (if present) without overwriting existing environment variables.
2. `init_db()` creates the schema with `CREATE TABLE IF NOT EXISTS` and inserts
   a single `config` row if the table is empty.
3. `clear_seed_placeholders()` removes the old, untouched demo contacts and
   telemetry row once. Edited or user-created rows are never removed.
4. The app mounts `/static` and registers the API routes.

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
| `static/js/api.js` | `/`, `/dashboard` | `fetch` wrapper: 25 s default timeout, JSON parsing, readable errors, in-flight GET de-duplication |
| `static/js/ui.js` | `/`, `/dashboard` | DOM helpers, HTML escaping, number/date formatting, toasts, theme |
| `static/js/home.js` | `/` | Controller for the real-data dashboard |
| `static/js/app.js` | `/dashboard` | Controller for the alternate six-section shell |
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
                              ├─ validate content type + 10 MB limit
                              ├─ resolve key (request → DB → env)
                              ├─ if no key or google-genai missing → 503 ai_unavailable
                              ├─ Gemini 2.5 Flash (JSON response mode)
                              ├─ validate required keys
                              ├─ INSERT INTO meals
                              └─ 200 {dish_name, macros, summary, saved: true}
```

Nothing is written before a complete, valid Gemini response exists. A missing
key, missing package, Gemini error, or incomplete JSON produces an explicit
error and leaves the database unchanged.

### 3.2 Lab report analysis — `POST /api/analyze-lab`

Same shape as food analysis. The upload may be JPEG, PNG, WebP or PDF. Gemini
returns `metrics[]`, `pathology_code`, `recommended_specialty`,
`ai_clinical_analysis` and `recommended_foods[]`. The metrics and foods arrays
are stored as JSON text in `lab_reports`; the dashboard parses them back into
objects.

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

### 3.4 Emergency simulation — `POST /api/emergency-dispatch`

The client must supply a real device location **and** a facility selected from
the live lookup. The server:

1. rejects missing location (`400 location_required`);
2. rejects a missing facility (`400 facility_required`);
3. builds a human-readable simulation message containing both map links;
4. updates `contacts.last_status` for every configured contact;
5. upserts the single `ambulance_telemetry` row with the facility position;
6. returns `simulated: true` and `message_sent: false`.

No WhatsApp message, SMS, phone call, or dispatch request is made. The
`/responder` page reads the same row and labels it as simulated. With no row it
returns `404 no_telemetry` and the page shows “No telemetry”.

### 3.5 State and settings

`GET /api/state` is the read model for both dashboards: configuration flags,
the last 20 meals, all lab reports, all contacts and the telemetry row.
`POST /api/save-settings` is the write model: it updates the key only when a
non-blank key is supplied, upserts contact slots, and deletes a slot when both
name and phone are cleared. `POST /api/reset-api-key` clears the database copy
of the Gemini key; an environment key is left to the server operator.
`POST /api/verify-api-key` performs a minimal Gemini call so the dashboard can
show whether Google accepts the key; it never stores a key on its own.
`GET /health` is a dependency-free liveness probe for hosting platforms.

---

## 4. Data model

Schema (unchanged from the original application):

```sql
config(id INTEGER PRIMARY KEY, gemini_key TEXT, sms_webhook TEXT, auto_open_wa INTEGER)

meals(id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, dish_name TEXT,
      portion_grams REAL, calories REAL, protein_g REAL, carbs_g REAL, fat_g REAL,
      iron_mg REAL, fiber_g REAL, organ_synergy TEXT, clinical_summary TEXT)

lab_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, report_date TEXT, metrics_json TEXT,
            ai_clinical_analysis TEXT, recommended_specialty TEXT, pathology_code TEXT,
            recommended_foods_json TEXT)

contacts(slot INTEGER PRIMARY KEY, name TEXT, relation TEXT, phone TEXT, last_status TEXT)

ambulance_telemetry(id INTEGER PRIMARY KEY, lat REAL, lng REAL, status TEXT, updated_at TEXT)
```

Notes:

- `config` and `ambulance_telemetry` are single-row tables (`id = 1`).
- `metrics_json` and `recommended_foods_json` are JSON-encoded text columns.
- `contacts.slot` is the stable key used by the settings upsert.
- The schema is created with `IF NOT EXISTS`; there are no migrations.

---

## 5. External integrations

### Gemini (key required)

- Package: `google-genai` (installed by `requirements.txt`).
- Model: `gemini-2.5-flash`, JSON response MIME type.
- Key resolution order: request form field → `config.gemini_key` → `GEMINI_API_KEY`.
- When unavailable, the API returns HTTP 503 `ai_unavailable`; no sample data.
- Uploads are sent to Google only when the user explicitly runs an analysis.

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
| `google-genai` missing | 503 `ai_unavailable`; Analyse buttons disabled; reason shown in the UI |
| No Gemini key | 503 `ai_unavailable`; nothing saved |
| Gemini error / bad JSON | 502 `ai_error` or `ai_incomplete`; nothing saved |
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
- **CORS is open by default** (`*`) for local development. Set
  `NUTRISAFE_CORS_ORIGINS` to a comma-separated allow-list when exposing the
  server.
- **AI endpoints are rate-limited per client IP** (default 20 requests per
  minute, `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE`; `0` disables). The counter is
  in memory and per process. This protects the server-side Gemini key from
  casual quota abuse, not from a determined attacker.
- **The Gemini key is stored in plain text** in SQLite (or supplied through the
  environment). Use a restricted key, keep the database private, and rotate the
  key if the file is exposed.
- **The `sms_webhook` value is returned by `/api/state`** so the settings form
  can display it. Treat it as a secret and do not expose the server publicly.
- **Uploads are validated** by declared content type and a 10 MB limit before
  any analysis. There is no antivirus scanning.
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
