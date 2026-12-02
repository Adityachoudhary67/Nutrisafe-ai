# NutriSafe AI — real-data audit

Date: 2026-12-01
Scope: the whole frontend (`/`, `/dashboard`, `/responder`, `/classic`) and every
FastAPI endpoint it calls. Goal: remove fabricated values and connect each
component to the real local API, with loading, empty, success and error states.

Server used for testing: `python -m uvicorn nutrisafeee:app --host 127.0.0.1 --port 8012`
Database: `nutrisafe_master.db` (SQLite, unchanged schema).

> NutriSafe is not a medical device. The emergency flow is a local simulation:
> nothing is sent to anyone and no ambulance is dispatched.

---

## 1. What was fabricated, and what replaced it

| Where | Fabricated content | Action taken |
|---|---|---|
| `templates/index.html` (old `/`) | NYC hospitals (NYU Langone, Mount Sinai, NewYork-Presbyterian), sample meals, sample lab markers, fake charts, fake timeline, fake nutrition summary, “Example/Sample/Illustrative” cards | Page rebuilt as a working dashboard bound to `/api/state` and the other endpoints. Every card has a loading, empty, success and error state. |
| `POST /api/scan-food` | Hard-coded “Calibrated Homestyle Dal Tadka & Roti” with invented macros when Gemini was missing | Returns HTTP 503 `ai_unavailable` with a plain explanation. Nothing is saved or invented. |
| `POST /api/analyze-lab` | Hard-coded haemoglobin/liver/LDL/vitamin D values and a fake clinical summary when Gemini was missing | Returns HTTP 503 `ai_unavailable`. Nothing is saved or invented. |
| `init_db()` | Seeded 5 example contacts with placeholder phone numbers | No seeding on fresh databases. An untouched old seed set is removed once; edited contacts are kept. |
| `init_db()` | Seeded an ambulance position at 29.8690, 77.9030 (“Stationed at Civil Hospital”) | Removed with the same one-time cleanup. The responder page shows “No telemetry” until a position is posted. |
| `static/js/app.js` SOS | Hard-coded user position 29.8543, 77.8880 and no facility | Now requires the real device location and a facility selected from the live OpenStreetMap results. |
| `static/js/app.js` copy | “Demo mode … returns labelled sample data” | Replaced with `ai_available` / `ai_reason` wording. |
| `static/js/responder.js` | Map centred on Roorkee; repeated error toasts | Neutral world view; moves only to a stored position; quiet “No telemetry” state. |
| `templates/index.html` assets | Canva editor bootstrap, `/_sdk/*.js` 404s, Lucide runtime, Google Fonts | Removed earlier in the performance pass and kept removed. Fonts and sprite are local. |
| `MASTER_UI_HTML` (`/classic`) | The original demo with static example values | Kept as the rollback UI, now with a visible banner saying it is a legacy demo, not the supported dashboard, and may contain demo-only content. |

No database was deleted or recreated. The existing rows were left in place except
for the one-time removal of the untouched placeholder rows described above.

---

## 2. Feature-by-feature verification

Legend: **OK** = verified against the running server; **BLOCKED** = the code path
is correct but cannot produce real data without external credentials;
**NOT IMPLEMENTED** = no backend exists, so the UI does not pretend otherwise.

| Feature | Endpoint | Test performed | Result | Remaining requirement |
|---|---|---|---|---|
| Overview counters (meals, reports, contacts, average kcal) | `GET /api/state` | Empty DB, then added one contact and one dispatch | Real counts: `0/0/0`, average shows `—`; contact count became 1 | None |
| Recent meal card | `GET /api/state` (`meals`) | Empty DB | “No meals are saved yet” empty state | Real meal requires Gemini (BLOCKED) |
| Latest lab report card | `GET /api/state` (`reports`) | Empty DB | “No lab reports are saved yet” empty state | Real report requires Gemini (BLOCKED) |
| Nutrition totals / macro bars | computed from `/api/state` meals | Empty DB | Empty state; no illustrative bars | Real meals required (BLOCKED) |
| Activity timeline | derived from meals + reports | Empty DB | “No recorded activity yet” | Real records required |
| Food photo upload + analysis | `POST /api/scan-food` | PNG upload, no key; `text/plain` upload | `503 ai_unavailable`; `400` for wrong type; meal count unchanged | Install `google-genai` and save a key (BLOCKED) |
| Saved meal history | `GET /api/state` (`meals`) | Empty DB | Empty state; no sample rows | Same as above |
| Lab report upload + analysis | `POST /api/analyze-lab` | PNG upload, no key; `text/plain` upload | `503 ai_unavailable`; `400` for wrong type; report count unchanged | Install `google-genai` and save a key (BLOCKED) |
| Saved lab history | `GET /api/state` (`reports`) | Empty DB | Empty state | Same as above |
| Insights charts | derived from meals + reports | Empty DB | “No records yet” empty state | Real records required |
| Nearby facilities | `GET /api/nearby-medical?lat=&lng=` | Live lookup at 29.8543, 77.8880 | `source=nominatim`, 25 real facilities (Military Hospital 0.13 km, Sanjeevan Hospital 0.74 km, Brahma Hospital 0.90 km) | None; Overpass is tried first and Nominatim is the fallback |
| Facility search/filter | client-side over the real result list | Code review + rendered list | Filters only returned facilities; no defaults | Browser QA |
| Facility map | Leaflet from CDN, lazy | Code review; server assets 200 | Loads on demand; failure shows a message and keeps the list | Internet access for tiles |
| SOS alert | `POST /api/emergency-dispatch` | `{}` → 400; location only → 400; location + real facility → 200 | `simulated: false`, `webhook_accepted: false`, contacts updated, telemetry row written, notice says nothing was sent | Real messaging/dispatch is **NOT IMPLEMENTED** (by design) |
| Cancel / reset statuses | `POST /api/cancel-emergency` | After a dispatch | Contacts become `Standby (Confirmed Safe)` | None |
| Contacts list | `GET /api/state` (`contacts`) | Empty DB, then add/clear a slot | Empty state, then one real contact, then empty again | None |
| Contacts editor | `POST /api/save-settings` (`contacts`) | Upsert slot 1, then clear it | Row created and deleted; other slots untouched | None |
| AI status in Settings | `GET /api/state` | No package/key | `ai_available: false` with a plain reason; Analyse buttons disabled | Add package + key (BLOCKED) |
| SMS webhook / auto-open preference | `POST /api/save-settings` | Set webhook + false, read back, then restore | Persisted exactly; blank key does not erase a stored key | None |
| Responder telemetry | `GET /api/ambulance-telemetry` | No row; then `POST` a position; then read | `404` with an explanatory message; after POST returns the real position and status; map does not invent movement | A real responder feed is **NOT IMPLEMENTED** |
| Telemetry validation | `POST /api/ambulance-telemetry` | `lat=120` | `400` out of range | None |
| Invalid coordinates | `GET /api/nearby-medical` | `lat=abc` | `422` (FastAPI validation) | None |
| Classic rollback UI | `GET /classic` | Page fetch | `200`, legacy banner present, demo-only content labelled | None |
| Alternate dashboard | `GET /dashboard` | Page fetch + JS parse | `200`; controller updated to the new AI wording and real SOS inputs | Browser QA |
| Landing/dashboard assets | `/`, `/static/js/*`, `/static/css/*` | Asset fetch | All `200`; `/` has 0 inline scripts and 0 third-party origins | None |

