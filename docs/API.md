# API reference

Base URL for local development: `http://localhost:8000`

The API is same-origin and unauthenticated. All request and response bodies are
JSON unless noted. Upload endpoints use `multipart/form-data`.

> **Not a medical device.** Analysis endpoints return AI output for education
> only. The emergency endpoints record a local simulation; nothing is sent to
> emergency services.

---

## Error format

FastAPI uses two error shapes:

**Application errors** raised with `HTTPException`:

```json
{
  "detail": {
    "code": "ai_unavailable",
    "message": "Real food analysis is unavailable because ..."
  }
}
```

**AI provider errors** are normalised by the central handler and always carry
the same five fields:

```json
{
  "detail": {
    "code": "quota_exceeded",
    "message": "The provider rate limit or quota was reached. Wait before retrying - nothing was analysed or saved. The provider says to retry in 18h52m38.",
    "provider": "gemini",
    "model": "gemini-3.8-flash",
    "retryable": true
  }
}
```

`code` is stable and safe to branch on; `retryable` tells the UI whether to
offer a **Retry** button. API keys never appear in `message`.

| `code` | HTTP | Meaning |
|---|---|---|
| `ai_unavailable` | `503` | No provider package or no key configured |
| `provider_no_vision` | `503` | Selected provider cannot read images/PDFs |
| `invalid_api_key` | `401` | The provider rejected the key |
| `model_unavailable` | `404` | The configured model does not exist for this key; never substituted |
| `quota_exceeded` | `429` | Provider rate limit or daily quota (includes the reset hint) |
| `rate_limited` | `429` | Per-IP limit on this server |
| `upstream_unavailable` | `502` | Provider 5xx / overload; retryable |
| `ai_timeout` | `504` | Deadline or network timeout; retryable |
| `ai_network` | `502` | Network failure reaching the provider; retryable |
| `content_blocked` | `422` | Provider safety filter refused the content |
| `ai_invalid_response` / `ai_empty_response` | `502` | Model output was not usable JSON; discarded, nothing saved |
| `ai_incomplete` | `502` | JSON parsed but a required key was missing |
| `invalid_file` | `400` | Type, size or magic-byte check failed |
| `food_not_identified` / `no_readable_results` | `422` | Model honestly reported nothing to analyse; nothing saved |

Some endpoints use a plain string for `detail` (for example telemetry
validation). Clients should accept either.

**Request-validation errors** (missing or malformed query/form/body fields) use
the standard FastAPI `422` shape:

```json
{
  "detail": [
    {
      "type": "missing",
      "loc": ["query", "lat"],
      "msg": "Field required",
      "input": null
    }
  ]
}
```

| Status | Meaning in this API |
|---|---|
| `200` | Success |
| `400` | Invalid input that passed schema validation (file type, SOS inputs, telemetry range) |
| `401` | Provider rejected the API key |
| `404` | No telemetry row exists, or the configured model is unavailable |
| `422` | Missing/malformed required parameter, or an honest "nothing to analyse" |
| `429` | AI provider quota, or this server's per-IP rate limit |
| `500` | Database or template failure |
| `502` | Provider failed, returned unusable JSON, or the payload was incomplete |
| `503` | AI is unavailable (no package, no key, or provider cannot read uploads) |
| `504` | The analysis deadline expired |

---

## Pages

| Method | Path | Returns |
|---|---|---|
| `GET` | `/` | Real-data dashboard (`templates/index.html`) |
| `GET` | `/dashboard` | Alternate six-section dashboard (`templates/dashboard.html`) |
| `GET` | `/responder` | Read-only telemetry view (`templates/responder.html`) |
| `GET` | `/classic` | Legacy single-page interface, retained for rollback |
| `GET` | `/static/*` | CSS, JS, fonts and images |

Static assets are served with `Cache-Control: public, max-age=3600`; fonts and
images use `max-age=31536000, immutable`. Text responses are gzip-compressed
when the client sends `Accept-Encoding: gzip`.

---

## `GET /health`

