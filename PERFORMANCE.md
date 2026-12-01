# NutriSafe AI — frontend performance pass

Date: 2026-12-01
Scope: delivery of the new (Canva-exported) landing page at `/`, plus the shared
`/dashboard` and `/responder` shells. Backend logic, database and endpoints are
unchanged.

## How these numbers were measured

- Local server: `python -m uvicorn nutrisafeee:app --host 127.0.0.1 --port 8011`
- Every byte count below is a real `curl` transfer against that server
  (`size_download`), not an estimate.
- CDN sizes were measured by downloading the exact URLs the old pages referenced.
- This device has no browser and no JavaScript engine, so **no paint or
  interaction timings were recorded**. The table reports bytes, requests and
  origins — the parts that can be measured exactly here — plus server TTFB.
- The one derived figure (transfer time at 12 Mbps) is marked as such.

## Landing page `/` — before vs after

| Metric | Before | After | Change |
|---|---|---|---|
| HTML transferred | 86,878 B | 16,795 B (gzip) | −80.7% |
| HTML on disk | 86,825 B | 72,830 B | −16.1% |
| Requests on a cold load | 11 (7 useful + 4 broken) | 4 | −7 |
| Third-party origins on first paint | 4 | 0 | −4 |
| Blocking JavaScript | 545,589 B (135,717 B gzip) | 0 B | removed |
| Blocking CSS | 11,754 B (3,497 B gzip) | 547 B | −95% |
| Hero image | 436,917 B (pexels.com) | 31,099 B (local) | −92.9% |
| Broken SDK requests | 4 × `/_sdk/*.js` → 404 | 0 | removed |
| Total bytes before first paint | 287,508 B | 78,758 B | −72.6% |

Requests on a cold load of `/`:

- Before: HTML, Google Fonts CSS, DM Sans, Manrope, Leaflet CSS, Leaflet JS,
  Lucide JS, 4 × `/_sdk` 404 = 11 requests, 4 of which could never succeed.
- After: HTML, `fonts.css`, DM Sans, Manrope = 4 requests. The Pexels photo is
  replaced by a local 31 KB copy, requested lazily only when the overview card
  is reached.
- Leaflet (147 KB JS + 11 KB CSS) is now fetched the first time the Medical
  Network page is opened, not before the first paint.

Derived (arithmetic only, measured bytes at a stated rate): at 12 Mbps the
blocking payload falls from ≈192 ms to ≈53 ms of transfer time, and the number
of sequential round trips a mobile browser needs falls from roughly 5 to 2.
Real-device timing should still be confirmed in Chrome DevTools on the phone.

Server response time was not the bottleneck before and is unchanged:
TTFB ≈ 11 ms before, ≈ 12 ms after (localhost).

## What changed

### `templates/index.html`

1. **Removed the Canva/platform runtime.**
   - 26,631 B `window["__codeletBootstrap__"]` JSON blob (font catalogue for the
     Canva editor, never read by this page).
   - Four `/_sdk/*.js` tags (telemetry, data, editing, resizing SDKs) that were
     not present on the server and returned 404 on every visit.
   - The page no longer contains any `canva-*` editor dependency in its load
     path; `canva-*` class names are only styling hooks and were left alone.
2. **Icons: Lucide CDN → inline SVG sprite.** The 398 KB Lucide UMD bundle
   (93 KB gzip) that scanned the DOM and built 48 icon nodes is replaced by an
   8,489 B sprite containing the 34 icons this page actually uses. Markup is now
   `<svg class="lucide"><use href="#lu-name"></use></svg>`, so icons paint with
   the HTML and need no JavaScript.
3. **Fonts: Google Fonts → self-hosted.** DM Sans and Manrope are the same
   woff2 files Google served, copied to `static/fonts/` and declared in
   `static/css/fonts.css` with `font-display: swap`. Two `<link rel="preload">`
   hints start the download immediately. Typography is byte-identical; the
   browser no longer resolves `fonts.googleapis.com` and `fonts.gstatic.com`
   before it can paint.
4. **Leaflet moved off the critical path.** Its CSS and JS are injected by a
   small `loadLeaflet()` helper the first time `showPage('network')` runs, and
   `initMap()` now resolves a promise. If the CDN is unreachable, the map panel
   shows a plain message and the facility list keeps working.
5. **Images.** The 437 KB Pexels JPEG is replaced by a 31 KB local copy at
   `static/img/meal-bowl.jpg` (the same photo, 400 px wide — the element renders
   at 78 px and 68 px). Both `<img>` tags keep `loading="lazy"`, gained explicit
   `width`/`height` to stop layout shift, and use `decoding="async"`.