---

## 3. Endpoint contract changes

| Endpoint | Before | Now |
|---|---|---|
| `GET /api/state` | `demo_mode`, `genai_installed` | Adds `ai_available` and `ai_reason`; `ambulance` is `null` when no row exists |
| `POST /api/scan-food` | Demo payload with `demo: true` when no key | `503 {code: "ai_unavailable", message, …}`; saves only a real Gemini result |
| `POST /api/analyze-lab` | Demo payload with `demo: true` when no key | `503 {code: "ai_unavailable", message, …}`; saves only a real Gemini result |
| `POST /api/emergency-dispatch` | Accepted no body, assumed Roorkee coordinates | Requires `user_lat`, `user_lng`, `hosp_lat`, `hosp_lng`, `hosp_name`; returns `contacts_configured` |
| `GET /api/ambulance-telemetry` | `404 "No telemetry row available."` | `404 {code: "no_telemetry", message}` |
| `POST /api/ambulance-telemetry` | `UPDATE … WHERE id=1` (silently did nothing with no row) | Upsert of the single row |
| `POST /api/save-settings` | `UPDATE contacts …` (only existing rows) | Upsert by slot; a slot with empty name and phone is deleted |

All other endpoints, the schema and the working behaviour were preserved.

---

## 4. Verification commands and evidence

```bash
B=http://127.0.0.1:8012

curl -s $B/api/state
# ai_available false, meals [], reports [], contacts [], ambulance null

curl -s -o /dev/null -w '%{http_code}\n' -F "image=@test.png;type=image/png" $B/api/scan-food
# 503

curl -s -o /dev/null -w '%{http_code}\n' \
  -F "report_file=@test.png;type=image/png" -F "report_date=2026-12-01" $B/api/analyze-lab
# 503

curl -s -o /dev/null -w '%{http_code}\n' $B/api/ambulance-telemetry
# 404 before any position is posted

curl -s -o /dev/null -w '%{http_code}\n' -H 'Content-Type: application/json' -d '{}' $B/api/emergency-dispatch
# 400 location_required

curl -s "$B/api/nearby-medical?lat=29.8543&lng=77.8880"
# source nominatim, 25 real facilities
```

Test suite:

```bash
python -m unittest discover -s tests -v
# 27 tests OK (1 optional live test skipped)

NUTRISAFE_BASE_URL=http://127.0.0.1:8012 python -m unittest discover -s tests -v
# 27 tests OK, including the live page/state check
```

After the smoke tests the database was left with **0 meals, 0 lab reports,
0 contacts, 0 telemetry rows**, and the config was restored (`gemini_key` empty,
`sms_webhook` empty, `auto_open_wa` true). The schema was not changed.

---

## 5. Not implemented (and not simulated)

- **Real emergency messaging or dispatch.** No WhatsApp/SMS/call is sent and no
  ambulance is dispatched. The UI says this on every screen involved.
- **Real responder feed.** `/responder` only displays a position posted to
  `POST /api/ambulance-telemetry`; it does not animate or invent movement.
- **Push notifications.** The bell button reports the current AI status; there is
  no notification service.
- **Global record search.** The header search filters the live facility list; it
  does not search meals or reports.
- **Authentication.** Anyone who can reach the server can use it.

## 6. Remaining requirements

1. To exercise real food/lab analysis: `python -m pip install "google-genai>=1.0.0"`
   and save a Gemini key in Settings. Until then the endpoints return `503` by design.
2. Visual QA in a real browser (desktop and phone): this environment has no browser
   or JavaScript engine, so layout and interaction were verified by parsing,
   selector checks and live HTTP tests only.
3. Optional clean-up, only with approval: `static/js/landing.js` is no longer loaded
   by any page and could be removed; `static/img/meal-bowl.jpg` is no longer used by
   `/`.