Lightweight liveness probe for hosting platforms and uptime checkers.

```bash
curl -s http://localhost:8000/health
```

```json
{
  "ok": true,
  "service": "nutrisafe-ai",
  "ai_available": true,
  "provider": "gemini",
  "model": "gemini-3.8-flash",
  "database": "ok"
}
```

`ai_available` is `true` only when the provider package is installed and a
plausible key is configured. The probe never calls the provider.
`provider` and `model` are the effective values from `NUTRISAFE_AI_PROVIDER`
and `GEMINI_MODEL` (or their DeepSeek equivalents); `database` is `ok` or
`error`.

---

## `GET /api/state`

Returns the complete read model used by both dashboards.

**Response `200`**

```json
{
  "has_api_key": false,
  "genai_installed": false,
  "ai_available": false,
  "ai_reason": "The google-genai package is not installed on this server, so real AI analysis is unavailable. No sample results are generated.",
  "ai": {
    "provider": "gemini",
    "model": "gemini-3.8-flash",
    "api_mode": "generate_content",
    "package_installed": true,
    "key_configured": false,
    "vision_supported": true,
    "timeout_seconds": 45,
    "max_attempts": 3,
    "budget_seconds": 70,
    "available": false
  },
  "provider": "gemini",
  "model": "gemini-3.8-flash",
  "demo_mode": true,
  "server_time": "2026-12-01T12:00:00",
  "sms_webhook": "",
  "auto_open_wa": true,
  "meals": [
    {
      "timestamp": "2026-12-01 11:30",
      "dish_name": "Dal tadka with roti",
      "portion_grams": 240,
      "calories": 325,
      "protein_g": 15.4,
      "carbs_g": 41.2,
      "fat_g": 8.6,
      "iron_mg": 5.2,
      "fiber_g": 8.1,
      "organ_synergy": "Supports haemoglobin synthesis",
      "clinical_summary": "Scan complete..."
    }
  ],
  "reports": [
    {
      "id": 1,
      "report_date": "2026-11-30",
      "metrics": [
        {
          "name": "Haemoglobin",
          "value": 13.2,
          "unit": "g/dL",
          "status": "NORMAL",
          "ref_range": "12-16"
        }
      ],
      "ai_clinical_analysis": "Summary text...",
      "recommended_specialty": "General Physician",
      "pathology_code": "general",
      "recommended_foods": [
        {
          "biomarker_target": "Haemoglobin",
          "foods": "Spinach, lentils",
          "clinical_reason": "Iron and folate..."
        }
      ]
    }
  ],
  "contacts": [
    {
      "slot": 1,
      "name": "Contact name",
      "relation": "Family",
      "phone": "+10000000000",
      "last_status": "Standby"
    }
  ],
  "ambulance": {
    "lat": 29.86,
    "lng": 77.89,
    "status": "Simulated dispatch to ...",
    "updated_at": "2026-12-01T12:00:00"
  }
}
```

Notes:

- `meals` is limited to the 20 most recent rows, newest first.
- `reports` is ordered by `report_date` then `id`, oldest first.
- `ambulance` is `null` when no telemetry row exists.
- `ai_available` is `true` only when the provider package is installed **and**
  a stored or environment key has a plausible key shape. Values containing
  spaces or unexpected characters are reported as invalid instead of being
  sent to Google.
- `ai` is the effective AI configuration (provider, model, API mode, timeouts,
  retry budget). `provider` and `model` are repeated at the top level for
  clients that only need those two.
- `demo_mode` is the inverse of `ai_available`. It means “AI analysis is
  refused”, not “sample data is shown”.
- `sms_webhook` is returned in clear text for the settings form. Treat it as a
  secret.

---

## `GET /api/ai-status`

Connection status for the active provider: configured model, API mode, key
state and, optionally, a live probe.

| Query | Type | Default | Notes |
|---|---|---|---|
| `probe` | boolean | `false` | `true` verifies the key **and** the configured model against the provider |

**Response `200`**

