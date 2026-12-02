# Setup and operation

This guide covers installation on **Termux (Android)** and on a standard
Linux/macOS/Windows machine, configuration, running the server, testing, and
routine maintenance.

> **Not a medical device.** NutriSafe AI is an educational project. Do not use
> it as the only source for a clinical decision or as a substitute for
> emergency services.

---

## 1. Requirements

| Requirement | Notes |
|---|---|
| Python | 3.10 or newer; tested on Python 3.14 in Termux |
| pip | Bundled with Python; upgrade it before installing |
| Git | Only needed to clone the repository |
| Disk | A few MB for the code; the SQLite database grows with uploaded analyses |
| Network | Needed for Gemini analysis, OpenStreetMap lookups, and the optional Chart.js/Leaflet CDNs |

No Node.js, database server, Redis, or build tool is required.

---

## 2. Termux (Android)

```bash
pkg update && pkg upgrade
pkg install python git

# Optional: allow access to shared storage for uploads
termux-setup-storage
```

Clone the repository (replace the URL with the published repository):

```bash
git clone https://github.com/Adityachoudhary67/Nutrisafe-ai.git
cd nutrisafe-ai
```

Create an isolated environment and install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` includes `google-genai`; a valid key is still required for
live analysis.

If `venv` is unavailable in your Termux Python build, install into the user
site instead:

```bash
python -m pip install --user -r requirements.txt
```

---

## 3. Standard Linux, macOS or Windows

```bash
git clone https://github.com/Adityachoudhary67/Nutrisafe-ai.git
cd nutrisafe-ai

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

On Windows, use `py -m venv .venv` if `python3` is not available.

---

## 4. Configuration

### 4.1 Create the local environment file

```bash
cp .env.example .env
```

`.env` is git-ignored. Existing shell variables take precedence over values in
the file.

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | empty | Gemini key used for food and lab analysis |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Model to call; never substituted silently |
| `GEMINI_API_MODE` | `generate_content` | `generate_content` or `interactions` |
| `GEMINI_TIMEOUT_SECONDS` | `45` | Per-attempt timeout in seconds |
| `GEMINI_MAX_ATTEMPTS` | `3` | Attempts per analysis, including the first |
| `NUTRISAFE_AI_BUDGET_SECONDS` | `70` | Hard ceiling for one analysis including retries |
| `NUTRISAFE_AI_PROVIDER` | `gemini` | `gemini` or `deepseek` |
| `DEEPSEEK_API_KEY` | empty | DeepSeek key, only when the provider is `deepseek` |
| `NUTRISAFE_DB` | `nutrisafe_master.db` | SQLite database path |
| `NUTRISAFE_HOST` | `0.0.0.0` | Bind address for `python nutrisafeee.py` |
| `NUTRISAFE_PORT` | `8000` | Port for `python nutrisafeee.py` |
| `NUTRISAFE_LOG_LEVEL` | `INFO` | Logging level; keys and uploads are never logged |
| `NUTRISAFE_CORS_ORIGINS` | empty | Allowed browser origins; empty means same-origin only |
| `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE` | `20` | AI analysis requests per client IP per minute; `0` disables |

For a local-only server, set:

```dotenv
NUTRISAFE_HOST=127.0.0.1
```

### 4.2 AI provider key

You can configure the key in either of two ways:

1. **Dashboard Settings** — paste it into the provider key field. It is stored in
   the `config` table of the local SQLite database. A blank field never erases
   a stored key.
2. **Environment** — set `GEMINI_API_KEY` in `.env` or the shell. This is used
   when the database has no stored key.

The key is stored in **plain text** either way. Use a restricted key, keep the
database private, and rotate the key if it is exposed.

The Settings panel has three controls:

- **Save key** — stores the pasted key. Surrounding quotes, a copied
  `GEMINI_API_KEY=` prefix and line breaks from a wrapped terminal paste are
  removed first. A key with ordinary spaces is rejected with a message, because
  a real key is one continuous string.
- **Test key** — asks Google whether the key works and reports the result.
- **Reset key** — clears the database copy after confirmation. It does not
  remove a server-side `GEMINI_API_KEY` environment variable.

Saving runs the Google check automatically, so the dashboard reports whether
the key was accepted rather than assuming it is active.

`requirements.txt` installs the `google-genai` package. Without a valid key,
`/api/scan-food` and `/api/analyze-lab` return HTTP `503` `ai_unavailable`; no
sample results are generated.

### 4.3 Emergency contacts

Add up to five contacts in the dashboard's **Contacts** or **Settings** section.
They are stored locally and are used only to update `last_status` during the
emergency alert flow (the alert is always local; the webhook merely forwards the
message if configured, and delivery is never claimed).

---

## 5. Running the server

```bash
python nutrisafeee.py
```

The startup banner prints the local URLs. By default the server listens on
`0.0.0.0:8000`.

Equivalent explicit command:

```bash
python -m uvicorn nutrisafeee:app --host 127.0.0.1 --port 8000
```

Useful variants:

```bash
# Auto-reload while editing
python -m uvicorn nutrisafeee:app --host 127.0.0.1 --port 8000 --reload

# A different port
NUTRISAFE_PORT=8080 python nutrisafeee.py
```

Open:

| URL | Purpose |
|---|---|
| <http://localhost:8000/> | Real-data dashboard |
| <http://localhost:8000/dashboard> | Alternate six-section dashboard |
| <http://localhost:8000/responder> | Telemetry view (empty until posted) |
| <http://localhost:8000/classic> | Legacy interface, retained for rollback |
| <http://localhost:8000/docs> | FastAPI's generated OpenAPI UI |
| <http://localhost:8000/openapi.json> | OpenAPI schema |

The first start creates the database and schema automatically. There is no
separate migration or seed step: any columns added since the schema was first
created are added in place, without touching existing rows.

