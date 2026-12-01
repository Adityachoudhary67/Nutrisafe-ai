# Deployment

This document explains how to make NutriSafe AI reachable by other people, and
why **pushing the repository to GitHub is not enough** on its own.

> **Not a medical device.** Do not use a public deployment for real patient
> data, real emergency contacts, or clinical decisions.

---

## 1. GitHub hosts code, not the running app

GitHub stores and displays the repository. It does **not** run FastAPI, SQLite
or Uvicorn. A public GitHub repository gives other developers the source code;
it does not give visitors a working website.

To let other people use the app, you need a machine or hosting service that runs:

```bash
python -m uvicorn nutrisafeee:app --host 0.0.0.0 --port "$PORT"
```

and keeps the process running.

---

## 2. Never commit the Gemini key

The repository is public. A committed key is a leaked key: bots scan public
repositories continuously, and GitHub secret scanning may revoke it.

Keep the key in one of these places:

- the hosting provider's **environment variables** (recommended), or
- the local SQLite `config` table through the Settings panel (local installs).

Never put it in:

- `nutrisafeee.py`
- `README.md` or docs
- `static/js/*`
- `.env` committed to Git
- the SQLite database committed to Git

`.gitignore` already excludes `.env`, `*.db`, `*.sqlite*` and `backups/`.

If a key is ever exposed, revoke it in Google AI Studio and create a new one.

---

## 3. Before exposing the app

The current application has **no built-in authentication**. Anyone who can reach
the server can:

- read and change settings through `/api/save-settings`;
- read contacts returned by `/api/state`;
- write emergency-simulation rows;
- spend Gemini quota through the analysis endpoints.

For a public demo:

1. **Use a fresh database** with no personal contacts or reports.
2. **Keep the Gemini key in the environment**, not in a committed file.
3. **Set a tight AI rate limit** (the default is 20 requests per IP per minute).
4. **Restrict the admin and emergency routes** at a reverse proxy.
5. **Use HTTPS** and a real domain.
6. **Set `NUTRISAFE_CORS_ORIGINS`** to the exact origin instead of `*`.
7. **Do not upload real medical reports or personal data.**

For anything beyond a demo, add authentication before exposing the app. A
proxy-level login is the smallest safe step.

---

## 4. Environment variables for hosting

| Variable | Example | Notes |
|---|---|---|
| `GEMINI_API_KEY` | `AIza...` | Required for live AI; set it in the host's secret store |
| `NUTRISAFE_DB` | `/data/nutrisafe.db` | Point this at a persistent disk |
| `NUTRISAFE_HOST` | `0.0.0.0` | Most platforms require `0.0.0.0` |
| `NUTRISAFE_PORT` | `8000` | Many platforms provide `PORT`; the `Procfile` uses it |
| `NUTRISAFE_CORS_ORIGINS` | `https://your-domain.example` | Do not leave `*` on a public deployment |
| `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE` | `10` | Per client IP, per minute; `0` disables |

The included `Procfile` starts the app with proxy headers so rate limiting sees
the real client address behind a platform proxy:

```text
web: python -m uvicorn nutrisafeee:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips="*"
```

---

## 5. Option A — Render

1. Create a **Web Service** from the GitHub repository.
2. Runtime: **Python**.
3. Build command: `pip install -r requirements.txt`.
4. Start command: `python -m uvicorn nutrisafeee:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"`.
5. Add `GEMINI_API_KEY` under **Environment** (secret).
6. Add a **persistent disk** and set `NUTRISAFE_DB` to a path on it, for example
   `/var/data/nutrisafe.db`.
7. Set `NUTRISAFE_CORS_ORIGINS` to the Render URL.
8. Deploy.

Without a persistent disk, the SQLite database is lost on every deploy or
restart. The app will still start, but meals, reports and settings disappear.

## 6. Option B — Railway, Fly.io or a VPS

- **Railway:** create a project from the repository, set the same environment
  variables, and attach a volume for `NUTRISAFE_DB`.
- **Fly.io:** use a `Dockerfile` or a Python buildpack, attach a volume, and set
  the environment variables with `fly secrets set`.
- **VPS:** clone the repository, create a virtual environment, install
  `requirements.txt`, and run Uvicorn behind Nginx or Caddy with a systemd unit.

The application is a single process. Do not run multiple workers against the
same SQLite file without a plan for write contention. The in-memory AI rate
limit is also per process.

---

## 7. Reverse-proxy protection for a public demo

The following examples block the settings, contacts and emergency mutation
routes while leaving the read-only dashboard and the analysis endpoints
reachable.

### Caddy

```caddyfile
example.com {
    encode gzip

    @admin path /api/save-settings /api/emergency-dispatch /api/cancel-emergency /api/ambulance-telemetry
    respond @admin 403

    @legacy path /classic /dashboard /responder
    respond @legacy 403

    reverse_proxy 127.0.0.1:8000
}
```

### Nginx

```nginx
server {
    listen 443 ssl;
    server_name example.com;

    location ~ ^/api/(save-settings|emergency-dispatch|cancel-emergency|ambulance-telemetry)$ {
        return 403;
    }
    location ~ ^/(classic|dashboard|responder)$ {
        return 403;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Even with these rules, `/api/state` still returns whatever is in the database.
That is why a public demo must use a fresh database with no personal data.

---

## 8. Verify a deployment

```bash
BASE=https://your-domain.example

curl -s "$BASE/health" | python -m json.tool
curl -s "$BASE/api/state" | python -m json.tool | head -20
curl -s -o /dev/null -w "%{http_code}\n" "$BASE/"
curl -s -o /dev/null -w "%{http_code}\n" "$BASE/api/save-settings"   # expect 403 from the proxy

# Optional live AI check with a small real image
curl -s -X POST "$BASE/api/scan-food" \
  -F "image=@meal.jpg;type=image/jpeg" | python -m json.tool
```

`/api/state` should report `"ai_available": true` when the package and key are
present. If it reports `"genai_installed": false`, the host did not install
`google-genai`. If it reports `"has_api_key": false`, the key is missing or too
short. If an upload returns `API_KEY_INVALID`, replace the key.

---

## 9. Rotating a key

1. Create a new key in Google AI Studio.
2. Update the host's `GEMINI_API_KEY` secret.
3. Restart or redeploy the service.
4. Revoke the old key.
5. If the old key was committed, remove it from Git history as well as from the
   current files. Rewriting history is not enough on its own; rotate first.

---

## 10. Related documents

- [`SETUP.md`](SETUP.md) — local installation and operation
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — components and security boundaries
- [`API.md`](API.md) — endpoint reference, including `429 rate_limited`
- [`../README.md`](../README.md) — project overview