```json
{
  "ok": true,
  "configured": true,
  "ai": {
    "provider": "gemini",
    "model": "gemini-3.8-flash",
    "api_mode": "generate_content",
    "package_installed": true,
    "key_configured": true,
    "vision_supported": true,
    "timeout_seconds": 45,
    "max_attempts": 3,
    "budget_seconds": 70,
    "available": true
  },
  "provider": "gemini",
  "model": "gemini-3.8-flash",
  "probe": {
    "performed": true,
    "cached": false,
    "status": "ok",
    "available": true,
    "message": "Key accepted; 'gemini-3.8-flash' is available."
  }
}
```

`probe.status` is one of `skipped`, `ok`, `unconfigured` or `error`. A failed
probe includes `code` (for example `model_unavailable`, `invalid_api_key`,
`quota_exceeded`) and `hint`. Successful probes are cached for
`NUTRISAFE_AI_PROBE_TTL_SECONDS` (default 120 s); the probe itself uses the
provider's free metadata call, so it costs no generation quota.

Never returns the key. The dashboard's **Check connection** button calls this
with `probe=true`.

---

## `POST /api/scan-food`

Analyse a food photo with the configured provider and save the result.

**Request** — `multipart/form-data`

| Field | Type | Required | Notes |
|---|---|---|---|
| `image` | file | yes | JPEG, PNG, WebP, GIF, BMP or TIFF; maximum 1 GiB (streamed to disk, resized to a 1600 px JPEG before the AI call) |
| `api_key` | string | no | One-off key; falls back to the stored key, then `GEMINI_API_KEY` |

```bash
curl -X POST http://localhost:8000/api/scan-food \
  -F "image=@meal.jpg;type=image/jpeg"
```

**Response `200`** — the seven honest keys are required, then the aliases the
existing dashboard cards render:

```json
{
  "food_items": [
    { "name": "Salmon poke bowl", "portion_grams": 350.0 }
  ],
  "estimated_calories": 560,
  "macronutrients": {
    "protein_g": 28.0,
    "carbohydrates_g": 62.0,
    "fat_g": 18.0,
    "fiber_g": 6.5
  },
  "ingredients": ["white rice", "salmon", "avocado", "seaweed salad"],
  "nutritional_summary": "A rice bowl with salmon and vegetables providing protein, fibre and unsaturated fats.",
  "recommendations": ["Request dressing on the side to manage sodium."],
  "confidence": 0.85,

  "dish_name": "Salmon poke bowl",
  "portion_grams": 350.0,
  "calories": 560,
  "protein_g": 28.0,
  "carbs_g": 62.0,
  "fat_g": 18.0,
  "fiber_g": 6.5,
  "iron_mg": null,
  "organ_synergy": "Request dressing on the side to manage sodium.",
  "clinical_summary": "A rice bowl with salmon and vegetables ...",
  "demo": false,
  "saved": true,
  "notice": "Estimated from a photograph — not measured values.",
  "provider": "gemini",
  "model": "gemini-3.8-flash"
}
```

Every figure is an estimate. `iron_mg` is `null` because the honest schema has
no iron measurement — nothing is invented to fill the card. `dish_name` and
`portion_grams` are derived from `food_items` (concatenated names, summed
weights), so they can never disagree with the list.

**Errors**

| Status | `code` | Cause |
|---|---|---|
| `400` | `invalid_file` | Unsupported type, or the bytes do not match the declared type |
| `400` | `empty_file` | The uploaded file is empty |
| `400` | `file_too_large` | The image is larger than 1 GiB |
| `400` | `invalid_image` | The bytes are not a decodable image, or the format is unsupported |
| `400` | `image_too_large` | The image dimensions exceed the pixel ceiling |
| `422` | `invalid_request` | The multipart request was malformed or the `image` part was missing |
| `422` | `food_not_identified` | The model honestly could not identify the food; nothing saved |
| `507` | `out_of_memory` / `insufficient_storage` | The device could not process this file, or has too little free space |
| `401` | `invalid_api_key` | The provider rejected the key |
| `404` | `model_unavailable` | `GEMINI_MODEL` is not available to this key; no substitution |
| `429` | `quota_exceeded` / `rate_limited` | Provider quota, or this server's per-IP limit |
| `502` | `ai_incomplete` / `ai_invalid_response` / `ai_network` | Unusable model output; discarded, nothing saved |
| `502` | `upstream_unavailable` | Provider 5xx; retried automatically first |
| `503` | `ai_unavailable` / `provider_no_vision` | No package, no key, or a provider that cannot read images |
| `504` | `ai_timeout` | Deadline expired after every attempt |
| `500` | `db_error` | The result could not be saved |