6. **Small additions.** `theme-color` and a `description` meta tag; a
   `.lucide` base rule (24 px, `currentColor`, round caps) so the inline sprite
   behaves exactly like the icons Lucide generated before.

### `templates/dashboard.html`, `templates/responder.html`

- Google Fonts replaced with the self-hosted `fonts.css` + a preload of
  Plus Jakarta Sans.
- `preconnect` hints for `cdn.jsdelivr.net` and `unpkg.com` so the TLS handshake
  for Chart.js and Leaflet starts before the scripts are requested.
- Every `<script>` is now `defer`, so the HTML paints while Chart.js (205 KB)
  and Leaflet (147 KB) download. Execution order is unchanged.

### `static/js/api.js`

- Identical GET requests that are already in flight now share one promise. The
  entry is deleted as soon as it settles, so refreshes after a scan, dispatch or
  settings change still read fresh state. This removes duplicate `/api/state`
  calls when two actions overlap.

### `nutrisafeee.py`

- `SelectiveGZip` middleware: HTML/CSS/JS/JSON are gzipped (level 6, >1 KB);
  `.woff2`, `.jpg`, `.png`, `.webp`, `.gif`, `.ico`, `.gz`, `.zip`, `.mp4` are
  streamed untouched so already-compressed files are not re-compressed.
- `cache_static_assets` middleware: fonts/images/SVG get
  `Cache-Control: public, max-age=31536000, immutable`; CSS/JS get
  `max-age=3600`. Repeat visits revalidate nothing for a year on immutable files.
- No route, response shape, database table or endpoint changed. `MASTER_UI_HTML`
  is untouched, so `/classic` is still the exact rollback UI.

## Verification performed

- `python -m unittest discover -s tests` → 21 tests OK (1 optional live test
  skipped without `NUTRISAFE_BASE_URL`).
- `NUTRISAFE_BASE_URL=http://127.0.0.1:8011` → 21 tests OK, including the live
  page/state check.
- `/`, `/dashboard`, `/responder`, `/classic`, `/api/state` and every referenced
  static asset return 200 with the expected content type.
- Inline sprite parsed as XML: 34 symbols, 34 `<use>` references, no missing or
  unused ids, no duplicate element ids in the document.
- The inline landing script passes a string/comment-aware bracket-balance check.
- Database file hash before and after this work is identical
  (`16dd2560…c903ae`); nothing in this pass writes to it.

## Still network-dependent (by design)

- Leaflet CSS/JS and OpenStreetMap tiles (Medical Network page only).
- Chart.js on `/dashboard` (deferred, not removed).
- Live facility lookup (Overpass/Nominatim) and Gemini when a key is configured.

## Rollback

`backups/frontend_before_perf/` holds byte-exact copies of `nutrisafeee.py`,
`templates/` and `static/` from before this pass, with `SHA256SUMS`.
`/classic` continues to serve the original single-page UI.

---

## Addendum — real-data rebuild of `/` (later the same day)

The measurements above describe the Canva-exported landing page that shipped
first. That page was then replaced by a working dashboard bound to the real API,
because almost every value on it was fabricated. The visual system and the
performance work (inline sprite, local fonts, deferred scripts, no third-party
origins before first paint, lazy Leaflet) were carried over.

Measured against `http://127.0.0.1:8012` after the rebuild:

| Metric | Value |
|---|---|
| HTML on disk | 59,417 B |
| HTML transferred (gzip) | 14,142 B |
| `fonts.css` (gzip) | 547 B |
| `api.js` (gzip) | 1,734 B |
| `home.js` (gzip) | 11,210 B |
| DM Sans + Manrope woff2 | 36,980 B + 24,436 B |
| Requests on a cold load | 6 |
| Third-party origins on first paint | 0 |
| Blocking JavaScript | 0 B (both scripts `defer`) |
| Blocking CSS | 547 B |
| Hero image | none (inline SVG) |
| Total bytes before first paint | 89,049 B |
| Change vs 287,508 B baseline | −69.0% |

TTFB for `/` measured at ≈23 ms on the first request (localhost). Leaflet is
still loaded only when the Medical Network page opens, and the map tiles remain
the only third-party requests the page can make.

Verification after the rebuild: 27 unit tests OK (including the live smoke test
with `NUTRISAFE_BASE_URL`), `/`, `/dashboard`, `/responder`, `/classic` and the
referenced assets return 200, the new page contains no fabricated hospital names
or sample metrics, and the database was left with no contacts, meals, reports or
telemetry rows.