---

## 6. Testing

```bash
python -m unittest discover -s tests -v
```

The suite uses a temporary database and stubs the network, so it does not touch
your real data and spends no provider quota. It covers geometry, Overpass
parsing, upload validation (type, size and magic bytes), AI-unavailable
responses, settings persistence, contact upserts, seed cleanup, the SOS
simulation and facility caching (`tests/test_api.py`), plus the provider layer
and schemas (`tests/test_ai.py`): error classification, model configuration,
food/lab response contracts, PII scrubbing, additive migration and CORS
restrictions. 106 tests, roughly 10 seconds.

Optional live smoke test against a running server:

```bash
NUTRISAFE_BASE_URL=http://127.0.0.1:8000 python -m unittest discover -s tests -v
```

---

## 7. Data, backup and restore

The database is a single SQLite file (default `nutrisafe_master.db`). It
contains meals, lab reports, contacts, settings, the optional Gemini key and the
telemetry row.

**Back up** while the server is stopped, or use SQLite's online backup:

```bash
# Simple copy (server stopped)
cp nutrisafe_master.db "nutrisafe_master.$(date +%Y%m%d-%H%M%S).db"

# Online backup (server running)
sqlite3 nutrisafe_master.db ".backup 'nutrisafe_master.backup.db'"
```

**Restore** with the server stopped:

```bash
mv nutrisafe_master.db nutrisafe_master.before-restore.db
cp nutrisafe_master.backup.db nutrisafe_master.db
```

Keep backups out of version control. `.gitignore` excludes `*.db`, `*.sqlite*`
and `backups/`.

To start over with an empty database, stop the server, move the file aside, and
start the server again. The schema is recreated; there is no automatic seeding
of fake contacts or telemetry.

---

## 8. Updating

```bash
git pull
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Restart the server after pulling. Static assets are cached by the browser for
up to an hour; hard-refresh if the old styling persists.

---

## 9. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ModuleNotFoundError: fastapi` | The virtual environment is not active, or dependencies were not installed. Run `source .venv/bin/activate` and `python -m pip install -r requirements.txt`. |
| "AI unavailable" | `google-genai` is missing or no key is configured. Install the package and add a key in Settings. |
| `503 ai_unavailable` from curl | Expected without a key/package. This is not a crash. |
| `401 invalid_api_key` | The provider rejected the key. Re-paste it in Settings and use **Test key**. |
| `404 model_unavailable` | `GEMINI_MODEL` is not available to this key. Set it to a model your key can use; the app never substitutes one for you. |
| `429 quota_exceeded` | The provider rate limit or daily free-tier quota was reached. The message includes the provider's own reset time; wait, or use a billed key. |
| `502 upstream_unavailable` / `504 ai_timeout` | The provider is busy or slow. The server already retried; press **Retry** in the dashboard. |
| `502 ai_incomplete` | The model returned JSON without every required key. Nothing was saved; retry. |
| `422 food_not_identified` / `no_readable_results` | The model honestly could not read the upload. Nothing was saved; use a clearer photo or a sharper scan. |
| "OpenStreetMap lookup failed" | Public Overpass instances are often busy. Retry after the 60-second failure cache expires. |
| Map area blank | Leaflet loads from a CDN the first time the Medical Network page opens. Check internet access; the facility list still works. |
| Charts missing | Chart.js loads from a CDN on `/dashboard`. Check internet access; tables remain available. |
| Location unavailable | Grant browser location permission. Geolocation requires HTTPS or `localhost`. |
| "No telemetry" on `/responder` | No position has been posted. This is the correct empty state. |
| Port already in use | Stop the other process or set `NUTRISAFE_PORT` to a free port. |
| `Address already in use` after a crash | Stop the old listener by PID (for example `ss -ltnp \| grep 8000`, then `kill <pid>`), or set `NUTRISAFE_PORT` to a free port. Avoid `pkill -f uvicorn` — it can match the shell you are typing it in. |
| Changes do not appear | Hard-refresh once; CSS/JS are cached for an hour, fonts/images for a year. |
| Permission denied writing the database | The directory is not writable by the current user. Move the project to a writable location or set `NUTRISAFE_DB` to a writable path. |
| "No webhook received" on emergency alert | The configured `sms_webhook` URL returned non-2xx, timed out, or was unreachable. Check the webhook URL and network access. |

---

## 10. Security checklist

Before exposing the server beyond `localhost`:

- [ ] Set `NUTRISAFE_HOST=127.0.0.1` unless LAN access is intentional.
- [ ] Leave `NUTRISAFE_CORS_ORIGINS` empty (same-origin only), or set it to your
      exact origin(s) if the frontend really is served from elsewhere.
- [ ] Set `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE` to a small value.
- [ ] Put the app behind a reverse proxy with TLS and authentication.
- [ ] Keep `nutrisafe_master.db`, `.env` and backups private.
- [ ] Use a restricted Gemini key and rotate it if the database leaks.
- [ ] Do not commit the database, backups, `.env` or logs.
- [ ] Start from a fresh database with no personal contacts or reports.
- [ ] Remember that the SOS flow is a simulation; it does not contact anyone.

Public hosting, key management and proxy rules are covered in
[`DEPLOYMENT.md`](DEPLOYMENT.md). GitHub hosts the code, not the running server.

---

## 11. Related documents

- [`../README.md`](../README.md) — overview and features
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — components and request flows
- [`API.md`](API.md) — endpoint reference
- [`DEPLOYMENT.md`](DEPLOYMENT.md) — public hosting and key safety
- [`../REAL_DATA_AUDIT.md`](../REAL_DATA_AUDIT.md) — real-data audit
- [`../PERFORMANCE.md`](../PERFORMANCE.md) — measured performance