`503` example:

```json
{
  "detail": {
    "code": "ai_unavailable",
    "message": "Real food analysis is unavailable because no valid Gemini API key is configured. Add a Gemini API key in Settings and try again. No sample or placeholder nutrition values are generated.",
    "ai_available": false,
    "genai_installed": true,
    "has_api_key": false,
    "retryable": false
  }
}
```

Validation order is deliberate: AI availability → upload type/size (streamed to
disk, stopped early if over the limit) → magic bytes → image decode/resize →
provider call. Nothing is written to the database unless a complete, valid
result is produced.

---

## `POST /api/analyze-lab`

Extract biomarkers from a lab report with the configured provider and save the
result.

**Request** — `multipart/form-data`

| Field | Type | Required | Notes |
|---|---|---|---|
| `report_file` | file | yes | JPEG, PNG, WebP, GIF, BMP or TIFF (max 1 GiB) or PDF (max 1 GiB) |
| `report_date` | string | yes | Stored as supplied, e.g. `2026-11-30` |
| `api_key` | string | no | One-off key; falls back to the stored key, then `GEMINI_API_KEY` |

```bash
curl -X POST http://localhost:8000/api/analyze-lab \
  -F "report_file=@report.pdf;type=application/pdf" \
  -F "report_date=2026-11-30"
```

**Response `200`**

```json
{
  "metrics": [
    {
      "name": "Haemoglobin",
      "value": "11.2",
      "unit": "g/dL",
      "ref_range": "13.0-17.0",
      "status": "LOW",
      "out_of_range": true
    },
    {
      "name": "Platelets",
      "value": "185",
      "unit": "10^3/uL",
      "ref_range": "150-450",
      "status": "NORMAL",
      "out_of_range": false
    }
  ],
  "pathology_code": "BLOOD",
  "recommended_specialty": "General Medicine",
  "ai_clinical_analysis": "Haemoglobin sits below the printed range ...",
  "report_summary": "Complete blood count with liver and glucose markers.",
  "recommended_foods": [
    {
      "biomarker_target": "Haemoglobin",
      "foods": "spinach, lentils",
      "clinical_reason": "Iron-rich foods support haemoglobin formation."
    }
  ],
  "confidence": 0.91,

  "notice": "1 of 2 value(s) fall outside the printed reference range. Values are reproduced exactly as reported; this is not a diagnosis.",
  "demo": false,
  "saved": true,
  "provider": "gemini",
  "model": "gemini-3.8-flash"
}
```

- `value` is always a **string** holding the printed value; it is never
  recomputed, reformatted or rounded.
- `out_of_range` is derived from `status` (`HIGH`, `LOW`, `BORDERLINE`), so the
  flag can never contradict the badge the user sees.
- `ai_clinical_analysis` and `report_summary` pass through `scrub_pii()`:
  patient names, dates of birth, record numbers, e-mails and phone numbers are
  removed before storage.
- The response explains values in plain language and never diagnoses.

**Errors**

| Status | `code` | Cause |
|---|---|---|
| `400` | `invalid_file` | Unsupported type, or the bytes do not match the declared type |
| `400` | `empty_file` | The uploaded file is empty |
| `400` | `file_too_large` | The file exceeds the 1 GiB acceptance limit |
| `400` | `invalid_image` | The bytes are not a decodable image, or the format is unsupported |
| `400` | `image_too_large` | The image dimensions exceed the pixel ceiling |
| `400` | `pdf_encrypted` | The PDF is password-protected |
| `422` | `pdf_no_text` | The PDF has no text layer (scanned); OCR is not available |
| `507` | `insufficient_storage` | The server has too little free space for temporary files |
| `422` | `invalid_request` | The multipart request was malformed or a required field was missing |
| `422` | `no_readable_results` | The model found nothing readable; nothing saved |
| `401` | `invalid_api_key` | The provider rejected the key |
| `404` | `model_unavailable` | `GEMINI_MODEL` is not available to this key; no substitution |
| `429` | `quota_exceeded` / `rate_limited` | Provider quota, or this server's per-IP limit |
| `502` | `ai_incomplete` / `ai_invalid_response` / `ai_network` | Unusable model output; discarded, nothing saved |
| `502` | `upstream_unavailable` | Provider 5xx; retried automatically first |
| `503` | `ai_unavailable` / `provider_no_vision` | No package, no key, or a provider that cannot read PDFs |
| `504` | `ai_timeout` | Deadline expired after every attempt |
| `500` | `db_error` | The result could not be saved |

The most recent report also supplies `required_specialty` and `pathology_code`
to `/api/nearby-medical`, and is used as context for the next food analysis.

Validation order is the same as the food endpoint: AI availability →
type/size (streamed to disk) → magic bytes → image resize or PDF text
extraction → provider call. A PDF is never sent as a document; only its
extracted text reaches the provider.

---

## Upload processing and limits

Both AI endpoints share the same upload pipeline:

1. The multipart part is read in 1 MiB chunks and written straight to a
   per-request temporary directory. The whole file is never buffered in RAM.
2. The declared type must be allowed, and the first bytes must match a real
   JPEG, PNG, WebP, GIF, BMP, TIFF or PDF signature. A mislabelled file is
   rejected with `invalid_file`.
3. The 1 GiB acceptance limit is enforced while streaming; reading stops as
   soon as it is crossed. Free disk space is checked before writing
   (`507 insufficient_storage`).
4. Images are decoded with Pillow, EXIF orientation is applied, the longest
   edge is resized to 1600 px and the result is re-encoded as JPEG at quality
   0.85 (at most 8 MB). Images above the pixel ceiling are rejected with
   `image_too_large` before decoding.
5. PDFs are read page by page with pypdf. Page count, elapsed time, extracted
   characters and AI-context characters each have independent limits; text is
   truncated with an explicit marker when a limit is reached.
6. The temporary directory is removed after success, failure, timeout or
   cancellation. A client that aborts the request stops the upload; a provider
   call that was already dispatched may finish in the background.

Configurable through environment variables (see `.env.example`):
`NUTRISAFE_UPLOAD_TMP_DIR`, `NUTRISAFE_UPLOAD_MIN_FREE_BYTES`,
`NUTRISAFE_IMAGE_MAX_EDGE`, `NUTRISAFE_IMAGE_JPEG_QUALITY`,
`NUTRISAFE_IMAGE_MAX_PIXELS`, `NUTRISAFE_IMAGE_MAX_AI_BYTES`,
`NUTRISAFE_PDF_MAX_PAGES`, `NUTRISAFE_PDF_MAX_SECONDS`,
`NUTRISAFE_PDF_MAX_TEXT_CHARS` and `NUTRISAFE_PDF_MAX_AI_CHARS`.

**Unsupported:** HEIC/HEIF (no `pillow-heif`), scanned PDFs without a text
layer (no OCR), and PDFs that cannot be decrypted with an empty password.

---

## `GET /api/nearby-medical`

Find real hospitals, clinics and pharmacies near a coordinate using
OpenStreetMap.

**Query parameters**

| Name | Type | Required | Notes |
|---|---|---|---|
| `lat` | float | yes | Latitude |
| `lng` | float | yes | Longitude |

```bash
curl "http://localhost:8000/api/nearby-medical?lat=29.8543&lng=77.8880"
```

**Response `200` — live result**

```json
{
  "source": "overpass",
  "source_label": "OpenStreetMap Overpass",
  "cached": false,
  "radius_km": 3.0,
  "fetched_at": "2026-12-01T12:00:00",
  "required_specialty": "General Physician",
  "pathology_code": "general",
  "top_3_matches": [
    {
      "name": "District Hospital",
      "facility_type": "HOSPITAL",
      "phone": "",
      "lat": 29.86,
      "lng": 77.89,
      "distance_km": 1.2,
      "address": "",
      "osm_url": "https://www.openstreetmap.org/node/123",
      "maps_url": "https://www.google.com/maps?q=29.86,77.89"
    }
  ],
  "total_found": 7
}
```

**Response `200` — services unavailable**

```json
{
  "source": "unavailable",
  "source_label": "Unavailable",
  "cached": false,
  "radius_km": 3.0,
  "fetched_at": "2026-12-01T12:00:00",
  "required_specialty": "General Physician",
  "pathology_code": "general",
  "top_3_matches": [],
  "total_found": 0,
  "error": "OpenStreetMap lookup failed (RuntimeError).",
  "hint": "Check your internet connection, then retry. No placeholder facilities are shown."
}
```

Notes:

- `source` is `overpass`, `nominatim` or `unavailable`.
- `top_3_matches` contains at most three facilities, sorted by distance.
- Successful payloads are cached in memory for 5 minutes per rounded
  coordinate; failures for 60 seconds. A cache hit sets `cached: true`.
- This endpoint never returns invented facilities.

---

## `POST /api/emergency-dispatch`

Record a **genuine emergency alert** locally and notify contacts via webhook if one
is configured. The client must supply a real device location **and** a facility
selected from the live OpenStreetMap lookup. No third-party emergency service is
contacted directly by NutriSafe; only the configured `sms_webhook` (if any) is
POSTed.

**Request** — `application/json`

| Field | Type | Required | Notes |
|---|---|---|---|
| `user_lat` | number | yes | Real device latitude |
| `user_lng` | number | yes | Real device longitude |
| `hosp_lat` | number | yes | Selected facility latitude |
| `hosp_lng` | number | yes | Selected facility longitude |
| `hosp_name` | string | yes | Selected facility name (truncated to 160 chars) |
| `reason` | string | no | Defaults to `EMERGENCY ALERT` (truncated to 160 chars) |

```bash
curl -X POST http://localhost:8000/api/emergency-dispatch \
  -H "Content-Type: application/json" \
  -d '{
    "user_lat": 29.8543,
    "user_lng": 77.8880,
    "hosp_lat": 29.86,
    "hosp_lng": 77.89,
    "hosp_name": "District Hospital",
    "reason": "Chest pain"
  }'
```

**Response `200`**

```json
{
  "ok": true,
  "simulated": false,
  "webhook_accepted": true,
  "delivery_confirmed": false,
  "message_text": "🚨 NUTRISAFE EMERGENCY ALERT (Chest pain)\nUser-reported location: https://www.google.com/maps?q=29.8543,77.888\nSelected facility (District Hospital): https://www.google.com/maps?q=29.86,77.89\nPlease respond immediately.",
  "dispatched": [
    {
      "slot": 1,
      "name": "Contact name",
      "phone": "+10000000000",
      "status": "Webhook accepted (14:22:10)"
    }
  ],
  "contacts_configured": 1,
  "status": "webhook_accepted",
  "notice": "Alert recorded — webhook accepted the notification for 1 contact(s). This means the webhook endpoint acknowledged the POST. It does NOT confirm the message reached the recipient's phone."
}
```

**Response when webhook is configured but fails**

```json
{
  "ok": true,
  "simulated": false,
  "webhook_accepted": false,
  "delivery_confirmed": false,
  "status": "webhook_failed",
  "notice": "Alert recorded — webhook notification failed for 1 contact(s): ..."
}
```

**Response when no webhook is configured**

```json
{
  "ok": true,
  "simulated": false,
  "webhook_accepted": false,
  "delivery_confirmed": false,
  "status": "alert_created",
  "notice": "Alert created — 1 contact status(es) updated locally. No SMS webhook is configured, so no external notification was attempted. Configure a webhook in Settings to enable notifications."
}
```

**Errors**

| Status | `code` | Cause |
|---|---|---|
| `400` | `location_required` | `user_lat`/`user_lng` missing or not numeric |
| `400` | `facility_required` | `hosp_lat`/`hosp_lng`/`hosp_name` missing or invalid |

Side effects: every contact's `last_status` is updated, and the single
`ambulance_telemetry` row is upserted with the facility position and the
delivery status (`webhook_accepted`, `webhook_failed`, or `alert_created`).

---

## `POST /api/cancel-emergency`

Reset contact statuses and the telemetry status to standby.

**Request** — no body.

**Response `200`**

```json
{ "ok": true }
```

Side effects: all contacts get `last_status = "Standby (Confirmed Safe)"`; if a
telemetry row exists, its status becomes `"Standby"`.

---

## `GET /api/ambulance-telemetry`

Read the single telemetry row displayed by `/responder`.

**Response `200`**

```json
{
  "simulated": true,
  "available": true,
  "lat": 29.86,
  "lng": 77.89,
  "status": "Simulated dispatch to District Hospital",
  "updated_at": "2026-12-01T12:00:00",
  "notice": "Positions come from POST /api/ambulance-telemetry. No real dispatch service is connected."
}
```

**Response `404`**

```json
{
  "detail": {
    "code": "no_telemetry",
    "message": "No responder telemetry has been received yet. This page only displays positions posted to POST /api/ambulance-telemetry; it never invents movement."
  }
}
```

---

## `POST /api/ambulance-telemetry`

Upsert the simulated responder position.

**Request** — `application/json`

| Field | Type | Required | Notes |
|---|---|---|---|
| `lat` | number | yes | −90 to 90 |
| `lng` | number | yes | −180 to 180 |
| `status` | string | no | Defaults to `In transit` (truncated to 120 chars) |

```bash
curl -X POST http://localhost:8000/api/ambulance-telemetry \
  -H "Content-Type: application/json" \
  -d '{"lat": 29.86, "lng": 77.89, "status": "In transit"}'
```

**Response `200`**

```json
{
  "ok": true,
  "simulated": true,
  "lat": 29.86,
  "lng": 77.89,
  "status": "In transit"
}
```

**Errors**

| Status | `detail` |
|---|---|
| `400` | `"lat and lng are required numbers."` |
| `400` | `"lat/lng out of range."` |

This endpoint is a simulation hook. It does not contact any dispatch service.

---

## `POST /api/save-settings`

Persist settings and emergency contacts.

**Request** — `application/json`

| Field | Type | Required | Notes |
|---|---|---|---|
| `gemini_key` | string | no | Ignored when blank, so an empty field never erases a stored key; use `/api/reset-api-key` to clear it |
| `sms_webhook` | string | no | Stored as supplied (trimmed) when the field is present |
| `auto_open_wa` | boolean | no | Stored as `1`/`0` |
| `contacts` | array | no | Upsert by `slot`; a slot with blank name **and** blank phone is deleted |

Contact object:

```json
{
  "slot": 1,
  "name": "Contact name",
  "relation": "Family",
  "phone": "+10000000000"
}
```

```bash
curl -X POST http://localhost:8000/api/save-settings \
  -H "Content-Type: application/json" \
  -d '{
    "gemini_key": "",
    "sms_webhook": "",
    "auto_open_wa": false,
    "contacts": [
      {"slot": 1, "name": "Contact name", "relation": "Family", "phone": "+10000000000"}
    ]
  }'
```

**Response `200`**

```json
{ "ok": true }
```

Notes:

- A non-blank `gemini_key` is cleaned up before validation: surrounding quotes,
  a copied `GEMINI_API_KEY=` prefix, and line breaks from a wrapped terminal
  paste are removed. Ordinary spaces are **not** removed.
- Values that still fail the shape check return `400 invalid_api_key` with a
  specific reason (too short, contains spaces, unexpected character) and are
  not saved.
- Saving does not prove the key works. The dashboard immediately calls
  `/api/verify-api-key`; use that endpoint to confirm Google accepts the key.
- Fields are limited to 80 characters (`name`, `relation`) and 40 characters
  (`phone`); extra contacts are ignored if `slot` is not an integer.
- `last_status` is preserved for existing contacts and defaults to `Standby`.
- There is no authentication; anyone who can reach the server can change these
  values.

---

## `POST /api/reset-api-key`

Clear the Gemini API key stored in the local `config` table. This is the Reset
button in the Settings panel.

**Request** — no body.

```bash
curl -X POST http://localhost:8000/api/reset-api-key
```

**Response `200`**

```json
{
  "ok": true,
  "reset": true,
  "env_key_still_active": false,
  "message": "Stored Gemini API key cleared."
}
```

Notes:

- Only the database copy is cleared. A `GEMINI_API_KEY` environment variable is
  owned by the server operator and is not modified.
- When an environment key is still active, `env_key_still_active` is `true` and
  the message explains how to disable AI completely.
- The dashboard's **Reset key** button calls this endpoint after confirmation.

---

## `POST /api/verify-api-key`

Ask Google whether a key actually works. This is the **Test key** button in the
Settings panel, and it also runs automatically after **Save key**.

The endpoint always returns HTTP `200`; inspect `valid` instead of the status
code.

**Request** — `application/json`, optional

| Field | Type | Required | Notes |
|---|---|---|---|
| `api_key` | string | no | Key to test. When omitted, the stored or environment key is used |

```bash
curl -X POST http://localhost:8000/api/verify-api-key \
  -H "Content-Type: application/json" \
  -d '{"api_key": ""}'
```

**Accepted**

```json
{
  "ok": true,
  "valid": true,
  "code": "valid",
  "message": "Google accepted this key. Live AI analysis is active."
}
```

**Malformed value** (no network call is made)

```json
{
  "ok": false,
  "valid": false,
  "code": "invalid_shape",
  "message": "That value cannot be a Gemini key: it contains spaces or line breaks; a Gemini key is one continuous string. Copy it again from Google AI Studio."
}
```

**Rejected by Google**

```json
{
  "ok": false,
  "valid": false,
  "code": "invalid_key",
  "message": "Google rejected this key (API_KEY_INVALID). Create a new key in Google AI Studio and paste it again."
}
```

Other codes: `no_key`, `ai_unavailable`, `permission_denied`, `verify_failed`.
The key is redacted from any error text before it is returned.

---

## Rate limiting

The two AI endpoints — `POST /api/scan-food` and `POST /api/analyze-lab` — are
rate-limited per client IP per minute. This protects the server-side Gemini key
when the app is exposed publicly.

| Setting | Default | Behaviour |
|---|---|---|
| `NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE` | `20` | Maximum requests per IP per minute; `0` disables the limit |

**Response `429`**

```json
{
  "detail": {
    "code": "rate_limited",
    "message": "Too many analysis requests from this address. The limit is 20 per minute. Try again in a minute."
  }
}
```

The counter is in memory and per process. When running behind a reverse proxy,
start Uvicorn with `--proxy-headers` and the correct forwarded-IP trust setting
so the limiter sees the real client address. See
[`DEPLOYMENT.md`](DEPLOYMENT.md).

## CORS and content types

- **Same-origin by default.** No CORS middleware is installed unless
  `NUTRISAFE_CORS_ORIGINS` is set to a comma-separated allow-list, so a page on
  another origin cannot call the API with the user's cookies.
- JSON endpoints accept `application/json`.
- Upload endpoints require `multipart/form-data`.
- The API does not require an `Authorization` header.

---

## Related documents

- [`SETUP.md`](SETUP.md) — installation and operation
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — request flows and data model
- [`DEPLOYMENT.md`](DEPLOYMENT.md) — public hosting and key safety
- [`../README.md`](../README.md) — project overview
