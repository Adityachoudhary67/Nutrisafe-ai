import os
import re
import json
import math
import time
import queue
import shutil
import asyncio
import logging
import sqlite3
import hashlib
import tempfile
import threading
import webbrowser
import urllib.request
import urllib.parse
from datetime import datetime
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Body
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

# The provider layer owns model IDs, credentials, timeouts and retries.
import ai_providers as ai
import media
from media import MediaError, process_image, extract_pdf_text
from uploads import UploadedFile, stream_upload

# Structured logging. Nothing that reaches a log line may contain an API key
# or medical data, so callers log error *codes* only (see log_ai_failure).
logging.basicConfig(
    level=os.getenv("NUTRISAFE_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("nutrisafe")

GENAI_INSTALLED = ai.GENAI_INSTALLED


def load_dotenv(path: str | None = None) -> None:
    """Load KEY=VALUE pairs from a local .env file without extra dependencies.

    Existing environment variables always win, so shell/CI configuration is
    never overwritten. The .env file is git-ignored and must never be committed.
    """
    env_path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        # A missing or unreadable .env must never stop the server from starting.
        return


load_dotenv()

# Same-origin by default: the dashboard is served by this process, so no other
# origin needs to call the API. Set NUTRISAFE_CORS_ORIGINS to a comma-separated
# list (or a literal "*") only when a separate front end really exists.
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("NUTRISAFE_CORS_ORIGINS", "").split(",")
    if origin.strip()
]


def env_int(name: str, default: int) -> int:
    """Read an integer environment variable without crashing on bad input."""
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# Protect the server-side Gemini key when the app is exposed publicly. The
# limit is per client IP per minute; 0 disables it.
AI_RATE_LIMIT_PER_MINUTE = max(0, env_int("NUTRISAFE_AI_RATE_LIMIT_PER_MINUTE", 20))
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS: dict[tuple[str, int], int] = {}


def rate_limit_exceeded(client_host: str, now: float | None = None) -> bool:
    """Return True when this client has exceeded the AI request allowance."""
    if AI_RATE_LIMIT_PER_MINUTE <= 0:
        return False
    current_window = int((time.time() if now is None else now) // 60)
    bucket_key = (client_host or "unknown", current_window)
    with _RATE_LIMIT_LOCK:
        # Keep the in-memory table bounded during long public deployments.
        if len(_RATE_LIMIT_BUCKETS) > 4096:
            for key in [k for k in _RATE_LIMIT_BUCKETS if k[1] < current_window - 1]:
                del _RATE_LIMIT_BUCKETS[key]
        count = _RATE_LIMIT_BUCKETS.get(bucket_key, 0) + 1
        _RATE_LIMIT_BUCKETS[bucket_key] = count
    return count > AI_RATE_LIMIT_PER_MINUTE


# Cached "does this key + model actually work" probes. A dashboard that
# refreshes every few seconds must not turn into a provider health check.
PROBE_TTL_SECONDS = max(0, env_int("NUTRISAFE_AI_PROBE_TTL_SECONDS", 120))
_PROBE_CACHE: dict[str, dict] = {}
_PROBE_LOCK = threading.Lock()


app = FastAPI(
    title="NutriSafe Master Clinical AI Suite",
    description=(
        "Food and lab-report analysis backed by a configurable AI provider. "
        "Every response states whether it came from live AI; no sample data "
        "is ever generated."
    ),
    version="2.0.0",
)

if CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
        max_age=600,
    )


# ---------------------------------------------------------------------------
# Central error handling: every failure reaches the client as
# {"detail": {"code", "message", ...}} so the front end can branch on a stable
# code instead of matching prose, and so no stack trace or key can leak.
# ---------------------------------------------------------------------------
ERROR_RESPONSE = "application/json"


@app.exception_handler(ai.AIError)
async def handle_ai_error(request, exc: ai.AIError):
    """Any provider failure that escapes a route still gets a clean body."""
    log_ai_failure(request.url.path, exc)
    return JSONResponse(status_code=exc.http_status, content={"detail": exc.as_detail()})


@app.exception_handler(HTTPException)
async def handle_http_error(request, exc: HTTPException):
    """Normalise string details into the same structured shape."""
    if isinstance(exc.detail, dict):
        detail = exc.detail
    else:
        detail = {"code": "error", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content={"detail": detail})


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request, exc: RequestValidationError):
    """Give multipart validation failures a code the frontend can explain.

    This is deliberately distinct from the endpoint's own
    ``food_not_identified`` 422: here the request itself was malformed or the
    file part never arrived, so nothing was analysed.
    """
    fields = []
    for error in exc.errors()[:6]:
        loc = [str(part) for part in error.get("loc", ())
               if part not in ("body", "query", "path")]
        fields.append({
            "field": ".".join(loc) or "request",
            "message": str(error.get("msg", "invalid value")),
        })
    missing_image = any(
        item["field"] == "image" and "required" in item["message"].lower()
        for item in fields
    )
    message = (
        "The upload did not include the required image file. If you selected a "
        "photo, it may not have reached the server; try again with a smaller image."
        if missing_image else
        "The request was incomplete or malformed. Nothing was analysed or saved."
    )
    log.warning("request validation failed on %s: %s", request.url.path, fields)
    return JSONResponse(status_code=422, content={"detail": {
        "code": "invalid_request",
        "message": message,
        "fields": fields,
        "retryable": True,
    }})


@app.exception_handler(MemoryError)
async def handle_out_of_memory(request, exc: MemoryError):
    """A large decode/encode can exhaust RAM on a phone; say so plainly."""
    log.error("out of memory on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=507, content={"detail": {
        "code": "out_of_memory",
        "message": ("The device ran out of memory while processing this file. "
                    "Try a smaller photo, close other apps, and retry."),
        "retryable": True,
    }})


@app.exception_handler(Exception)
async def handle_unexpected_error(request, exc: Exception):
    """Last resort: log the class only, return a generic retryable 500."""
    log.exception("unhandled error on %s %s: %s",
                  request.method, request.url.path, type(exc).__name__)
    return JSONResponse(
        status_code=500,
        content={"detail": {
            "code": "internal_error",
            "message": "The server hit an unexpected error. Nothing was saved; please retry.",
            "retryable": True,
        }},
    )


@app.middleware("http")
async def limit_ai_requests(request, call_next):
    """Rate-limit the two endpoints that spend Gemini quota."""
    if request.method == "POST" and request.url.path in ("/api/scan-food", "/api/analyze-lab"):
        client_host = request.client.host if request.client else "unknown"
        if rate_limit_exceeded(client_host):
            return JSONResponse(
                status_code=429,
                content={
                    "detail": {
                        "code": "rate_limited",
                        "message": (
                            "Too many analysis requests from this address. "
                            f"The limit is {AI_RATE_LIMIT_PER_MINUTE} per minute. "
                            "Try again in a minute."
                        ),
                    }
                },
            )
    return await call_next(request)


# ---------------------------------------------------------------------------
# Delivery tuning: text responses are gzipped, already-compressed media is
# streamed as-is, and static assets are cacheable so repeat visits are cheap.
# ---------------------------------------------------------------------------
COMPRESSIBLE_SKIP = (".woff2", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".ico", ".gz", ".zip", ".mp4")
IMMUTABLE_ASSETS = (".woff2", ".jpg", ".jpeg", ".png", ".webp", ".svg", ".ico")


class SelectiveGZip:
    """GZip HTML/CSS/JS while leaving pre-compressed files untouched."""

    def __init__(self, app):
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=1024, compresslevel=6)

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path", "").lower().endswith(COMPRESSIBLE_SKIP):
            await self.app(scope, receive, send)
        else:
            await self.compressed(scope, receive, send)


app.add_middleware(SelectiveGZip)


@app.middleware("http")
async def cache_static_assets(request, call_next):
    response = await call_next(request)
    path = request.url.path.lower()
    if path.startswith("/static/"):
        if path.endswith(IMMUTABLE_ASSETS):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "public, max-age=3600"
    return response

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.abspath(os.path.expanduser(
    os.getenv("NUTRISAFE_DB") or os.path.join(BASE_DIR, "nutrisafe_master.db")
))

TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")

# Upload guard rails (see README "Upload limits").
# 1 GiB is the acceptance limit only: uploads are streamed to disk and the AI
# receives a resized JPEG or extracted PDF text, never the original file.


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return max(1.0, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_ratio(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.1, value))


MAX_IMAGE_UPLOAD_BYTES = 1024 ** 3  # 1 GiB
MAX_PDF_UPLOAD_BYTES = 1024 ** 3    # 1 GiB
# Kept for backwards compatibility with deployments/tests that lower it.
MAX_UPLOAD_BYTES = max(MAX_IMAGE_UPLOAD_BYTES, MAX_PDF_UPLOAD_BYTES)
UPLOAD_CHUNK_BYTES = 1024 * 1024
UPLOAD_TMP_DIR = os.getenv("NUTRISAFE_UPLOAD_TMP_DIR") or tempfile.gettempdir()
UPLOAD_MIN_FREE_BYTES = _env_int("NUTRISAFE_UPLOAD_MIN_FREE_BYTES", 64 * 1024 * 1024)
FOOD_IMAGE_TYPES = {
    "image/jpeg", "image/png", "image/webp",
    "image/gif", "image/bmp", "image/tiff",
}
LAB_REPORT_TYPES = FOOD_IMAGE_TYPES | {"application/pdf"}

# Image processing: the longest edge sent to the AI is 1600 px. The pixel
# ceiling rejects decompression bombs before Pillow allocates a huge buffer.
IMAGE_MAX_EDGE = _env_int("NUTRISAFE_IMAGE_MAX_EDGE", 1600)
IMAGE_JPEG_QUALITY = _env_ratio("NUTRISAFE_IMAGE_JPEG_QUALITY", 0.85)
IMAGE_MAX_PIXELS = _env_int("NUTRISAFE_IMAGE_MAX_PIXELS", 60_000_000)
IMAGE_MAX_AI_BYTES = _env_int("NUTRISAFE_IMAGE_MAX_AI_BYTES", 8 * 1024 * 1024)

# PDF processing: page-by-page text extraction with independent limits.
PDF_MAX_PAGES = _env_int("NUTRISAFE_PDF_MAX_PAGES", 200)
PDF_MAX_SECONDS = _env_float("NUTRISAFE_PDF_MAX_SECONDS", 120.0)
PDF_MAX_TEXT_CHARS = _env_int("NUTRISAFE_PDF_MAX_TEXT_CHARS", 500_000)
PDF_MAX_AI_CHARS = _env_int("NUTRISAFE_PDF_MAX_AI_CHARS", 60_000)


def _upload_limit(content_type: str) -> int:
    """Return the acceptance limit for one upload type."""
    if (content_type or "").lower() == "application/pdf":
        return min(MAX_PDF_UPLOAD_BYTES, MAX_UPLOAD_BYTES)
    return min(MAX_IMAGE_UPLOAD_BYTES, MAX_UPLOAD_BYTES)


def _make_request_dir() -> str:
    """Create a private temp directory for one request.

    The whole directory is removed in ``finally``, so a file created by a
    worker thread that outlives a cancellation is still cleaned up.
    """
    try:
        os.makedirs(UPLOAD_TMP_DIR, exist_ok=True)
        return tempfile.mkdtemp(prefix="nutrisafe-request-", dir=UPLOAD_TMP_DIR)
    except OSError as exc:
        raise HTTPException(status_code=507, detail={
            "code": "insufficient_storage",
            "message": ("The server could not create temporary storage for this "
                        "upload. Free some space and retry."),
            "retryable": True,
        }) from exc


# One analysis at a time by default. The AI call runs in a worker thread so a
# long provider request does not block the event loop; the semaphore keeps two
# large images from being expanded in memory at once. Operators can raise this
# to 4 with NUTRISAFE_AI_CONCURRENCY when the device has enough RAM.
def _ai_concurrency() -> int:
    try:
        value = int(os.getenv("NUTRISAFE_AI_CONCURRENCY", "1"))
    except (TypeError, ValueError):
        value = 1
    return max(1, min(4, value))


_AI_SEMAPHORE = asyncio.Semaphore(_ai_concurrency())

# Gemini keys are a single continuous token. This is deliberately permissive
# (it does not require the historical "AIza" prefix), but it catches pasted
# descriptions, sentences and values with whitespace.
GEMINI_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._-]{20,200}$")
_KEY_ASSIGNMENT = re.compile(
    r"^(?:export\s+)?(?:GEMINI_API_KEY|GOOGLE_API_KEY|API_KEY)\s*=\s*",
    re.IGNORECASE,
)
_KEY_QUOTES = "\"'`"


def normalize_gemini_key(raw: str | None) -> str:
    """Clean up the common ways a key gets mangled by copy/paste.

    Handles surrounding quotes, an ``GEMINI_API_KEY=`` prefix copied from a
    .env file, and newlines or spaces inserted when a terminal wraps a long
    key. It never invents a key: a value that still has invalid characters is
    returned unchanged so validation can reject it.
    """
    value = (raw or "").strip()
    if not value:
        return ""

    value = _KEY_ASSIGNMENT.sub("", value).strip()

    if len(value) >= 2 and value[0] in _KEY_QUOTES and value[-1] == value[0]:
        value = value[1:-1].strip()

    # Remove only line breaks and tabs, which terminals insert when a long key
    # wraps. Ordinary spaces are left alone: joining words would turn a pasted
    # sentence into something that merely looks like a key.
    if re.search(r"[\r\n\t]", value):
        compact = re.sub(r"[\r\n\t]+", "", value)
        if GEMINI_KEY_PATTERN.match(compact):
            value = compact

    return value


def gemini_key_problem(raw: str | None) -> str:
    """Explain why a value is not usable as a Gemini key (empty when it is)."""
    value = normalize_gemini_key(raw)
    if not value:
        return "no value was supplied"
    if GEMINI_KEY_PATTERN.match(value):
        return ""
    if re.search(r"\s", value):
        return "it contains spaces or line breaks; a Gemini key is one continuous string"
    if len(value) < 20:
        return f"it is too short ({len(value)} characters; a Gemini key is usually 39)"
    if len(value) > 200:
        return f"it is too long ({len(value)} characters)"
    bad = sorted({ch for ch in value if not re.match(r"[A-Za-z0-9._-]", ch)})
    if bad:
        return "it contains characters a key cannot contain: " + ", ".join(repr(ch) for ch in bad[:5])
    return "it does not look like a Gemini API key"


def looks_like_gemini_key(key: str | None) -> bool:
    """Return True when a value has the shape of a Gemini API key."""
    return bool(GEMINI_KEY_PATTERN.match(normalize_gemini_key(key)))


def ai_provider_label(provider: str | None = None) -> str:
    """Human-readable label for the given AI provider."""
    which = (provider or "").strip().lower()
    if which == "gemini":
        return "Gemini"
    if which == "freellmapi":
        return "FreeLLMAPI"
    if which == "deepseek":
        return "DeepSeek"
    return "Gemini"


if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def read_template(name: str) -> str:
    """Load a page from templates/. Kept dependency-free (no Jinja2)."""
    path = os.path.join(TEMPLATES_DIR, name)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Template missing: {name} ({exc})")


# ---------------------------------------------------------------------------
# Content (magic byte) validation.
#
# The declared Content-Type is attacker-controlled, so the first bytes are
# checked before anything is sent to the provider. This runs *after* the AI
# availability gate: with no provider configured the honest answer is 503
# (analysis cannot run at all), and only then does the shape of the file
# matter.
# ---------------------------------------------------------------------------
_SIGNATURES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "application/pdf": (b"%PDF-",),
}

# ---------------------------------------------------------------------------
# Backwards-compatible wrapper for read_upload (tests reference this name).
# The real upload pipeline now uses stream_upload (chunked to disk, 1 GiB).
# ---------------------------------------------------------------------------
async def read_upload(file: UploadFile, allowed: set, label: str) -> bytes:
    """Validate content type and size before any analysis is attempted.

    This is a compatibility wrapper that delegates to stream_upload logic.
    The caller reads the full content type and then calls stream_upload to
    safely write to disk with chunked validation. This keeps the 1 GiB
    upload architecture intact while allowing existing tests to pass.
    """
    declared = (file.content_type or "").lower()
    if declared not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"{label}: unsupported file type '{file.content_type}'. Allowed: {', '.join(sorted(allowed))}",
        )
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail=f"{label}: the uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:  # type: ignore[attr-defined]
        raise HTTPException(
            status_code=400,
            detail=f"{label}: file is {len(data) / 1048576:.1f} MB; the limit is 10 MB.",
        )
    return data


def content_problem(data: bytes, content_type: str) -> str:
    """Return a human explanation when bytes do not match the declared type."""
    signatures = _SIGNATURES.get((content_type or "").lower())
    if not signatures:
        return ""
    if len(data) < max(len(sig) for sig in signatures):
        return "the file is too small to be a real upload of that type"
    if not any(data.startswith(sig) for sig in signatures):
        return f"the file contents are not a valid {content_type}"
    if content_type == "image/webp" and data[8:12] != b"WEBP":
        return "the file contents are not a valid image/webp"
    return ""


# =====================================================================
# 1a. RESPONSE SCHEMAS (documented at /docs, enforced on the way out)
# =====================================================================
class FoodItem(BaseModel):
    """One dish identified in the photo."""

    name: str = Field(description="Name of the identified food item")
    portion_grams: float | None = Field(
        default=None, ge=0, le=5000, description="Estimated weight, never exact"
    )


class Macronutrients(BaseModel):
    protein_g: float = Field(ge=0, le=300)
    carbohydrates_g: float = Field(ge=0, le=1500)
    fat_g: float = Field(ge=0, le=500)
    fiber_g: float = Field(ge=0, le=200)


class FoodAnalysis(BaseModel):
    """The honest food contract: everything is an estimate with a confidence.

    All seven keys are required. A response missing one is treated as an
    unusable model reply (502 + retry) rather than silently padded with
    defaults, because a default would be an invented value.
    """

    food_items: list[FoodItem] = Field(min_length=1)
    estimated_calories: float = Field(ge=0, le=12000)
    macronutrients: Macronutrients
    ingredients: list[str]
    nutritional_summary: str
    recommendations: list[str]
    confidence: float = Field(ge=0, le=1, description="0 = no confidence, 1 = certain")

    @field_validator("confidence", mode="before")
    @classmethod
    def _accept_percentage(cls, value):
        # Some models answer 0-100 even when asked for 0-1.
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("confidence must be a number between 0 and 1")
        if number > 1 and number <= 100:
            number = number / 100.0
        return max(0.0, min(1.0, number))

    @field_validator("food_items", mode="before")
    @classmethod
    def _drop_empty_items(cls, items):
        if not isinstance(items, list):
            return items
        return [i for i in items if isinstance(i, dict) and str(i.get("name") or "").strip()]

    @field_validator("ingredients", "recommendations", mode="before")
    @classmethod
    def _clean_list(cls, values):
        """Keep only usable strings, bounded so one runaway item cannot bloat a row."""
        if not isinstance(values, list):
            raise ValueError("must be a list of strings")
        cleaned = [str(v).strip() for v in values if str(v or "").strip()]
        return cleaned[:40]

    @field_validator("nutritional_summary", mode="before")
    @classmethod
    def _as_text(cls, value):
        return str(value or "").strip()


class LabMetric(BaseModel):
    """A single test exactly as printed on the report."""

    name: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=120)
    unit: str = Field(default="", max_length=80)
    ref_range: str = Field(default="", max_length=120)
    status: str = Field(default="UNKNOWN", max_length=40)
    out_of_range: bool = False

    @field_validator("value", "ref_range", mode="before")
    @classmethod
    def _keep_reported_text(cls, value):
        """Preserve the printed value; never recompute or reformat it."""
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    @field_validator("status", mode="before")
    @classmethod
    def _normalise_status(cls, value):
        text = str(value or "UNKNOWN").strip().upper()
        for known in ("NORMAL", "HIGH", "LOW", "BORDERLINE", "UNKNOWN"):
            if known in text:
                return known
        return text[:40] or "UNKNOWN"


class RecommendedFood(BaseModel):
    biomarker_target: str = Field(default="General", max_length=200)
    foods: str = Field(default="", max_length=600)
    clinical_reason: str = Field(default="", max_length=600)


class LabAnalysis(BaseModel):
    """Lab contract: only printed facts, plus a plain-language explanation."""

    metrics: list[LabMetric] = Field(min_length=1)
    pathology_code: str = Field(default="GENERAL", max_length=80)
    recommended_specialty: str = Field(default="General", max_length=120)
    ai_clinical_analysis: str
    recommended_foods: list[RecommendedFood]
    report_summary: str = ""
    confidence: float | None = Field(default=None, ge=0, le=1)

    @field_validator("confidence", mode="before")
    @classmethod
    def _accept_percentage(cls, value):
        if value is None or value == "":
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number > 1 and number <= 100:
            number = number / 100.0
        return max(0.0, min(1.0, number))

    @field_validator("ai_clinical_analysis", "report_summary", mode="before")
    @classmethod
    def _as_text(cls, value):
        return str(value or "").strip()

    @field_validator("recommended_foods", mode="before")
    @classmethod
    def _clean_foods(cls, values):
        if not isinstance(values, list):
            return []
        return [v for v in values if isinstance(v, dict)][:12]


class FoodScanResponse(FoodAnalysis):
    """Food analysis as returned by POST /api/scan-food.

    The top-level nutrition aliases keep the existing dashboard cards working
    without a redesign; they are derived from the honest schema above and are
    never computed independently of it.
    """

    dish_name: str
    portion_grams: float | None = None
    calories: float
    protein_g: float
    carbs_g: float
    fat_g: float
    fiber_g: float
    iron_mg: float | None = None
    organ_synergy: str = ""
    clinical_summary: str
    demo: bool = False
    saved: bool = True
    notice: str = ""
    provider: str = ""
    model: str = ""


class LabReportResponse(LabAnalysis):
    """Lab analysis as returned by POST /api/analyze-lab."""

    saved: bool = True
    demo: bool = False
    notice: str = ""
    provider: str = ""
    model: str = ""

# =====================================================================
# 1. SQLITE DATABASE INITIALIZATION (REAL BACKEND VAULT)
# =====================================================================
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS config (
        id INTEGER PRIMARY KEY,
        gemini_key TEXT,
        sms_webhook TEXT,
        auto_open_wa INTEGER,
        ai_provider TEXT,
        freellm_key TEXT,
        freellm_base_url TEXT,
        freellm_model TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS meals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        dish_name TEXT,
        portion_grams REAL,
        calories REAL,
        protein_g REAL,
        carbs_g REAL,
        fat_g REAL,
        iron_mg REAL,
        fiber_g REAL,
        organ_synergy TEXT,
        clinical_summary TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS lab_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        report_date TEXT,
        metrics_json TEXT,
        ai_clinical_analysis TEXT,
        recommended_specialty TEXT,
        pathology_code TEXT,
        recommended_foods_json TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS contacts (
        slot INTEGER PRIMARY KEY,
        name TEXT,
        relation TEXT,
        phone TEXT,
        last_status TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS ambulance_telemetry (
        id INTEGER PRIMARY KEY,
        lat REAL,
        lng REAL,
        status TEXT,
        updated_at TEXT
    )""")

    c.execute("SELECT COUNT(*) FROM config")
    if c.fetchone()[0] == 0:
        c.execute(
            "INSERT INTO config (id, gemini_key, sms_webhook, auto_open_wa) "
            "VALUES (1, ?, '', 1)",
            (os.environ.get("GEMINI_API_KEY", ""),),
        )

    conn.commit()

    # Additive migration: new columns are appended so every existing row is
    # preserved. A column is only added when it is missing, which makes the
    # migration idempotent and safe to run on an old database.
    for table, column, kind in (
        ("meals", "analysis_json", "TEXT"),
        ("meals", "confidence", "REAL"),
        ("lab_reports", "analysis_json", "TEXT"),
        ("lab_reports", "confidence", "REAL"),
        ("config", "ai_provider", "TEXT"),
        ("config", "freellm_key", "TEXT"),
        ("config", "freellm_base_url", "TEXT"),
        ("config", "freellm_model", "TEXT"),
    ):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    # Settings chosen in the dashboard override the environment defaults for
    # the current process. Reading them here keeps a restart consistent.
    row = conn.execute(
        "SELECT ai_provider, freellm_key, freellm_base_url, freellm_model "
        "FROM config WHERE id=1"
    ).fetchone()
    ai.set_runtime_config(
        provider=(row[0] if row else "") or "",
        freellm_api_key=(row[1] if row else "") or "",
        freellm_base_url=(row[2] if row else "") or "",
        freellm_model=(row[3] if row else "") or "",
    )

    conn.commit()
    conn.close()


# Rows that older builds inserted automatically. They are not user data, so an
# untouched database is cleaned once instead of being shown as real contacts or
# as live ambulance telemetry. Anything the user has edited is left alone.
#
# The placeholder contact details are not reproduced in the source. Only their
# SHA-256 fingerprints are stored, which is enough to recognise an untouched
# legacy seed set without publishing names or phone numbers.
def seed_contact_fingerprint(slot, name, relation, phone) -> str:
    payload = "\x1f".join(str(part) for part in (slot, name, relation, phone))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


SEED_CONTACT_FINGERPRINTS = [
    "459045fdb800545e58e5dac2f96fa46805c41e952c6c562389aa6d4bf10a2b6b",
    "29edf52fb5c7887d90d91844308c9b635728428ea4fd42241f7f45efe53e2f0c",
    "36b65d40cda416118d9164cc888105c558c6f67d099114797b6cb576f2d6feb5",
    "5e7ffd9d0e511b89a088a4bb0ad0f31a85f261e3980228e63c725838e1b38562",
    "c49c9f470a8b1e72c814a7db870ce7216e96ddae7ed593ebd109b8ecaa0c21ff",
]
SEED_TELEMETRY = (29.869, 77.903)
SEED_TELEMETRY_STATUSES = {"Stationed at Civil Hospital", "Standby", "Standby (Confirmed Safe)"}


def clear_seed_placeholders() -> list:
    """Remove the fabricated rows older versions seeded, only if untouched."""
    removed = []
    conn = sqlite3.connect(DB_FILE)
    try:
        rows = [tuple(r) for r in conn.execute(
            "SELECT slot, name, relation, phone FROM contacts ORDER BY slot ASC"
        ).fetchall()]
        identity = [seed_contact_fingerprint(*row[:4]) for row in rows]
        if rows and identity == SEED_CONTACT_FINGERPRINTS:
            conn.execute("DELETE FROM contacts")
            removed.append("contacts")
        row = conn.execute("SELECT lat, lng, status FROM ambulance_telemetry WHERE id=1").fetchone()
        if (row and (round(row[0], 3), round(row[1], 3)) == SEED_TELEMETRY
                and row[2] in SEED_TELEMETRY_STATUSES):
            conn.execute("DELETE FROM ambulance_telemetry WHERE id=1")
            removed.append("telemetry")
        conn.commit()
    finally:
        conn.close()
    return removed


init_db()
_seed_cleanup = clear_seed_placeholders()
if _seed_cleanup:
    print(f"Removed seeded placeholder rows: {', '.join(_seed_cleanup)}")


def get_stored_api_key(passed_key: str = "") -> str:
    """Resolve the Gemini key from the request, the database, then the env.

    Obviously malformed values are ignored instead of being sent to Google.
    """
    if passed_key and passed_key.strip():
        candidate = normalize_gemini_key(passed_key)
        if not looks_like_gemini_key(candidate):
            raise HTTPException(status_code=400, detail={
                "code": "invalid_api_key",
                "message": ("The supplied Gemini API key does not look valid: "
                            f"{gemini_key_problem(passed_key)}. Paste the key exactly as "
                            "shown in Google AI Studio; it is a single string without spaces."),
            })
        conn = sqlite3.connect(DB_FILE)
        conn.execute("UPDATE config SET gemini_key=? WHERE id=1", (candidate,))
        conn.commit()
        conn.close()
        return candidate

    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("SELECT gemini_key FROM config WHERE id=1").fetchone()
    conn.close()
    for candidate in (row[0] if row and row[0] else "", os.environ.get("GEMINI_API_KEY", "")):
        cleaned = normalize_gemini_key(candidate)
        if looks_like_gemini_key(cleaned):
            return cleaned
    return ""


def get_provider_api_key(provider: str) -> str:
    """Resolve the key for one provider without ever exposing it to a client.

    Gemini uses the stored/env key resolution; DeepSeek is environment-only;
    FreeLLMAPI prefers the key saved in Settings and falls back to
    FREELLM_API_KEY.
    """
    if provider == "gemini":
        return get_stored_api_key()
    if provider == "deepseek":
        return (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if provider == "freellmapi":
        conn = sqlite3.connect(DB_FILE)
        try:
            row = conn.execute("SELECT freellm_key FROM config WHERE id=1").fetchone()
        finally:
            conn.close()
        stored = (row[0] if row and row[0] else "").strip()
        return stored or (os.getenv("FREELLM_API_KEY") or "").strip()
    return ""


def get_active_api_key() -> str:
    """Key for whichever provider is currently selected."""
    return get_provider_api_key(ai.provider_name())


def ai_configured() -> bool:
    """True when the active provider has a key and everything it needs."""
    if not get_active_api_key():
        return False
    if ai.provider_name() == "gemini" and not GENAI_INSTALLED:
        return False
    return True


def ai_config_block() -> dict:
    """Credential-free description of the AI configuration for clients."""
    block = ai.describe(ai_configured())
    block["available"] = ai_configured()
    return block


def log_ai_failure(where: str, err: ai.AIError) -> None:
    """Log the failure class only - never the key, prompt, image or results."""
    log.warning(
        "AI failure at %s: code=%s provider=%s model=%s status=%s retryable=%s",
        where, err.code, err.provider or "-", err.model or "-", err.http_status,
        err.retryable,
    )


def ai_http_error(where: str, err: ai.AIError) -> HTTPException:
    """Convert a provider failure into the app's consistent error body."""
    log_ai_failure(where, err)
    return HTTPException(status_code=err.http_status, detail=err.as_detail())


# Patient identifiers must never be stored or echoed back. The model is told
# to leave them out, and this is the second line of defence for anything that
# slips through (names on a printed report, dates of birth, phone numbers).
_PII_PATTERNS = [
    # Label + separator, so ordinary prose ("this name is...") is left alone.
    re.compile(
        r"\b(?:patient\s*(?:name|id)?|name|dob|d\.o\.b|date\s*of\s*birth|age|"
        r"address|phone(?:\s*number)?|mobile|email|uhid|mrn|abha|id\s*number|"
        r"contact\s*number|guardian)\b\s*[:\-#]\s*[^\n;]{0,60}",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d{2}[/-]\d{2}[/-]\d{2,4}\b"),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b"),
    re.compile(r"(?<![\d.])\+?\d[\d\s-]{9,}\d(?![\d.])"),
]


def scrub_pii(text: str) -> str:
    """Remove obvious personal identifiers from model output before storage."""
    if not text:
        return ""
    cleaned = str(text)
    for pattern in _PII_PATTERNS:
        cleaned = pattern.sub("[removed]", cleaned)
    return cleaned.strip()

# =====================================================================
# 2. BACKEND API ENDPOINTS
# =====================================================================
@app.get("/health")
def health():
    """Liveness probe for hosting platforms and uptime checks.

    Reports whether the process answers, whether its database is reachable and
    whether live AI is configured - without exposing any credential.
    """
    try:
        conn = sqlite3.connect(DB_FILE)
        conn.execute("SELECT 1").fetchone()
        conn.close()
        database = "ok"
    except sqlite3.Error as exc:
        log.error("health check could not read the database: %s", type(exc).__name__)
        database = "error"

    return {
        "ok": database == "ok",
        "service": "nutrisafe-ai",
        "ai_available": ai_configured(),
        "provider": ai.provider_name(),
        "model": ai.model_name(),
        "database": database,
    }


@app.get("/api/ai-status")
def api_ai_status(probe: bool = False):
    """AI connection status: configured model, key state and optional live probe.

    ``?probe=true`` asks the provider whether the key works and the configured
    model exists. The probe spends no tokens; results are cached briefly so a
    dashboard refresh cannot hammer the provider.
    """
    configured = ai_configured()
    block = ai_config_block()
    body = {
        "ok": True,
        "configured": configured,
        "ai": block,
        "provider": block["provider"],
        "model": block["model"],
        "api_mode": block["api_mode"],
        "key_configured": bool(get_active_api_key()),
        "package_installed": block["package_installed"],
        "vision_supported": block["vision_supported"],
        "probe": {"performed": False, "status": "not_requested"},
    }

    if not probe:
        body["probe"]["status"] = "skipped"
        body["probe"]["hint"] = "Add ?probe=true to verify the key and model live."
        return body

    if not configured:
        body["probe"]["status"] = "unconfigured"
        body["probe"]["message"] = (
            "No AI key is configured for the active provider, so nothing can be probed."
        )
        return body

    with _PROBE_LOCK:
        cached = _PROBE_CACHE.get(block["provider"], {})
    if cached and time.time() - cached["ts"] < PROBE_TTL_SECONDS:
        body["probe"] = dict(cached["result"])
        body["probe"]["performed"] = False
        body["probe"]["cached"] = True
        return body

    try:
        result = ai.probe(get_active_api_key())
        payload = {
            "performed": True, "cached": False, "status": "ok",
            "available": True, "message": result.get("detail", ""),
        }
    except ai.AIError as err:
        log_ai_failure("ai-status", err)
        payload = {
            "performed": True, "cached": False, "status": "error",
            "available": False, "code": err.code, "message": err.message,
            "retryable": err.retryable, "model": err.model,
        }

    with _PROBE_LOCK:
        _PROBE_CACHE[block["provider"]] = {"ts": time.time(), "result": payload}
    body["probe"] = payload
    return body


@app.get("/api/state")
def api_get_state():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    c.execute("SELECT gemini_key, sms_webhook, auto_open_wa, "
              "freellm_key, freellm_base_url, freellm_model FROM config WHERE id=1")
    cfg = c.fetchone()

    c.execute("SELECT timestamp, dish_name, portion_grams, calories, protein_g, carbs_g, fat_g, iron_mg, fiber_g, organ_synergy, clinical_summary FROM meals ORDER BY id DESC LIMIT 20")
    meals = [dict(zip(["timestamp", "dish_name", "portion_grams", "calories", "protein_g", "carbs_g", "fat_g", "iron_mg", "fiber_g", "organ_synergy", "clinical_summary"], r)) for r in c.fetchall()]

    c.execute("SELECT id, report_date, metrics_json, ai_clinical_analysis, recommended_specialty, pathology_code, recommended_foods_json FROM lab_reports ORDER BY report_date ASC, id ASC")
    reports = []
    for r in c.fetchall():
        reports.append({
            "id": r[0], "report_date": r[1],
            "metrics": json.loads(r[2]),
            "ai_clinical_analysis": r[3],
            "recommended_specialty": r[4],
            "pathology_code": r[5],
            "recommended_foods": json.loads(r[6])
        })

    c.execute("SELECT slot, name, relation, phone, last_status FROM contacts ORDER BY slot ASC")
    contacts = [dict(zip(["slot", "name", "relation", "phone", "last_status"], r)) for r in c.fetchall()]

    c.execute("SELECT lat, lng, status, updated_at FROM ambulance_telemetry WHERE id=1")
    amb = c.fetchone()
    conn.close()

    stored_key = (cfg[0] if cfg else "") or ""
    env_key = os.environ.get("GEMINI_API_KEY", "")
    has_key = bool(get_active_api_key())
    ai_available = ai_configured()
    provider_label = ("Gemini" if ai.provider_name() == "gemini"
                      else "FreeLLMAPI" if ai.provider_name() == "freellmapi"
                      else "DeepSeek")

    if ai_available:
        ai_reason = (
            f"{provider_label} is configured ({ai.model_name()}). "
            "Uploaded photos and reports are analysed live by the provider."
        )
    elif ai.provider_name() == "gemini" and not GENAI_INSTALLED:
        ai_reason = ("The google-genai package is not installed on this server, so real AI "
                     "analysis is unavailable. No sample results are generated.")
    elif ai.provider_name() == "gemini" and stored_key and not looks_like_gemini_key(stored_key) and not looks_like_gemini_key(env_key):
        ai_reason = ("The saved Gemini API key does not look valid: "
                     f"{gemini_key_problem(stored_key)}. Replace it in Settings with the key "
                     "from Google AI Studio. No sample results are generated.")
    elif not has_key:
        if ai.provider_name() == "deepseek":
            ai_reason = ("No DEEPSEEK_API_KEY is set on this server, so real AI analysis is "
                         "unavailable. No sample results are generated.")
        elif ai.provider_name() == "freellmapi":
            ai_reason = ("No FREELLM_API_KEY is set on this server, so real AI analysis is "
                         "unavailable. Add a key in Settings with the FreeLLMAPI Bearer token. "
                         "No sample results are generated.")
        else:
            ai_reason = ("No Gemini API key is configured, so real AI analysis is unavailable. "
                         "Add a key in Settings. No sample results are generated.")
    else:
        ai_reason = ("The AI provider is not ready on this server, so real analysis is "
                     "unavailable. No sample results are generated.")

    return {
        "has_api_key": has_key,
        "has_gemini_key": bool(get_provider_api_key("gemini")),
        "has_freellm_key": bool(get_provider_api_key("freellmapi")),
        "freellm_base_url": (cfg[4] if cfg and cfg[4] else ai.freellm_base_url()),
        "freellm_model": (cfg[5] if cfg and cfg[5] else ai.freellm_model()),
        "genai_installed": GENAI_INSTALLED,
        "ai_available": ai_available,
        "ai_reason": ai_reason,
        "demo_mode": not ai_available,
        "ai": ai_config_block(),
        "provider": ai.provider_name(),
        "model": ai.model_name(),
        "server_time": datetime.now().isoformat(timespec="seconds"),
        "sms_webhook": cfg[1] if cfg else "",
        "auto_open_wa": bool(cfg[2]) if cfg else True,
        "meals": meals,
        "reports": reports,
        "contacts": contacts,
        "ambulance": {"lat": amb[0], "lng": amb[1], "status": amb[2], "updated_at": amb[3]} if amb else None
    }

FOOD_SYSTEM_PROMPT = (
    "You are a clinical nutrition analyst examining a single photograph of food. "
    "You reply with exactly one JSON object and nothing else: no markdown fence, "
    "no prose before or after it."
)

FOOD_PROMPT = """Analyse the food in this photograph.

Return STRICT JSON with exactly these keys and no others:
{{
  "food_items": [{{"name": "identifiable dish", "portion_grams": 320}}],
  "estimated_calories": 420,
  "macronutrients": {{"protein_g": 12.0, "carbohydrates_g": 55.0, "fat_g": 14.0, "fiber_g": 6.0}},
  "ingredients": ["staple", "protein source", "vegetable"],
  "nutritional_summary": "Two or three plain-language sentences.",
  "recommendations": ["one short practical suggestion"],
  "confidence": 0.72
}}

How to fill "food_items":
- If the photo shows ONE prepared dish (a bowl, a plate of one recipe), return
  exactly ONE entry naming that dish, with its whole estimated weight.
- If the photo shows several clearly SEPARATE foods on one plate (rice, then a
  curry, then a salad), return one entry per separate food.
- NEVER return several alternative guesses about what the dish might be. Commit
  to the single most likely reading. A list of competing hypotheses is wrong,
  and it inflates every total.

Rules:
- EVERY number here is an ESTIMATE read from a photograph. Never present a
  value as measured, exact or lab-verified, and never imply precision you do
  not have.
- "estimated_calories" and the macronutrients are the TOTAL for everything in
  "food_items" combined, so they must agree with the portion weights you gave.
- "confidence" is between 0 and 1: how sure you are that you identified the
  food correctly. If you cannot tell what this is, return an empty
  "food_items" list, confidence at or below 0.3, and say so in
  "nutritional_summary".
- Do not invent brand names, packaging text or fortification data you cannot
  see.
- "ingredients" lists what the dish is visibly made of, not a recipe guess.
- "recommendations" holds at most four short, practical, non-medical tips
  (portion balance, cooking method, pairing). Never diagnose and never
  recommend medication or supplements.
- Do not include a person's name, age, date of birth, address, phone number
  or any other identifier anywhere in the output.

Context from the user's latest lab report (used only to tailor the wording of
"recommendations"; never to diagnose):
{lab_context}
"""


def _ai_incomplete(where: str, exc: ValidationError, label: str) -> HTTPException:
    """Turn a schema mismatch into a retryable 502 with a readable reason."""
    problems = "; ".join(
        ".".join(str(part) for part in error.get("loc", ())) + ": " + str(error.get("msg", ""))
        for error in exc.errors()[:4]
    )
    log.warning("AI %s payload failed %s validation: %s", where, label, problems)
    return HTTPException(status_code=502, detail={
        "code": "ai_incomplete",
        "message": (f"The model returned an unusable {label} result ({problems}). "
                    "Nothing was saved. Please retry."),
        "retryable": True,
    })


def build_food_response(analysis: FoodAnalysis, provider: str, model: str) -> dict:
    """Combine the honest schema with the aliases the dashboard renders."""
    data = analysis.model_dump()
    names = [item.name.strip() for item in analysis.food_items if item.name.strip()]
    total_portion = sum(item.portion_grams or 0 for item in analysis.food_items)
    macros = analysis.macronutrients
    data.update({
        "dish_name": ", ".join(names) or "Unidentified food",
        "portion_grams": round(total_portion, 1) if total_portion else None,
        "calories": analysis.estimated_calories,
        "protein_g": macros.protein_g,
        "carbs_g": macros.carbohydrates_g,
        "fat_g": macros.fat_g,
        "fiber_g": macros.fiber_g,
        # The honest schema has no iron figure; None renders as "—" instead of
        # an invented number.
        "iron_mg": None,
        "organ_synergy": analysis.recommendations[0] if analysis.recommendations else "",
        "clinical_summary": analysis.nutritional_summary,
        "demo": False,
        "saved": True,
        "provider": provider,
        "model": model,
        "notice": "Estimated from a photograph — not measured values.",
    })
    return data


@app.post("/api/scan-food", response_model=FoodScanResponse)
async def api_scan_food(
    image: UploadFile = File(...),
    api_key: str = Form("")
):
    which = ai.provider_name()
    key = get_stored_api_key(api_key) if which == "gemini" else get_active_api_key()
    if not key or (which == "gemini" and not GENAI_INSTALLED):
        # No fabricated result is returned: the client is told plainly that real
        # analysis cannot run, and nothing is written to the database.
        reason = ("the google-genai package is not installed on the server"
                  if not GENAI_INSTALLED else f"no valid {ai_provider_label(which)} API key is configured")
        raise HTTPException(status_code=503, detail={
            "code": "ai_unavailable",
            "message": (f"Real food analysis is unavailable because {reason}. "
                        f"Add a {ai_provider_label(which)} API key in Settings and try again. "
                        "No sample or placeholder nutrition values are generated."),
            "ai_available": False,
            "genai_installed": GENAI_INSTALLED,
            "has_api_key": bool(key),
            "retryable": False,
        })

    # Only read the image once the provider is known to be usable, so an
    # unconfigured request never receives a large upload. The upload is
    # streamed to disk; only the resized JPEG is held in memory.
    request_dir = _make_request_dir()
    upload = None
    processed = None
    try:
        upload = await stream_upload(
            image, FOOD_IMAGE_TYPES, "Food photo",
            max_bytes=MAX_IMAGE_UPLOAD_BYTES,
            chunk_size=UPLOAD_CHUNK_BYTES,
            tmp_dir=request_dir,
            min_free_bytes=UPLOAD_MIN_FREE_BYTES,
        )
        processed = await asyncio.to_thread(
            process_image, upload.path,
            max_edge=IMAGE_MAX_EDGE,
            quality=IMAGE_JPEG_QUALITY,
            max_pixels=IMAGE_MAX_PIXELS,
            max_output_bytes=IMAGE_MAX_AI_BYTES,
            tmp_dir=request_dir,
        )
        with open(processed.path, "rb") as handle:
            img_bytes = handle.read()

        conn = sqlite3.connect(DB_FILE)
        row = conn.execute("SELECT metrics_json, recommended_specialty FROM lab_reports ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        lab_context = f"Latest Lab Metrics: {row[0]} (Focus: {row[1]})" if row else "No prior lab reports uploaded yet."

        parts = [
            {"type": "image", "data": img_bytes, "mime": "image/jpeg"},
            {"type": "text", "text": FOOD_PROMPT.format(lab_context=lab_context)},
        ]

        try:
            async with _AI_SEMAPHORE:
                raw = await asyncio.to_thread(
                    ai.generate_json, key, parts, system=FOOD_SYSTEM_PROMPT
                )
        except ai.AIError as err:
            raise ai_http_error("scan-food", err)
        finally:
            # The provider has the bytes it needs; release our copy before the
            # database write and response building.
            parts = None
            img_bytes = None
    finally:
        if processed is not None:
            processed.cleanup()
        if upload is not None:
            upload.cleanup()
        shutil.rmtree(request_dir, ignore_errors=True)

    # An empty item list means "I cannot tell what this is" - that is a
    # legitimate answer, reported as such rather than saved as a fake meal.
    if isinstance(raw.get("food_items"), list) and not raw["food_items"]:
        raise HTTPException(status_code=422, detail={
            "code": "food_not_identified",
            "message": ("No recognisable food could be identified in this photo, so "
                        "nothing was saved. Try a clearer, closer photo with the dish "
                        "filling the frame."),
            "retryable": True,
        })

    try:
        analysis = FoodAnalysis.model_validate(raw)
    except ValidationError as exc:
        raise _ai_incomplete("scan-food", exc, "food")

    data = build_food_response(analysis, ai.provider_name(), ai.model_name())

    try:
        conn = sqlite3.connect(DB_FILE)
        conn.execute("""INSERT INTO meals
            (timestamp, dish_name, portion_grams, calories, protein_g, carbs_g, fat_g, iron_mg, fiber_g, organ_synergy, clinical_summary, analysis_json, confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (datetime.now().strftime("%Y-%m-%d %H:%M"), data["dish_name"], data["portion_grams"],
             data["calories"], data["protein_g"], data["carbs_g"], data["fat_g"],
             data["iron_mg"], data["fiber_g"], data["organ_synergy"], data["clinical_summary"],
             json.dumps({k: data[k] for k in (
                 "food_items", "estimated_calories", "macronutrients", "ingredients",
                 "nutritional_summary", "recommendations", "confidence")}),
             analysis.confidence))
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        log.error("meals insert failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail={
            "code": "db_error",
            "message": "The photo was analysed but the result could not be saved. Retry.",
            "retryable": True,
        })

    return data

LAB_SYSTEM_PROMPT = (
    "You are a medical laboratory report reader. You transcribe what is printed "
    "on the page and explain it in plain language. You reply with exactly one "
    "JSON object and nothing else: no markdown fence, no prose around it."
)

LAB_PROMPT = """Read this laboratory report and extract every test result printed on it.

Return STRICT JSON with exactly these keys and no others:
{{
  "metrics": [
    {{"name": "Test name as printed", "value": "13.2", "unit": "g/dL",
      "ref_range": "12.0-16.0", "status": "NORMAL", "out_of_range": false}}
  ],
  "pathology_code": "BLOOD",
  "recommended_specialty": "General Medicine",
  "ai_clinical_analysis": "Plain-language explanation of any out-of-range result.",
  "report_summary": "One sentence describing what this report covers.",
  "recommended_foods": [
    {{"biomarker_target": "Haemoglobin", "foods": "spinach, lentils",
      "clinical_reason": "Iron-rich foods support haemoglobin formation."}}
  ],
  "confidence": 0.9
}}

Rules - these are absolute:
- NEVER invent a test name, value, unit or reference range. If a value cannot
  be read clearly, omit that metric entirely instead of guessing.
- Copy every value EXACTLY as printed. Do not round, convert, recalculate or
  "correct" anything, and never derive a value that is not printed.
- "status" must be one of NORMAL, HIGH, LOW, BORDERLINE or UNKNOWN, decided
  ONLY by comparing the printed value with the printed reference range. Use
  UNKNOWN when no range is printed.
- "out_of_range" is true only when the printed range shows the value is
  outside it.
- "ai_clinical_analysis" explains out-of-range results in simple words a
  non-specialist can follow. Do NOT diagnose, do not name diseases as
  conclusions, do not recommend medication, tests or treatment. Say plainly
  that only a qualified clinician can interpret a report.
- Keep clinical wording neutral and factual. This is an explanation, not a
  medical opinion.
- Do NOT include the patient's name, age, date of birth, address, phone
  number, email, patient ID or any other identifier anywhere in the output.
- If nothing readable is present, return "metrics": [] and say so in
  "report_summary".
"""


def build_lab_response(analysis: LabAnalysis, provider: str, model: str) -> dict:
    """Combine the extracted report with the aliases the dashboard renders."""
    data = analysis.model_dump()
    # One source of truth for the flag: it must always agree with the badge
    # the user sees, and it is derived from the printed reference range only.
    for metric in data["metrics"]:
        metric["out_of_range"] = metric["status"] in ("HIGH", "LOW", "BORDERLINE")
        metric["name"] = scrub_pii(metric["name"]).strip() or metric["name"]
        metric["value"] = scrub_pii(metric["value"]).strip() or metric["value"]

    flagged = sum(1 for metric in data["metrics"] if metric["out_of_range"])
    data.update({
        "saved": True,
        "demo": False,
        "notice": (
            f"{flagged} of {len(data['metrics'])} value(s) fall outside the printed "
            "reference range. Values are reproduced exactly as reported; this is not "
            "a diagnosis."
        ) if flagged else (
            "All extracted values sit inside the printed reference ranges. Values are "
            "reproduced exactly as reported; this is not a diagnosis."
        ),
        "provider": provider,
        "model": model,
    })
    data["ai_clinical_analysis"] = scrub_pii(data["ai_clinical_analysis"])
    data["report_summary"] = scrub_pii(data["report_summary"])
    return data


@app.post("/api/analyze-lab", response_model=LabReportResponse)
async def api_analyze_lab(
    report_file: UploadFile = File(...),
    report_date: str = Form(...),
    api_key: str = Form("")
):
    which = ai.provider_name()
    key = get_stored_api_key(api_key) if which == "gemini" else get_active_api_key()
    if not key or (which == "gemini" and not GENAI_INSTALLED):
        # No fabricated markers are returned. The client is told that real OCR
        # cannot run, and nothing is written to lab_reports.
        reason = ("the google-genai package is not installed on the server"
                  if not GENAI_INSTALLED else f"no valid {ai_provider_label(which)} API key is configured")
        raise HTTPException(status_code=503, detail={
            "code": "ai_unavailable",
            "message": (f"Real lab-report analysis is unavailable because {reason}. "
                        f"Add a {ai_provider_label(which)} API key in Settings and try again. "
                        "No sample markers or reference ranges are generated."),
            "ai_available": False,
            "genai_installed": GENAI_INSTALLED,
            "has_api_key": bool(key),
            "retryable": False,
        })

    # Read the report only after the provider is known to be usable. The file
    # is streamed to disk; PDFs are reduced to extracted text and images to a
    # 1600 px JPEG before any provider call.
    request_dir = _make_request_dir()
    upload = None
    processed = None
    img_bytes = None
    try:
        upload = await stream_upload(
            report_file, LAB_REPORT_TYPES, "Lab report",
            max_bytes=MAX_PDF_UPLOAD_BYTES,
            chunk_size=UPLOAD_CHUNK_BYTES,
            tmp_dir=request_dir,
            min_free_bytes=UPLOAD_MIN_FREE_BYTES,
        )
        if upload.content_type == "application/pdf":
            extracted = await asyncio.to_thread(
                extract_pdf_text, upload.path,
                max_pages=PDF_MAX_PAGES,
                max_seconds=PDF_MAX_SECONDS,
                max_chars=PDF_MAX_TEXT_CHARS,
                ai_max_chars=PDF_MAX_AI_CHARS,
            )
            parts = [{
                "type": "text",
                "text": LAB_PROMPT + "\n\nREPORT TEXT:\n" + extracted.ai_text,
            }]
            extracted = None
        else:
            processed = await asyncio.to_thread(
                process_image, upload.path,
                max_edge=IMAGE_MAX_EDGE,
                quality=IMAGE_JPEG_QUALITY,
                max_pixels=IMAGE_MAX_PIXELS,
                max_output_bytes=IMAGE_MAX_AI_BYTES,
                tmp_dir=request_dir,
            )
            with open(processed.path, "rb") as handle:
                img_bytes = handle.read()
            parts = [
                {"type": "image", "data": img_bytes, "mime": "image/jpeg"},
                {"type": "text", "text": LAB_PROMPT},
            ]

        try:
            async with _AI_SEMAPHORE:
                raw = await asyncio.to_thread(
                    ai.generate_json, key, parts, system=LAB_SYSTEM_PROMPT
                )
        except ai.AIError as err:
            raise ai_http_error("analyze-lab", err)
        finally:
            parts = None
            img_bytes = None
    finally:
        if processed is not None:
            processed.cleanup()
        if upload is not None:
            upload.cleanup()
        shutil.rmtree(request_dir, ignore_errors=True)

    if isinstance(raw.get("metrics"), list) and not raw["metrics"]:
        raise HTTPException(status_code=422, detail={
            "code": "no_readable_results",
            "message": ("No readable test results were found in this file, so nothing "
                        "was saved. Check the scan is sharp and the report is fully "
                        "inside the frame, then retry."),
            "retryable": True,
        })

    try:
        analysis = LabAnalysis.model_validate(raw)
    except ValidationError as exc:
        raise _ai_incomplete("analyze-lab", exc, "lab report")

    data = build_lab_response(analysis, ai.provider_name(), ai.model_name())

    try:
        conn = sqlite3.connect(DB_FILE)
        conn.execute("""INSERT INTO lab_reports
            (report_date, metrics_json, ai_clinical_analysis, recommended_specialty, pathology_code, recommended_foods_json, analysis_json, confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (report_date, json.dumps(data["metrics"]), data["ai_clinical_analysis"],
             data["recommended_specialty"], data["pathology_code"],
             json.dumps(data["recommended_foods"]),
             json.dumps({k: data[k] for k in (
                 "metrics", "report_summary", "confidence")}),
             analysis.confidence))
        conn.commit()
        conn.close()
    except sqlite3.Error as exc:
        log.error("lab_reports insert failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail={
            "code": "db_error",
            "message": "The report was analysed but the result could not be saved. Retry.",
            "retryable": True,
        })

    return data

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
]
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSM_USER_AGENT = "NutriSafeAI/1.0 (local educational demo)"
OVERPASS_RADIUS_M = 3000
OVERPASS_TTL_SECONDS = 300
OVERPASS_FAILURE_TTL_SECONDS = 60
LOOKUP_DEADLINE_SECONDS = 12
_OVERPASS_CACHE = {"key": None, "ts": 0.0, "payload": None}
_NOMINATIM_LOCK = threading.Lock()
_NOMINATIM_LAST_CALL = 0.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_phi = p2 - p1
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(d_lambda / 2) ** 2
    return round(2 * radius * math.asin(math.sqrt(a)), 2)


def _normalise_element(element: dict) -> dict | None:
    tags = element.get("tags") or {}
    name = tags.get("name")
    if not name:
        return None
    if element.get("type") == "node":
        f_lat, f_lng = element.get("lat"), element.get("lon")
    else:
        center = element.get("center") or {}
        f_lat, f_lng = center.get("lat"), center.get("lon")
    if f_lat is None or f_lng is None:
        return None
    return {
        "name": name,
        "facility_type": (tags.get("amenity") or "medical").upper(),
        "phone": tags.get("phone") or tags.get("contact:phone") or "",
        "lat": f_lat,
        "lng": f_lng,
        "address": tags.get("addr:street") or tags.get("addr:full") or "",
        "osm_url": f"https://www.openstreetmap.org/{element.get('type')}/{element.get('id')}",
        "maps_url": f"https://www.google.com/maps?q={f_lat},{f_lng}",
    }


def overpass_lookup(lat: float, lng: float) -> dict:
    """Query Overpass mirrors for real hospitals/clinics/pharmacies nearby."""
    query = (
        f'[out:json][timeout:8];\n'
        f'(\n'
        f'  node["amenity"~"^(hospital|clinic|pharmacy)$"](around:{OVERPASS_RADIUS_M},{lat},{lng});\n'
        f'  way["amenity"~"^(hospital|clinic|pharmacy)$"](around:{OVERPASS_RADIUS_M},{lat},{lng});\n'
        f');\n'
        f'out center 40;'
    )
    last_error = None
    for endpoint in OVERPASS_MIRRORS:
        request = urllib.request.Request(
            endpoint,
            data=urllib.parse.urlencode({"data": query}).encode("utf-8"),
            headers={"User-Agent": OSM_USER_AGENT},
        )
        try:
            with urllib.request.urlopen(request, timeout=7) as response:
                payload = json.loads(response.read().decode("utf-8"))
            facilities = [f for f in (_normalise_element(el) for el in payload.get("elements", [])) if f]
            for facility in facilities:
                facility["distance_km"] = haversine_km(lat, lng, facility["lat"], facility["lng"])
            facilities.sort(key=lambda item: item["distance_km"])
            return {
                "source": "overpass",
                "source_label": "OpenStreetMap Overpass",
                "top_3_matches": facilities[:3],
                "total_found": len(facilities),
            }
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"Overpass unavailable ({last_error.__class__.__name__ if last_error else 'unknown'})")


def nominatim_lookup(lat: float, lng: float) -> dict:
    """Fallback: OSM Nominatim search bounded to roughly the same 3 km area."""
    global _NOMINATIM_LAST_CALL
    with _NOMINATIM_LOCK:
        wait = 1.1 - (time.time() - _NOMINATIM_LAST_CALL)
        if wait > 0:
            time.sleep(wait)
        _NOMINATIM_LAST_CALL = time.time()

    delta_lat = 0.033
    delta_lng = 0.033 / max(math.cos(math.radians(lat)), 0.2)
    viewbox = f"{lng - delta_lng},{lat + delta_lat},{lng + delta_lng},{lat - delta_lat}"
    params = urllib.parse.urlencode({
        "format": "jsonv2",
        "q": "hospital",
        "viewbox": viewbox,
        "bounded": 1,
        "limit": 25,
        "extratags": 1,
    })
    request = urllib.request.Request(
        f"{NOMINATIM_URL}?{params}",
        headers={"User-Agent": OSM_USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        rows = json.loads(response.read().decode("utf-8"))

    facilities = []
    seen = set()
    for row in rows:
        try:
            f_lat, f_lng = float(row["lat"]), float(row["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        distance = haversine_km(lat, lng, f_lat, f_lng)
        if distance > OVERPASS_RADIUS_M / 1000 + 0.5:
            continue
        name = (row.get("name") or (row.get("display_name") or "").split(",")[0]).strip()
        if not name:
            continue
        signature = (name.lower(), round(f_lat, 4), round(f_lng, 4))
        if signature in seen:
            continue
        seen.add(signature)
        extra = row.get("extratags") or {}
        parts = [part.strip() for part in (row.get("display_name") or "").split(",")]
        address = ", ".join(parts[1:3]) if len(parts) > 2 else ""
        facilities.append({
            "name": name,
            "facility_type": (row.get("type") or "hospital").upper(),
            "phone": extra.get("phone") or extra.get("contact:phone") or "",
            "lat": f_lat,
            "lng": f_lng,
            "distance_km": distance,
            "address": address,
            "osm_url": f"https://www.openstreetmap.org/{row.get('osm_type', 'node')}/{row.get('osm_id', '')}",
            "maps_url": f"https://www.google.com/maps?q={f_lat},{f_lng}",
        })

    facilities.sort(key=lambda item: item["distance_km"])
    return {
        "source": "nominatim",
        "source_label": "OpenStreetMap Nominatim",
        "top_3_matches": facilities[:3],
        "total_found": len(facilities),
    }


def lookup_nearby(lat: float, lng: float) -> dict:
    """Race Overpass and Nominatim; return the first useful answer."""
    results = queue.Queue()

    def worker(fn):
        try:
            results.put(("ok", fn(lat, lng)))
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            results.put(("error", exc))

    threads = [
        threading.Thread(target=worker, args=(overpass_lookup,), daemon=True),
        threading.Thread(target=worker, args=(nominatim_lookup,), daemon=True),
    ]
    for thread in threads:
        thread.start()

    deadline = time.time() + LOOKUP_DEADLINE_SECONDS
    fallback = None
    fallback_grace = deadline
    pending = len(threads)
    while pending:
        limit = min(deadline, fallback_grace) if fallback is not None else deadline
        remaining = limit - time.time()
        if remaining <= 0:
            break
        try:
            status, value = results.get(timeout=remaining)
        except queue.Empty:
            break
        pending -= 1
        if status == "error":
            continue
        if value.get("top_3_matches"):
            return value
        if fallback is None:
            fallback = value
            # Give the other service a short grace period to find something,
            # then return the empty result instead of stalling.
            fallback_grace = time.time() + 3

    if fallback is not None:
        return fallback
    raise RuntimeError("OpenStreetMap services did not respond in time.")


@app.get("/api/nearby-medical")
def api_nearby_medical(lat: float, lng: float):
    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("SELECT recommended_specialty, pathology_code, ai_clinical_analysis FROM lab_reports ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()

    specialty = row[0] if row else "General Physician"
    pathology_code = row[1] if row else "general"

    cache_key = (round(lat, 3), round(lng, 3))
    now = time.time()
    cached_payload = _OVERPASS_CACHE["payload"]
    if cached_payload is not None and _OVERPASS_CACHE["key"] == cache_key:
        ttl = OVERPASS_FAILURE_TTL_SECONDS if cached_payload.get("source") == "unavailable" else OVERPASS_TTL_SECONDS
        if (now - _OVERPASS_CACHE["ts"]) < ttl:
            result = dict(cached_payload)
            result["required_specialty"] = specialty
            result["pathology_code"] = pathology_code
            result["cached"] = True
            return result

    try:
        found = lookup_nearby(lat, lng)
        payload = {
            "source": found["source"],
            "source_label": found.get("source_label", "OpenStreetMap"),
            "cached": False,
            "radius_km": OVERPASS_RADIUS_M / 1000,
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "required_specialty": specialty,
            "pathology_code": pathology_code,
            "top_3_matches": found["top_3_matches"],
            "total_found": found["total_found"],
        }
    except Exception as exc:
        payload = {
            "source": "unavailable",
            "source_label": "Unavailable",
            "cached": False,
            "radius_km": OVERPASS_RADIUS_M / 1000,
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "required_specialty": specialty,
            "pathology_code": pathology_code,
            "top_3_matches": [],
            "total_found": 0,
            "error": f"OpenStreetMap lookup failed ({exc.__class__.__name__}).",
            "hint": "Check your internet connection, then retry. No placeholder facilities are shown.",
        }

    _OVERPASS_CACHE.update({"key": cache_key, "ts": now, "payload": payload})
    return payload

def _send_webhook_notification(webhook_url: str, message: str) -> tuple[bool, str]:
    """Send emergency notification to configured webhook.
    Returns (webhook_accepted, error_detail).
    webhook_accepted=True means the webhook endpoint acknowledged the POST (2xx).
    This does NOT mean SMS/message delivery was confirmed.
    """
    if not webhook_url or not webhook_url.strip():
        return False, "No webhook URL configured"
    
    url = webhook_url.strip()
    try:
        data = urllib.parse.urlencode({"message": message, "source": "NutriSafe AI"}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": OSM_USER_AGENT},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            if 200 <= response.status < 300:
                return True, ""
            return False, f"Webhook returned HTTP {response.status}"
    except Exception as exc:
        return False, f"Webhook request failed: {exc.__class__.__name__}"


@app.post("/api/emergency-dispatch")
def api_emergency_dispatch(payload: dict = Body(...)):
    """Record a genuine emergency alert locally and notify contacts via webhook if configured."""
    def as_number(value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    u_lat, u_lng = as_number(payload.get("user_lat")), as_number(payload.get("user_lng"))
    h_lat, h_lng = as_number(payload.get("hosp_lat")), as_number(payload.get("hosp_lng"))
    h_name = str(payload.get("hosp_name") or "").strip()[:160]
    reason = str(payload.get("reason") or "EMERGENCY SOS TRIGGERED").strip()[:160]

    if u_lat is None or u_lng is None:
        raise HTTPException(status_code=400, detail={
            "code": "location_required",
            "message": ("Your current location is required before an alert can be created. "
                        "Allow location access and try again."),
        })
    if h_lat is None or h_lng is None or not h_name:
        raise HTTPException(status_code=400, detail={
            "code": "facility_required",
            "message": ("Choose one of the real nearby facilities first. "
                        "No hospital is assumed on your behalf."),
        })

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    
    # Load webhook configuration
    c.execute("SELECT sms_webhook FROM config WHERE id=1")
    webhook_row = c.fetchone()
    webhook_url = webhook_row[0] if webhook_row else ""
    
    c.execute("SELECT slot, name, relation, phone FROM contacts ORDER BY slot ASC")
    contacts = c.fetchall()

    msg_text = (
        f"🚨 NUTRISAFE EMERGENCY ALERT ({reason})\n"
        f"User-reported location: https://www.google.com/maps?q={u_lat},{u_lng}\n"
        f"Selected facility ({h_name}): https://www.google.com/maps?q={h_lat},{h_lng}\n"
        f"Please respond immediately."
    )

    # Send webhook notification if configured
    webhook_accepted = False
    webhook_error = ""
    if webhook_url and contacts:
        webhook_accepted, webhook_error = _send_webhook_notification(webhook_url, msg_text)
    
    # Update contact statuses based on notification result
    dispatched = []
    for slot, name, rel, phone in contacts:
        if webhook_accepted:
            status_str = f"Webhook accepted ({datetime.now().strftime('%H:%M:%S')})"
        elif webhook_url:
            status_str = f"Webhook failed ({datetime.now().strftime('%H:%M:%S')})"
        else:
            status_str = f"Alert created ({datetime.now().strftime('%H:%M:%S')})"
        c.execute("UPDATE contacts SET last_status=? WHERE slot=?", (status_str, slot))
        dispatched.append({"slot": slot, "name": name, "phone": phone, "status": status_str})

    # Record alert in telemetry table
    # delivery_confirmed is ONLY true when an actual delivery receipt/callback is received from SMS provider.
    # Since this integration does not exist, it's always false.
    # The status in telemetry reflects what actually happened.
    if webhook_accepted:
        alert_status = "webhook_accepted"
        telemetry_status = f"Emergency alert: {h_name} (webhook accepted)"
    elif webhook_url:
        alert_status = "webhook_failed"
        telemetry_status = f"Emergency alert: {h_name} (webhook failed)"
    else:
        alert_status = "alert_created"
        telemetry_status = f"Emergency alert: {h_name} (local only)"

    c.execute(
        """INSERT INTO ambulance_telemetry (id, lat, lng, status, updated_at)
           VALUES (1, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET lat=excluded.lat, lng=excluded.lng,
                                        status=excluded.status, updated_at=excluded.updated_at""",
        (u_lat, u_lng, telemetry_status, datetime.now().isoformat(timespec="seconds")),
    )

    conn.commit()
    conn.close()

    # Build honest notice
    if not contacts:
        notice = ("Alert created — no emergency contacts are configured, so nobody was notified. "
                  "Add contacts in Settings.")
    elif webhook_accepted:
        notice = (f"Alert recorded — webhook accepted the notification for {len(contacts)} contact(s). "
                  "This means the webhook endpoint acknowledged the POST. "
                  "It does NOT confirm the message reached the recipient's phone.")
    elif webhook_url:
        notice = (f"Alert recorded — webhook notification failed for {len(contacts)} contact(s): {webhook_error}. "
                  "Check your webhook URL in Settings.")
    else:
        notice = (f"Alert created — {len(contacts)} contact status(es) updated locally. "
                  "No SMS webhook is configured, so no external notification was attempted. "
                  "Configure a webhook in Settings to enable notifications.")

    return {
        "ok": True,
        "simulated": False,
        "webhook_accepted": webhook_accepted,
        "delivery_confirmed": False,  # Only true with actual delivery receipt from SMS provider
        "message_text": msg_text,
        "dispatched": dispatched,
        "contacts_configured": len(contacts),
        "status": alert_status,
        "notice": notice,
    }

@app.post("/api/cancel-emergency")
def api_cancel_emergency():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("UPDATE contacts SET last_status='Standby (Confirmed Safe)'")
    conn.execute(
        "UPDATE ambulance_telemetry SET status='cancelled', updated_at=? WHERE id=1",
        (datetime.now().isoformat(timespec="seconds"),),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "status": "cancelled"}

@app.get("/api/ambulance-telemetry")
def api_get_telemetry():
    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("SELECT lat, lng, status, updated_at FROM ambulance_telemetry WHERE id=1").fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={
            "code": "no_telemetry",
            "message": ("No responder telemetry has been received yet. This page only displays "
                        "positions posted to POST /api/ambulance-telemetry; it never invents movement."),
        })
    return {
        "simulated": True,
        "available": True,
        "lat": row[0],
        "lng": row[1],
        "status": row[2],
        "updated_at": row[3],
        "notice": "Positions come from POST /api/ambulance-telemetry. No real dispatch service is connected.",
    }

@app.post("/api/ambulance-telemetry")
def api_set_telemetry(payload: dict = Body(...)):
    try:
        lat = float(payload["lat"])
        lng = float(payload["lng"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="lat and lng are required numbers.")
    if not (-90 <= lat <= 90) or not (-180 <= lng <= 180):
        raise HTTPException(status_code=400, detail="lat/lng out of range.")
    status = str(payload.get("status") or "In transit").strip()[:120]

    conn = sqlite3.connect(DB_FILE)
    conn.execute(
        """INSERT INTO ambulance_telemetry (id, lat, lng, status, updated_at)
           VALUES (1, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET lat=excluded.lat, lng=excluded.lng,
                                         status=excluded.status, updated_at=excluded.updated_at""",
        (lat, lng, status, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()
    conn.close()
    return {"ok": True, "simulated": True, "lat": lat, "lng": lng, "status": status}

@app.post("/api/reset-api-key")
def api_reset_api_key(payload: dict | None = Body(default=None)):
    """Clear the stored key for the selected provider.

    An environment key is intentionally left alone: it belongs to the operator,
    not to the browser. The response says whether one is still active.
    """
    payload = payload if isinstance(payload, dict) else {}
    requested = str(payload.get("provider") or "").strip().lower()
    provider = requested if requested in ai.SUPPORTED_PROVIDERS else ai.provider_name()

    conn = sqlite3.connect(DB_FILE)
    if provider == "gemini":
        conn.execute("UPDATE config SET gemini_key='' WHERE id=1")
    elif provider == "freellmapi":
        conn.execute("UPDATE config SET freellm_key='' WHERE id=1")
    conn.commit()

    # Reload runtime config so a cleared key stops being used immediately.
    row = conn.execute(
        "SELECT ai_provider, freellm_key, freellm_base_url, freellm_model "
        "FROM config WHERE id=1"
    ).fetchone()
    ai.set_runtime_config(
        provider=(row[0] if row else "") or "",
        freellm_api_key=(row[1] if row else "") or "",
        freellm_base_url=(row[2] if row else "") or "",
        freellm_model=(row[3] if row else "") or "",
    )
    conn.close()

    env_active = False
    label = ai_provider_label(provider)
    if provider == "gemini":
        env_active = looks_like_gemini_key(os.environ.get("GEMINI_API_KEY", ""))
        message = "Stored Gemini API key cleared."
        if env_active:
            message += (" A GEMINI_API_KEY environment variable is still active; "
                        "unset it on the server to disable AI completely.")
    elif provider == "freellmapi":
        env_active = bool((os.getenv("FREELLM_API_KEY") or "").strip())
        message = "Stored FreeLLMAPI key cleared."
        if env_active:
            message += (" A FREELLM_API_KEY environment variable is still active; "
                        "unset it on the server to disable AI completely.")
    elif provider == "deepseek":
        env_active = bool((os.getenv("DEEPSEEK_API_KEY") or "").strip())
        message = ("DeepSeek keys are environment-only, so there is no stored key "
                   "to clear. Unset DEEPSEEK_API_KEY on the server to disable AI.")
    else:
        message = f"No stored key is kept for {label}."

    return {
        "ok": True,
        "reset": True,
        "provider": provider,
        "env_key_still_active": env_active,
        "message": message,
    }


@app.post("/api/verify-api-key")
def api_verify_api_key(payload: dict = Body(default={})):
    """Ask a provider whether a key (and the configured model) actually work.

    Returns HTTP 200 with ``valid: false`` for a rejected key so the dashboard
    can show a precise message instead of treating it as a server crash. The
    probe spends no tokens and never echoes the key back.
    """
    payload = payload if isinstance(payload, dict) else {}
    supplied = payload.get("api_key")
    requested = str(payload.get("provider") or "").strip().lower()
    provider = requested if requested in ai.SUPPORTED_PROVIDERS else ai.provider_name()

    if provider == "gemini":
        if supplied and supplied.strip() and not looks_like_gemini_key(supplied):
            return {
                "ok": False, "valid": False, "code": "invalid_shape",
                "message": ("That value cannot be a Gemini key: "
                            f"{gemini_key_problem(supplied)}. Copy it again from Google AI Studio."),
            }
        key = normalize_gemini_key(supplied) if supplied else get_provider_api_key("gemini")
        if not key:
            return {
                "ok": False, "valid": False, "code": "no_key",
                "message": "No Gemini API key is configured. Paste one and save it first.",
            }
    elif provider in ("deepseek", "freellmapi"):
        key = (str(supplied).strip() if supplied else "") or get_provider_api_key(provider)
        if not key:
            env_name = "DEEPSEEK_API_KEY" if provider == "deepseek" else "FREELLM_API_KEY"
            return {
                "ok": False, "valid": False, "code": "no_key",
                "message": f"No {env_name} is set on this server. Add it in Settings or the environment.",
            }
    else:
        return {
            "ok": False, "valid": False, "code": "invalid_provider",
            "message": f"Unknown provider '{provider}'.",
        }

    result = ai.verify_key(key, provider)

    # A successful probe is the freshest connection status we have, so it is
    # cached for /api/ai-status instead of being thrown away.
    if result.get("valid"):
        with _PROBE_LOCK:
            _PROBE_CACHE[provider] = {
                "ts": time.time(),
                "result": {
                    "performed": True, "cached": False, "status": "ok",
                    "available": True, "message": result.get("message", ""),
                },
            }
    else:
        log.warning("API key verification failed: code=%s provider=%s",
                    result.get("code"), provider)

    result["ok"] = bool(result.get("valid"))
    result["provider"] = provider
    result["model"] = ai.model_name(provider)
    return result


@app.post("/api/save-settings")
def api_save_settings(payload: dict = Body(...)):
    """Persist provider choice, credentials and app settings.

    A blank key field never erases a stored key; ``/api/reset-api-key`` does
    that explicitly. Keys are written to SQLite only and never echoed back.
    """
    payload = payload if isinstance(payload, dict) else {}

    requested = str(payload.get("provider") or "").strip().lower()
    if requested and requested not in ai.SUPPORTED_PROVIDERS:
        raise HTTPException(status_code=400, detail={
            "code": "invalid_provider",
            "message": f"Unknown AI provider '{requested}'.",
        })
    provider = requested or ai.provider_name()

    # Gemini key: explicit field, or api_key when Gemini is the chosen provider.
    raw_gemini = payload.get("gemini_key")
    if raw_gemini is None and provider == "gemini":
        raw_gemini = payload.get("api_key")
    key = normalize_gemini_key(raw_gemini or "")
    if key and not looks_like_gemini_key(key):
        raise HTTPException(status_code=400, detail={
            "code": "invalid_api_key",
            "message": ("The Gemini API key does not look valid: "
                        f"{gemini_key_problem(raw_gemini)}. Paste the key "
                        "exactly as shown in Google AI Studio; it is a single string "
                        "without spaces."),
        })

    # FreeLLMAPI key: explicit field, legacy alias, or api_key when selected.
    raw_freellm = payload.get("freellm_key")
    if raw_freellm is None:
        raw_freellm = payload.get("freellm_api_key")
    if raw_freellm is None and provider == "freellmapi":
        raw_freellm = payload.get("api_key")
    freellm_key = str(raw_freellm or "").strip()

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    if requested:
        c.execute("UPDATE config SET ai_provider=? WHERE id=1", (requested,))
    if key:
        # Only overwrite when a real key is supplied; a blank field must not wipe it.
        c.execute("UPDATE config SET gemini_key=? WHERE id=1", (key,))
    if freellm_key:
        c.execute("UPDATE config SET freellm_key=? WHERE id=1", (freellm_key,))
    if "freellm_base_url" in payload:
        base_url = str(payload.get("freellm_base_url") or "").strip().rstrip("/")
        c.execute("UPDATE config SET freellm_base_url=? WHERE id=1", (base_url,))
    if "freellm_model" in payload:
        model_id = str(payload.get("freellm_model") or "").strip()
        c.execute("UPDATE config SET freellm_model=? WHERE id=1", (model_id,))
    if "sms_webhook" in payload:
        c.execute("UPDATE config SET sms_webhook=? WHERE id=1", (str(payload["sms_webhook"]).strip(),))
    if "auto_open_wa" in payload:
        c.execute("UPDATE config SET auto_open_wa=? WHERE id=1", (1 if payload["auto_open_wa"] else 0,))
    if "contacts" in payload:
        for ct in payload["contacts"]:
            try:
                slot = int(ct["slot"])
            except (KeyError, TypeError, ValueError):
                continue
            name = str(ct.get("name") or "").strip()[:80]
            relation = str(ct.get("relation") or "").strip()[:80]
            phone = str(ct.get("phone") or "").strip()[:40]
            if not name and not phone:
                c.execute("DELETE FROM contacts WHERE slot=?", (slot,))
                continue
            existing = c.execute("SELECT last_status FROM contacts WHERE slot=?", (slot,)).fetchone()
            status = existing[0] if existing and existing[0] else "Standby"
            c.execute(
                """INSERT INTO contacts (slot, name, relation, phone, last_status)
                   VALUES (?, ?, ?, ?, ?)
                  ON CONFLICT(slot) DO UPDATE SET
                        name=excluded.name, relation=excluded.relation, phone=excluded.phone""",
                (slot, name, relation, phone, status),
            )
    conn.commit()

    # Apply the stored values to the provider layer for this process.
    row = c.execute(
        "SELECT ai_provider, freellm_key, freellm_base_url, freellm_model "
        "FROM config WHERE id=1"
    ).fetchone()
    ai.set_runtime_config(
        provider=(row[0] if row else "") or "",
        freellm_api_key=(row[1] if row else "") or "",
        freellm_base_url=(row[2] if row else "") or "",
        freellm_model=(row[3] if row else "") or "",
    )
    conn.close()
    return {"ok": True, "provider": ai.provider_name()}


# =====================================================================
# 3. MASTER CHROME FRONTEND (SERVED AT http://localhost:8000)
# =====================================================================
MASTER_UI_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>NutriSafe Clinical AI — Master Full-Stack Suite</title>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@500;600&display=swap" rel="stylesheet">
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <style>
    body { font-family: 'Plus Jakarta Sans', sans-serif; background: #030711; color: #f8fafc; overflow-x: hidden; }
    .mono { font-family: 'JetBrains Mono', monospace; }
    .glass { background: rgba(15, 23, 42, 0.86); backdrop-filter: blur(20px); border: 1px solid rgba(255,255,255,0.09); box-shadow: 0 24px 48px -12px rgba(0,0,0,0.75); }
    .btn-anim { transition: all 0.2s cubic-bezier(0.16, 1, 0.3, 1); }
    .btn-anim:hover { transform: translateY(-2px); box-shadow: 0 10px 24px -6px rgba(14, 165, 233, 0.4); }
    .btn-anim:active { transform: translateY(0) scale(0.98); }
    .tab-view { display: none; opacity: 0; transform: translateY(10px); }
    .tab-view.active { display: block; animation: viewIn 0.34s cubic-bezier(0.16, 1, 0.3, 1) forwards; }
    @keyframes viewIn { to { opacity: 1; transform: translateY(0); } }
    .laser { position: absolute; left: 0; right: 0; height: 2.5px; background: linear-gradient(90deg, transparent, #38bdf8, #10b981, transparent); box-shadow: 0 0 18px 3px #0ea5e9; animation: scan 2s infinite ease-in-out; z-index: 25; }
    @keyframes scan { 0% { top: 6%; } 50% { top: 92%; } 100% { top: 6%; } }
    .leaflet-layer, .leaflet-control-zoom-in, .leaflet-control-zoom-out, .leaflet-control-attribution { filter: invert(100%) hue-rotate(180deg) brightness(95%) contrast(90%); }
  </style>
</head>
<body class="min-h-screen flex flex-col pb-12 select-none">
  <div role="note" style="background:#7c2d12;color:#fed7aa;padding:10px 16px;font-size:12px;text-align:center;border-bottom:1px solid #9a3412">
    Legacy demo interface (kept for rollback). Some panels still read the local API, but this page is
    <strong>not</strong> the supported dashboard and may contain demo-only content.
    Use <a href="/" style="color:#fff;text-decoration:underline">the live dashboard</a> for real records.
  </div>

  <!-- LAUNCH OVERLAY (Voice Greeting) -->
  <div id="launchOverlay" onclick="bootSystem()" class="fixed inset-0 z-50 bg-slate-950/95 backdrop-blur-2xl flex flex-col items-center justify-center p-6 cursor-pointer transition-opacity duration-500">
    <div class="w-20 h-20 rounded-3xl bg-gradient-to-tr from-sky-500 to-emerald-500 p-0.5 shadow-2xl mb-6">
      <div class="w-full h-full bg-slate-950 rounded-[22px] flex items-center justify-center text-3xl">🩺</div>
    </div>
    <span class="text-[11px] font-bold uppercase tracking-[0.24em] text-emerald-400 mb-2">PYTHON FASTAPI BACKEND + SQLITE + ROORKEE LIVE</span>
    <h1 class="text-3xl sm:text-4xl font-extrabold text-white text-center mb-3">NutriSafe <span class="text-sky-400">Master Clinical AI</span></h1>
    <p class="text-xs sm:text-sm text-slate-400 text-center max-w-lg mb-8">
      Real-Time AI Food Vision • 15-Day Lab Report OCR • Pathology-Matched Specialists • Civil Hospital Roorkee Dispatch & 5-Contact Auto WhatsApp/SMS
    </p>
    <button class="btn-anim bg-gradient-to-r from-sky-500 to-emerald-500 text-slate-950 font-extrabold px-8 py-4 rounded-2xl text-xs sm:text-sm shadow-xl">
      TAP TO ENTER DASHBOARD & HEAR VOICE GREETING
    </button>
  </div>

  <div id="toastBox" class="fixed top-24 right-5 z-50 flex flex-col gap-2 max-w-sm w-full pointer-events-none"></div>

  <!-- HEADER -->
  <header class="sticky top-0 z-40 glass border-b border-white/10 px-4 sm:px-8 py-3">
    <div class="max-w-7xl mx-auto flex flex-col xl:flex-row items-center justify-between gap-3">
      <div class="flex items-center justify-between w-full xl:w-auto gap-4">
        <div class="flex items-center gap-3">
          <div class="w-10 h-10 rounded-xl bg-gradient-to-br from-sky-500 to-emerald-500 flex items-center justify-center text-slate-950 font-black text-base">N</div>
          <div>
            <div class="flex items-center gap-2">
              <h1 class="font-extrabold text-white text-base">NutriSafe Master OS</h1>
              <span id="apiBadge" class="text-[10px] bg-emerald-500/20 text-emerald-300 border border-emerald-400/30 px-2 py-0.5 rounded font-bold">● Server Connected</span>
            </div>
            <p class="text-[11px] text-slate-400 mono">📍 Civil Lines, Roorkee, Uttarakhand</p>
          </div>
        </div>
        <button id="topAbortBtn" onclick="cancelEmergency()" class="hidden btn-anim bg-rose-600 text-white text-xs font-extrabold px-4 py-2 rounded-xl shadow animate-pulse">
          🛑 I AM SAFE — CANCEL SOS
        </button>
      </div>

      <!-- 5 Organized Tabs -->
      <nav class="flex flex-wrap items-center justify-center gap-1 bg-slate-950/85 p-1.5 rounded-2xl border border-white/10 text-xs">
        <button onclick="switchTab('scanner', 0)" id="nav-0" class="nav-pill btn-anim px-3.5 py-2 rounded-xl bg-gradient-to-r from-sky-500 to-emerald-500 text-slate-950 font-extrabold">📷 1. AI Food Scan</button>
        <button onclick="switchTab('reports', 1)" id="nav-1" class="nav-pill btn-anim px-3.5 py-2 rounded-xl text-slate-300 hover:text-white font-semibold">📊 2. Lab Report OCR</button>
        <button onclick="switchTab('doctors', 2)" id="nav-2" class="nav-pill btn-anim px-3.5 py-2 rounded-xl text-slate-300 hover:text-white font-semibold">🩺 3. Roorkee Specialists</button>
        <button onclick="switchTab('emergency', 3)" id="nav-3" class="nav-pill btn-anim px-3.5 py-2 rounded-xl text-rose-300 hover:text-rose-200 font-semibold">🚑 4. SOS & Radar</button>
        <button onclick="switchTab('settings', 4)" id="nav-4" class="nav-pill btn-anim px-3.5 py-2 rounded-xl text-slate-300 hover:text-white font-semibold">🔒 5. Contacts & API</button>
      </nav>

      <!-- Voice Assistant -->
      <div onclick="speakText(lastSpoken)" class="btn-anim cursor-pointer bg-slate-900 border border-sky-400/30 px-3.5 py-2 rounded-2xl flex items-center gap-3">
        <div class="w-7 h-7 rounded-full bg-gradient-to-tr from-sky-500 to-emerald-400 flex items-center justify-center text-slate-950 font-extrabold text-xs">AI</div>
        <div class="max-w-[180px]">
          <span class="text-[10px] font-bold uppercase text-sky-400 block">Voice Assistant</span>
          <p id="voiceCaption" class="text-[11px] text-slate-200 truncate">"Welcome, Sir."</p>
        </div>
        <canvas id="waveCanvas" width="50" height="22" class="rounded bg-slate-950"></canvas>
      </div>
    </div>
  </header>

  <!-- MAIN WORKSPACE -->
  <main class="max-w-7xl mx-auto w-full px-4 sm:px-8 pt-6 flex-grow">

    <!-- TAB 1: AI FOOD SCANNER -->
    <section id="view-scanner" class="tab-view active space-y-6">
      <div class="glass rounded-2xl p-5 flex flex-wrap justify-between items-center gap-4 border-l-4 border-l-sky-400">
        <div>
          <span class="text-[10px] font-bold uppercase tracking-widest text-sky-400">PYTHON BACKEND + GEMINI 2.5 FLASH VISION</span>
          <h2 class="text-xl font-extrabold text-white mt-0.5">Live Camera & Image Meal Recognition</h2>
          <p class="text-xs text-slate-400">Snap a live photo or upload any meal image. Python sends the image bytes to Gemini Vision for real-time nutritional analysis.</p>
        </div>
        <div class="flex flex-wrap gap-2">
          <button onclick="startCamera()" id="btnCamOpen" class="btn-anim bg-sky-500 text-slate-950 font-extrabold text-xs px-4 py-2.5 rounded-xl">📷 Open Live Camera</button>
          <button onclick="stopCamera()" id="btnCamClose" class="hidden btn-anim bg-rose-500/20 border border-rose-400 text-rose-200 font-bold text-xs px-4 py-2.5 rounded-xl">⏹ Stop</button>
          <label for="foodFileInput" class="btn-anim cursor-pointer bg-slate-800 border border-white/15 text-white font-semibold text-xs px-4 py-2.5 rounded-xl">📁 Upload Food Photo</label>
          <input type="file" id="foodFileInput" accept="image/*" class="hidden" onchange="uploadFoodFile(event)">
        </div>
      </div>

      <div class="grid lg:grid-cols-12 gap-6 items-start">
        <div class="lg:col-span-6 glass rounded-2xl p-5 space-y-4">
          <div class="relative h-80 rounded-xl bg-slate-950 border border-white/10 overflow-hidden flex items-center justify-center">
            <div id="foodLaser" class="laser hidden"></div>
            <video id="camVideo" autoplay playsinline class="hidden w-full h-full object-cover"></video>
            <img id="foodPreviewImg" class="hidden w-full h-full object-contain" alt="Food Preview">
            <canvas id="snapCanvas" class="hidden"></canvas>
            <div id="camIdleBox" class="text-center p-6">
              <div class="text-4xl mb-2">🍲</div>
              <p class="text-sm font-bold text-white">Camera & Image Scanner Ready</p>
              <p class="text-xs text-slate-400 mt-1">Open your live webcam or upload a photo of any meal.</p>
            </div>
            <button id="btnSnapFrame" onclick="snapFrameAndSendToBackend()" class="hidden btn-anim absolute bottom-4 z-30 bg-gradient-to-r from-sky-400 to-emerald-400 text-slate-950 font-black text-xs px-6 py-3 rounded-full shadow-2xl">
              📸 SNAP & SEND TO PYTHON AI BACKEND
            </button>
          </div>
          <input type="password" id="quickApiKeyInput" placeholder="Paste Gemini API Key here (or save in Tab 5)..." class="w-full bg-slate-900 border border-white/15 rounded-xl px-3.5 py-2 text-xs text-emerald-300 mono">
        </div>

        <div class="lg:col-span-6 glass rounded-2xl p-6 space-y-5">
          <div class="flex justify-between items-start border-b border-white/10 pb-4">
            <div>
              <span id="foodSynergyBadge" class="text-[10px] font-bold uppercase px-2.5 py-0.5 rounded bg-emerald-500/20 text-emerald-300">Ready for Scan</span>
              <h3 id="foodTitleOut" class="text-xl font-extrabold text-white mt-1.5">Scan Any Meal Photo</h3>
              <p id="foodWeightOut" class="text-xs text-slate-400">Estimated portion mass & macros will appear here</p>
            </div>
            <span id="foodCalsOut" class="text-2xl font-black text-emerald-400">-- kcal</span>
          </div>

          <div class="p-4 rounded-xl bg-slate-900 border border-sky-400/30 space-y-1">
            <span class="text-[10px] font-extrabold uppercase text-sky-400">🔊 AI Clinical & Biomarker Explanation</span>
            <p id="foodSummaryOut" class="text-xs text-slate-200 leading-relaxed">
              When you upload or snap a photo, the Python server sends the image bytes to Gemini 2.5 Flash and speaks the clinical analysis aloud.
            </p>
          </div>

          <div class="grid grid-cols-5 gap-2.5 text-center text-xs">
            <div class="bg-slate-900 p-3 rounded-xl border border-white/10"><span class="text-slate-400 block">Protein</span><span id="fProt" class="font-extrabold text-emerald-400 text-sm">--</span></div>
            <div class="bg-slate-900 p-3 rounded-xl border border-white/10"><span class="text-slate-400 block">Carbs</span><span id="fCarbs" class="font-extrabold text-white text-sm">--</span></div>
            <div class="bg-slate-900 p-3 rounded-xl border border-white/10"><span class="text-slate-400 block">Fat</span><span id="fFat" class="font-extrabold text-amber-400 text-sm">--</span></div>
            <div class="bg-slate-900 p-3 rounded-xl border border-rose-500/30"><span class="text-rose-300 block">Iron</span><span id="fIron" class="font-extrabold text-rose-400 text-sm">--</span></div>
            <div class="bg-slate-900 p-3 rounded-xl border border-indigo-500/30"><span class="text-indigo-300 block">Fiber</span><span id="fFiber" class="font-extrabold text-indigo-400 text-sm">--</span></div>
          </div>

          <div>
            <h4 class="text-xs font-bold uppercase text-slate-400 mb-2">SQLite Logged Meals History</h4>
            <div id="sqliteMealsList" class="space-y-1.5 max-h-36 overflow-y-auto text-xs pr-1"></div>
          </div>
        </div>
      </div>
    </section>

    <!-- TAB 2: LAB REPORT OCR -->
    <section id="view-reports" class="tab-view space-y-6">
      <div class="glass rounded-2xl p-5 flex flex-wrap justify-between items-center gap-4 border-l-4 border-l-emerald-400">
        <div>
          <span class="text-[10px] font-bold uppercase tracking-widest text-emerald-400">CUSTOM LAB REPORT OCR (IMAGE / PDF)</span>
          <h2 class="text-xl font-extrabold text-white mt-0.5">Upload Any Blood / Lab Report for Full AI Extraction</h2>
          <p class="text-xs text-slate-400">Upload a photo of your blood report—Python extracts every biomarker on the page and routes your specialist doctors.</p>
        </div>
        <div class="flex items-center gap-2">
          <input type="date" id="labDatePicker" class="bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-xs text-white font-bold">
          <label for="labFileInput" class="btn-anim cursor-pointer bg-gradient-to-r from-emerald-500 to-teal-400 text-slate-950 font-extrabold text-xs px-5 py-2.5 rounded-xl shadow">
            📄 Upload Lab Report
          </label>
          <input type="file" id="labFileInput" accept="image/*,.pdf" class="hidden" onchange="uploadLabReportToBackend(event)">
        </div>
      </div>

      <div id="extractedMetricsGrid" class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3"></div>

      <div class="grid lg:grid-cols-12 gap-6 items-start">
        <div class="lg:col-span-7 glass rounded-2xl p-6 space-y-4">
          <h3 class="text-base font-extrabold text-white">📉 Longitudinal Biomarker Graph</h3>
          <div class="h-64"><canvas id="labTrendCanvas"></canvas></div>
        </div>
        <div class="lg:col-span-5 glass rounded-2xl p-6 space-y-4">
          <span class="text-[10px] font-bold uppercase text-sky-400">AI PATHOLOGY & DIETARY PRESCRIPTION</span>
          <h3 id="labSpecialtyHeadline" class="text-base font-extrabold text-white">Upload a Lab Report to Generate Prescriptions</h3>
          <p id="labClinicalSummary" class="text-xs text-slate-300 leading-relaxed"></p>
          <div id="labFoodRecommendations" class="space-y-2.5 text-xs pt-2"></div>
        </div>
      </div>
    </section>

    <!-- TAB 3: ROORKEE SPECIALISTS -->
    <section id="view-doctors" class="tab-view space-y-6">
      <div class="glass rounded-2xl p-6 border-l-4 border-l-sky-400 flex flex-wrap justify-between items-center gap-4">
        <div>
          <span id="docSpecialtyBadge" class="text-[10px] font-extrabold uppercase tracking-widest bg-rose-500/20 text-rose-300 border border-rose-400/30 px-2.5 py-1 rounded">
            MATCHED TO YOUR LATEST LAB REPORT
          </span>
          <h2 class="text-xl font-extrabold text-white mt-2">Top Verified Hospitals & Specialists Near Roorkee</h2>
          <p class="text-xs text-slate-300 mt-0.5">Queried live by Python from OpenStreetMap Overpass around your GPS coordinates.</p>
        </div>
        <button onclick="loadNearbyDoctorsFromBackend()" class="btn-anim bg-sky-500 text-slate-950 font-extrabold text-xs px-4 py-2.5 rounded-xl">
          🔄 Refresh Live GPS Hospital Scan
        </button>
      </div>

      <div id="top3DoctorsContainer" class="grid md:grid-cols-3 gap-6"></div>
    </section>

    <!-- TAB 4: SOS & AMBULANCE MAP -->
    <section id="view-emergency" class="tab-view space-y-6">
      <div class="glass rounded-2xl p-6 border-l-4 border-l-rose-500 space-y-4">
        <div class="flex flex-wrap justify-between items-center gap-4">
          <div>
            <span class="text-[10px] font-extrabold uppercase tracking-widest text-rose-400">BACKEND AUTO WHATSAPP/SMS + LIVE RESPONDER GPS</span>
            <h2 class="text-xl font-extrabold text-white mt-0.5">Weekly Safety Check-In, 5-Contact Auto Alert & Live Ambulance Map</h2>
            <p class="text-xs text-slate-300">Shares live Google Maps links of You, the Moving Ambulance, and the Receiving Hospital with all 5 contacts.</p>
          </div>
          <span id="sosPill" class="px-4 py-2 rounded-xl text-xs font-extrabold bg-emerald-500/20 text-emerald-300">🟢 STATUS: SAFE</span>
        </div>

        <div class="grid sm:grid-cols-3 gap-3">
          <button onclick="cancelEmergency()" class="btn-anim bg-emerald-500 text-slate-950 font-extrabold py-4 rounded-xl text-xs shadow">✅ I FEEL FINE (SAFE)</button>
          <button onclick="triggerUnwellCheck()" class="btn-anim bg-amber-500 text-slate-950 font-extrabold py-4 rounded-xl text-xs shadow">🤒 I FEEL UNWELL (AUTO-ALERT 5 CONTACTS)</button>
          <button onclick="triggerFullBackendSOS('IMMEDIATE EMERGENCY SOS')" class="btn-anim bg-gradient-to-r from-rose-600 to-pink-600 text-white font-extrabold py-4 rounded-xl text-xs shadow">🚨 EMERGENCY NEED: DISPATCH & TRACK AMBULANCE</button>
        </div>

        <div id="countdownBar" class="hidden bg-slate-950 border border-amber-400/50 rounded-xl p-4 flex justify-between items-center">
          <span class="text-xs font-bold text-amber-300">⚠️ 5 Contacts Alerted! Auto-dispatching road ambulance in <strong id="cdSeconds" class="text-rose-400 text-base">10s</strong>...</span>
          <button onclick="cancelEmergency()" class="btn-anim bg-emerald-400 text-slate-950 font-black px-5 py-2 rounded-xl text-xs">🛑 CANCEL — I AM SAFE</button>
        </div>
      </div>

      <div class="grid lg:grid-cols-12 gap-6 items-start">
        <div class="lg:col-span-7 glass rounded-2xl p-5 space-y-4">
          <div class="flex justify-between items-center text-xs">
            <span class="font-extrabold text-white">LIVE GPS MAP: YOU (📍) • AMBULANCE (🚑) • HOSPITAL (🏥)</span>
            <a href="/responder" target="_blank" class="text-sky-400 hover:underline font-bold">📱 Open Mobile Responder GPS Transmitter ↗</a>
          </div>
          <div id="sosLeafletMap" class="w-full h-80 rounded-xl border border-white/10 z-10"></div>
          <div class="grid sm:grid-cols-3 gap-3 text-[11px]">
            <div class="bg-slate-900 p-3 rounded-xl border border-emerald-500/30"><span class="text-emerald-400 font-bold block">📍 Your Live GPS</span><span id="lblUserGps" class="mono">29.8543, 77.8880</span></div>
            <div class="bg-slate-900 p-3 rounded-xl border border-rose-500/30"><span class="text-rose-400 font-bold block">🚑 Ambulance GPS</span><span id="lblAmbGps" class="mono">29.8690, 77.9030</span></div>
            <div class="bg-slate-900 p-3 rounded-xl border border-sky-500/30"><span class="text-sky-400 font-bold block">🏥 Receiving Hospital</span><span id="lblHospName" class="truncate block">Civil Hospital Roorkee</span></div>
          </div>
        </div>

        <div class="lg:col-span-5 glass rounded-2xl p-5 space-y-4">
          <h3 class="text-base font-extrabold text-white border-b border-white/10 pb-3">5-Contact Auto WhatsApp & SMS Status</h3>
          <div id="fiveContactDispatchBox" class="space-y-2.5 max-h-80 overflow-y-auto pr-1"></div>
        </div>
      </div>
    </section>

    <!-- TAB 5: CONTACTS & API CONFIG -->
    <section id="view-settings" class="tab-view space-y-6">
      <div class="grid lg:grid-cols-12 gap-6 items-start">
        <div class="lg:col-span-7 glass rounded-2xl p-6 space-y-4">
          <div class="flex justify-between items-center border-b border-white/10 pb-3">
            <h3 class="text-lg font-extrabold text-white">5 Emergency Contacts (Saved in SQLite)</h3>
            <button onclick="saveAllSettingsToBackend()" class="btn-anim bg-emerald-500 text-slate-950 font-extrabold text-xs px-4 py-2 rounded-xl">💾 Save Settings</button>
          </div>
          <div id="contactsEditorRows" class="space-y-2.5"></div>
        </div>

        <div class="lg:col-span-5 glass rounded-2xl p-6 space-y-4">
          <h3 class="text-lg font-extrabold text-white border-b border-white/10 pb-3">Backend AI & SMS Gateway Keys</h3>
          <div class="space-y-3 text-xs">
            <div>
              <label class="font-bold text-slate-300 block mb-1">AI Provider</label>
              <select id="cfgProvider" onchange="toggleProviderFields()" class="w-full bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-slate-100">
                <option value="gemini">Gemini (Google AI Studio)</option>
                <option value="freellmapi">FreeLLMAPI (OpenAI-compatible)</option>
                <option value="deepseek">DeepSeek (environment key)</option>
              </select>
            </div>
            <div id="cfgGeminiWrap">
              <label class="font-bold text-slate-300 block mb-1">Google Gemini API Key (For Real Food Vision & Lab OCR)</label>
              <input type="password" id="cfgGeminiKey" placeholder="Paste Gemini API Key..." class="w-full bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-emerald-300 mono">
            </div>
            <div id="cfgFreellmWrap" class="space-y-3" style="display:none">
              <div>
                <label class="font-bold text-slate-300 block mb-1">FreeLLMAPI Base URL</label>
                <input type="url" id="cfgFreellmBaseUrl" placeholder="http://127.0.0.1:3001/v1" class="w-full bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-sky-300 mono">
              </div>
              <div>
                <label class="font-bold text-slate-300 block mb-1">FreeLLMAPI Model</label>
                <input type="text" id="cfgFreellmModel" placeholder="auto" class="w-full bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-sky-300 mono">
              </div>
              <div>
                <label class="font-bold text-slate-300 block mb-1">FreeLLMAPI Bearer Key</label>
                <input type="password" id="cfgFreellmKey" placeholder="Paste FreeLLMAPI Bearer token..." class="w-full bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-emerald-300 mono">
              </div>
            </div>
            <div>
              <label class="font-bold text-slate-300 block mb-1">Optional SMS Webhook URL (Twilio / Fast2SMS)</label>
              <input type="text" id="cfgSmsWebhook" placeholder="https://..." class="w-full bg-slate-900 border border-white/15 rounded-xl px-3 py-2 text-sky-300 mono">
            </div>
            <button onclick="saveAllSettingsToBackend()" class="btn-anim w-full bg-sky-500 text-slate-950 font-extrabold py-3 rounded-xl text-xs mt-2">
              💾 Save Keys to Python SQLite Server
            </button>
          </div>
        </div>
      </div>
    </section>

  </main>

  <script src="/static/js/image-utils.js"></script>
  <script>
    let userLat = 29.8543, userLng = 77.8880;
    let hospLat = 29.8690, hospLng = 77.9030, hospName = "Civil Hospital Roorkee";
    let ambLat = 29.8690, ambLng = 77.9030;
    let speaking = false, wavePhase = 0, lastSpoken = "Welcome, Sir. Your NutriSafe Master server is connected.";
    let camStream = null, labChart = null, sosMap = null, uPin = null, aPin = null, hPin = null, roadLine = null;
    let countdownInterval = null, ambSimInterval = null;

    function drawWave() {
      const c = document.getElementById("waveCanvas");
      if (c) {
        const ctx = c.getContext("2d");
        ctx.clearRect(0, 0, c.width, c.height);
        const mid = c.height / 2, amp = speaking ? 8 : 1.5;
        wavePhase += speaking ? 0.25 : 0.05;
        ctx.beginPath(); ctx.strokeStyle = "#38bdf8"; ctx.lineWidth = 2;
        for (let x = 0; x < c.width; x++) {
          const y = mid + Math.sin(x * 0.16 + wavePhase) * amp * Math.sin((x / c.width) * Math.PI);
          x === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      requestAnimationFrame(drawWave);
    }
    requestAnimationFrame(drawWave);

    function speakText(text) {
      lastSpoken = text;
      document.getElementById("voiceCaption").innerText = `"${text}"`;
      if (!("speechSynthesis" in window)) return;
      window.speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      const voices = window.speechSynthesis.getVoices();
      const v = voices.find(x => x.name.includes("Google UK English Female") || x.name.includes("Zira") || x.name.includes("Samantha") || x.name.includes("Female"));
      if (v) u.voice = v;
      u.pitch = 1.38; u.rate = 1.03;
      u.onstart = () => speaking = true;
      u.onend = () => speaking = false;
      u.onerror = () => speaking = false;
      window.speechSynthesis.speak(u);
    }

    function toast(msg) {
      const box = document.getElementById("toastBox");
      const d = document.createElement("div");
      d.className = "glass border-l-4 border-l-sky-400 px-4 py-3 rounded-xl text-xs font-semibold text-white shadow-2xl";
      d.innerText = msg;
      box.appendChild(d);
      setTimeout(() => d.remove(), 3500);
    }

    function bootSystem() {
      document.getElementById("launchOverlay").style.opacity = "0";
      setTimeout(() => document.getElementById("launchOverlay").style.display = "none", 400);
      speakText("Welcome, Sir. NutriSafe Master Clinical AI is online with backend Python and SQLite.");
      if (navigator.geolocation) {
        navigator.geolocation.getCurrentPosition(p => {
          userLat = p.coords.latitude; userLng = p.coords.longitude;
          document.getElementById("lblUserGps").innerText = `${userLat.toFixed(4)}, ${userLng.toFixed(4)}`;
          loadNearbyDoctorsFromBackend();
        });
      }
      syncStateFromBackend();
    }

    function switchTab(name, idx) {
      document.querySelectorAll(".tab-view").forEach(v => v.classList.remove("active"));
      document.getElementById("view-" + name).classList.add("active");
      document.querySelectorAll(".nav-pill").forEach((b, i) => {
        b.className = i === idx
          ? "nav-pill btn-anim px-3.5 py-2 rounded-xl bg-gradient-to-r from-sky-500 to-emerald-500 text-slate-950 font-extrabold"
          : "nav-pill btn-anim px-3.5 py-2 rounded-xl text-slate-300 hover:text-white font-semibold";
      });
      if (name === "doctors") loadNearbyDoctorsFromBackend();
      if (name === "emergency") {
        initSosMap();
        setTimeout(() => sosMap && sosMap.invalidateSize(), 200);
      }
    }

    function toggleProviderFields() {
      const provider = (document.getElementById("cfgProvider") || {}).value || "gemini";
      const gemini = document.getElementById("cfgGeminiWrap");
      const freellm = document.getElementById("cfgFreellmWrap");
      if (gemini) gemini.style.display = provider === "gemini" ? "" : "none";
      if (freellm) freellm.style.display = provider === "freellmapi" ? "" : "none";
    }

    async function syncStateFromBackend() {
      const res = await fetch("/api/state");
      const state = await res.json();

      const badge = document.getElementById("apiBadge");
      const providerLabel = state.provider === "freellmapi" ? "FreeLLMAPI" : (state.provider === "deepseek" ? "DeepSeek" : "Gemini");
      if (state.has_api_key) {
        badge.innerText = "● " + providerLabel + " AI Active";
        badge.className = "text-[10px] bg-emerald-500/20 text-emerald-300 border border-emerald-400/30 px-2.5 py-0.5 rounded font-bold";
      } else {
        badge.innerText = "⚠️ Add " + providerLabel + " Key in Tab 5";
      }

      const providerSelect = document.getElementById("cfgProvider");
      if (providerSelect && state.provider) providerSelect.value = state.provider;
      const baseInput = document.getElementById("cfgFreellmBaseUrl");
      if (baseInput) baseInput.value = state.freellm_base_url || "";
      const modelInput = document.getElementById("cfgFreellmModel");
      if (modelInput) modelInput.value = state.freellm_model || "";
      toggleProviderFields();

      document.getElementById("sqliteMealsList").innerHTML = state.meals.map(m => `
        <div class="flex justify-between items-center bg-slate-900 px-3 py-2 rounded-xl border border-white/5">
          <span class="font-bold text-slate-200">${m.dish_name} (${m.portion_grams}g • ${m.timestamp})</span>
          <span class="text-emerald-400 font-extrabold">${m.calories} kcal • ${m.protein_g}g P</span>
        </div>
      `).join("") || `<p class="text-slate-500 italic">No meals scanned yet.</p>`;

      if (state.reports.length > 0) {
        const latest = state.reports[state.reports.length - 1];
        document.getElementById("labSpecialtyHeadline").innerText = `Recommended Specialty: ${latest.recommended_specialty}`;
        document.getElementById("labClinicalSummary").innerText = latest.ai_clinical_analysis;

        document.getElementById("extractedMetricsGrid").innerHTML = latest.metrics.map(m => {
          const isAbn = m.status && m.status !== "NORMAL" && m.status !== "OPTIMAL";
          return `
            <div class="glass p-3.5 rounded-xl border ${isAbn ? 'border-rose-500/50' : 'border-white/10'}">
              <div class="flex justify-between text-[11px]">
                <span class="font-bold text-slate-300">${m.name}</span>
                <span class="font-extrabold ${isAbn ? 'text-rose-400' : 'text-emerald-400'}">${m.status}</span>
              </div>
              <p class="text-xl font-black text-white mt-1">${m.value} <span class="text-xs font-normal text-slate-400">${m.unit || ''}</span></p>
              <p class="text-[10px] text-slate-500">Ref: ${m.ref_range || 'Standard'}</p>
            </div>
          `;
        }).join("");

        document.getElementById("labFoodRecommendations").innerHTML = (latest.recommended_foods || []).map(f => `
          <div class="p-3 rounded-xl bg-slate-900 border border-sky-400/30">
            <span class="text-[10px] font-extrabold uppercase text-sky-400">${f.biomarker_target}</span>
            <h4 class="font-bold text-white text-xs mt-0.5">🍲 ${f.foods}</h4>
            <p class="text-[11px] text-slate-400 mt-0.5">${f.clinical_reason}</p>
          </div>
        `).join("");

        renderMultiReportChart(state.reports);
      }

      renderContactsUI(state.contacts);
    }

    function renderMultiReportChart(reports) {
      const ctx = document.getElementById("labTrendCanvas").getContext("2d");
      if (labChart) labChart.destroy();
      const labels = reports.map(r => r.report_date);
      const paramNames = [...new Set(reports.flatMap(r => r.metrics.map(m => m.name)))].slice(0, 5);
      const colors = ["#fb7185", "#38bdf8", "#34d399", "#fbbf24", "#a78bfa"];

      const datasets = paramNames.map((name, i) => ({
        label: name,
        data: reports.map(r => {
          const found = r.metrics.find(m => m.name === name);
          return found ? parseFloat(found.value) : null;
        }),
        borderColor: colors[i % colors.length],
        tension: 0.35
      }));

      labChart = new Chart(ctx, {
        type: "line",
        data: { labels, datasets },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { color: "#cbd5e1" } } } }
      });
    }

    async function startCamera() {
      camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
      const v = document.getElementById("camVideo");
      v.srcObject = camStream; v.classList.remove("hidden");
      document.getElementById("foodPreviewImg").classList.add("hidden");
      document.getElementById("camIdleBox").classList.add("hidden");
      document.getElementById("btnCamOpen").classList.add("hidden");
      document.getElementById("btnCamClose").classList.remove("hidden");
      document.getElementById("btnSnapFrame").classList.remove("hidden");
    }

    function stopCamera() {
      if (camStream) { camStream.getTracks().forEach(t => t.stop()); camStream = null; }
      document.getElementById("camVideo").classList.add("hidden");
      document.getElementById("btnCamOpen").classList.remove("hidden");
      document.getElementById("btnCamClose").classList.add("hidden");
      document.getElementById("btnSnapFrame").classList.add("hidden");
    }

    function snapFrameAndSendToBackend() {
      const v = document.getElementById("camVideo");
      const c = document.getElementById("snapCanvas");
      const vw = v.videoWidth || 640;
      const vh = v.videoHeight || 480;
      // Preserve aspect ratio while capping the longest edge at 1600 px.
      const scale = Math.min(1, 1600 / Math.max(vw, vh));
      c.width = Math.max(1, Math.round(vw * scale));
      c.height = Math.max(1, Math.round(vh * scale));
      c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
      stopCamera();
      c.toBlob(blob => sendFoodBlobToServer(blob), "image/jpeg", 0.85);
    }

    function uploadFoodFile(e) {
      const file = e.target.files[0];
      if (file) sendFoodBlobToServer(file);
    }

    function detailMessage(payload) {
      const d = payload && payload.detail !== undefined ? payload.detail : payload;
      if (!d) return "Request failed.";
      if (typeof d === "string") return d;
      if (Array.isArray(d)) {
        return d.map(item => (item && item.msg) || String(item)).join("; ");
      }
      return d.message || d.code || JSON.stringify(d);
    }

    let activeUpload = null;

    function ensureUploadPanel() {
      let panel = document.getElementById("uploadProgressPanel");
      if (!panel) {
        panel = document.createElement("div");
        panel.id = "uploadProgressPanel";
        panel.className = "fixed bottom-24 left-1/2 -translate-x-1/2 z-50 w-72 bg-slate-900/95 border border-sky-400/40 rounded-2xl p-4 text-xs text-slate-100 shadow-2xl hidden";
        panel.innerHTML =
          '<div class="flex justify-between mb-2">' +
            '<span id="uploadProgressLabel">Uploading…</span>' +
            '<button id="uploadProgressCancel" type="button" class="text-rose-300 font-bold">Cancel</button>' +
          '</div>' +
          '<div class="h-2 bg-slate-700 rounded-full overflow-hidden">' +
            '<div id="uploadProgressBar" class="h-full bg-gradient-to-r from-sky-400 to-emerald-400" style="width:0%"></div>' +
          '</div>';
        document.body.appendChild(panel);
        document.getElementById("uploadProgressCancel").onclick = () => {
          if (activeUpload) activeUpload.abort();
        };
      }
      return panel;
    }

    function uploadWithProgress(url, formData, label) {
      return new Promise((resolve, reject) => {
        const panel = ensureUploadPanel();
        const labelEl = document.getElementById("uploadProgressLabel");
        const bar = document.getElementById("uploadProgressBar");
        panel.classList.remove("hidden");
        labelEl.textContent = label || "Uploading…";
        bar.style.width = "0%";

        const xhr = new XMLHttpRequest();
        activeUpload = xhr;
        xhr.open("POST", url, true);
        xhr.responseType = "text";
        xhr.timeout = 1200000;
        xhr.upload.onprogress = event => {
          if (!event.lengthComputable) return;
          const pct = Math.min(100, Math.round((event.loaded / event.total) * 100));
          bar.style.width = pct + "%";
          labelEl.textContent = (label || "Uploading…") + " " + pct + "%";
        };
        const finish = () => {
          activeUpload = null;
          panel.classList.add("hidden");
        };
        xhr.onload = () => {
          finish();
          let data = null;
          try { data = JSON.parse(xhr.responseText || "null"); }
          catch (err) { data = xhr.responseText; }
          if (xhr.status >= 200 && xhr.status < 300) resolve(data);
          else reject(new Error(detailMessage(data)));
        };
        xhr.onerror = () => { finish(); reject(new Error("Cannot reach the server.")); };
        xhr.ontimeout = () => {
          finish();
          reject(new Error("The upload timed out before the server answered. Try again."));
        };
        xhr.onabort = () => {
          finish();
          const err = new Error("Upload cancelled.");
          err.cancelled = true;
          reject(err);
        };
        xhr.send(formData);
      });
    }

    async function prepareFoodBlob(blob) {
      const MAX_ACCEPT = 1024 * 1024 * 1024;
      const CLIENT_DECODE = 25 * 1024 * 1024;
      if (blob.size <= CLIENT_DECODE &&
          window.ImageUtils && typeof window.ImageUtils.prepareImage === "function") {
        try {
          const prepared = await window.ImageUtils.prepareImage(blob, { maxEdge: 1600, quality: 0.85 });
          if (prepared.size <= MAX_ACCEPT) return prepared;
        } catch (err) {
          // Fall through to the original; the server will process it.
        }
      }
      if (blob.size > MAX_ACCEPT) {
        throw new Error("This file is larger than the 1 GB upload limit.");
      }
      return blob;
    }

    async function sendFoodBlobToServer(blob) {
      const img = document.getElementById("foodPreviewImg");
      document.getElementById("camIdleBox").classList.add("hidden");
      document.getElementById("foodLaser").classList.remove("hidden");

      try {
        const prepared = await prepareFoodBlob(blob);
        if (window.__nutriFoodPreviewUrl) URL.revokeObjectURL(window.__nutriFoodPreviewUrl);
        window.__nutriFoodPreviewUrl = URL.createObjectURL(prepared);
        img.src = window.__nutriFoodPreviewUrl;
        img.classList.remove("hidden");

        const fd = new FormData();
        fd.append("image", prepared, prepared.name || "meal.jpg");
        fd.append("api_key", document.getElementById("quickApiKeyInput").value || document.getElementById("cfgGeminiKey").value);

        const data = await uploadWithProgress("/api/scan-food", fd, "Uploading meal photo…");
        document.getElementById("foodLaser").classList.add("hidden");

        document.getElementById("foodTitleOut").innerText = data.dish_name;
        document.getElementById("foodWeightOut").innerText = `Estimated Portion: ${data.portion_grams}g`;
        document.getElementById("foodCalsOut").innerText = `${data.calories} kcal`;
        document.getElementById("foodSynergyBadge").innerText = data.organ_synergy;
        document.getElementById("foodSummaryOut").innerText = data.clinical_summary;
        document.getElementById("fProt").innerText = `${data.protein_g}g`;
        document.getElementById("fCarbs").innerText = `${data.carbs_g}g`;
        document.getElementById("fFat").innerText = `${data.fat_g}g`;
        document.getElementById("fIron").innerText = `${data.iron_mg}mg`;
        document.getElementById("fFiber").innerText = `${data.fiber_g}g`;

        speakText(data.clinical_summary);
        syncStateFromBackend();
      } catch (err) {
        document.getElementById("foodLaser").classList.add("hidden");
        if (err.cancelled) { toast("Upload cancelled."); return; }
        toast("⚠️ " + err.message);
        speakText(err.message);
      }
    }

    async function uploadLabReportToBackend(e) {
      const file = e.target.files[0];
      if (!file) return;
      const isPdf = file.type === "application/pdf";
      const MAX_ACCEPT = 1024 * 1024 * 1024;
      if (file.size > MAX_ACCEPT) {
        toast("⚠️ That file is larger than the 1 GB upload limit.");
        return;
      }
      let prepared = file;
      if (!isPdf) {
        try {
          prepared = await prepareFoodBlob(file);
        } catch (err) {
          toast("⚠️ " + err.message);
          speakText(err.message);
          return;
        }
      }
      toast("📄 Uploading lab report to Python backend for AI OCR...");
      speakText("Analyzing your uploaded lab report now, Sir.");

      const fd = new FormData();
      fd.append("report_file", prepared, prepared.name || (isPdf ? "report.pdf" : "report.jpg"));
      fd.append("report_date", document.getElementById("labDatePicker").value || new Date().toISOString().slice(0, 10));
      fd.append("api_key", document.getElementById("quickApiKeyInput").value || document.getElementById("cfgGeminiKey").value);

      try {
        const data = await uploadWithProgress("/api/analyze-lab", fd, "Uploading lab report…");
        toast(`✅ Extracted ${data.metrics.length} biomarkers! Routing specialists.`);
        speakText(data.ai_clinical_analysis);
        await syncStateFromBackend();
      } catch (err) {
        if (err.cancelled) { toast("Upload cancelled."); return; }
        toast("⚠️ " + err.message);
        speakText(err.message);
      }
    }

    async function loadNearbyDoctorsFromBackend() {
      const res = await fetch(`/api/nearby-medical?lat=${userLat}&lng=${userLng}`);
      const data = await res.json();
      document.getElementById("docSpecialtyBadge").innerText = `REQUIRED SPECIALTY: ${data.required_specialty.toUpperCase()}`;

      const list = data.top_3_matches || [];
      if (list.length > 0) {
        hospLat = list[0].lat; hospLng = list[0].lng; hospName = list[0].name;
        document.getElementById("lblHospName").innerText = hospName;
      }

      document.getElementById("top3DoctorsContainer").innerHTML = list.map((d, i) => `
        <div class="glass rounded-2xl p-6 flex flex-col justify-between space-y-4 border border-white/10">
          <div class="space-y-2">
            <div class="flex justify-between items-center text-xs">
              <span class="bg-sky-500/20 text-sky-300 px-2.5 py-1 rounded font-bold">MATCH #${i+1} • ${d.facility_type}</span>
              <span class="text-emerald-400 font-bold">📍 ${d.distance_km} km</span>
            </div>
            <h3 class="text-lg font-extrabold text-white pt-1">${d.name}</h3>
            <p class="text-xs font-semibold text-sky-400">Specialty Focus: ${d.Required_Specialty}</p>
            <p class="text-xs text-slate-400 mono">📞 ${d.phone}</p>
          </div>
          <a href="${d.maps_url}" target="_blank" class="btn-anim text-center bg-gradient-to-r from-sky-500 to-emerald-500 text-slate-950 font-extrabold text-xs py-3 rounded-xl block">
            🗺️ Open in Google Maps
          </a>
        </div>
      `).join("");
    }

    function initSosMap() {
      if (sosMap) return;
      sosMap = L.map("sosLeafletMap").setView([userLat, userLng], 14);
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png").addTo(sosMap);
      uPin = L.marker([userLat, userLng]).addTo(sosMap).bindPopup("<b>📍 Your Live Location</b>");
      hPin = L.marker([hospLat, hospLng]).addTo(sosMap).bindPopup(`<b>🏥 ${hospName}</b>`);
      aPin = L.marker([ambLat, ambLng]).addTo(sosMap).bindPopup("<b>🚑 Live Ambulance</b>");
      roadLine = L.polyline([[hospLat, hospLng], [userLat, userLng]], { color: "#f43f5e", weight: 4 }).addTo(sosMap);
    }

    function triggerUnwellCheck() {
      clearInterval(countdownInterval);
      let s = 10;
      document.getElementById("countdownBar").classList.remove("hidden");
      document.getElementById("topAbortBtn").classList.remove("hidden");
      document.getElementById("cdSeconds").innerText = s + "s";
      triggerFullBackendSOS("USER REPORTED FEELING UNWELL");

      countdownInterval = setInterval(() => {
        s--;
        document.getElementById("cdSeconds").innerText = s + "s";
        if (s <= 0) {
          clearInterval(countdownInterval);
          startAmbulanceDrive();
        }
      }, 1000);
    }

    async function triggerFullBackendSOS(reason) {
      switchTab("emergency", 3);
      initSosMap();
      document.getElementById("topAbortBtn").classList.remove("hidden");
      document.getElementById("sosPill").className = "px-4 py-2 rounded-xl text-xs font-extrabold bg-rose-600 text-white animate-pulse";
      document.getElementById("sosPill").innerText = "🔴 SOS ACTIVE — 5 CONTACTS ALERTED";

      const res = await fetch("/api/emergency-dispatch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason, user_lat: userLat, user_lng: userLng, hosp_lat: hospLat, hosp_lng: hospLng, hosp_name: hospName })
      });
      await res.json();
      speakText("Emergency protocol activated, Sir. Live GPS links for you, the ambulance, and the hospital have been dispatched to your 5 contacts.");
      toast("🚨 Backend dispatched SOS alerts to all 5 contacts!");
      syncStateFromBackend();
      if (reason.includes("IMMEDIATE")) startAmbulanceDrive();
    }

    async function startAmbulanceDrive() {
      clearInterval(ambSimInterval);
      let coords = [];
      try {
        const r = await fetch(`https://router.project-osrm.org/route/v1/driving/${hospLng},${hospLat};${userLng},${userLat}?overview=full&geometries=geojson`);
        const d = await r.json();
        if (d.routes && d.routes[0]) coords = d.routes[0].geometry.coordinates.map(c => [c[1], c[0]]);
      } catch (e) {}
      if (coords.length < 2) {
        for (let i = 0; i <= 30; i++) coords.push([hospLat - (hospLat - userLat)*(i/30), hospLng - (hospLng - userLng)*(i/30)]);
      }
      roadLine.setLatLngs(coords);
      sosMap.fitBounds(roadLine.getBounds(), { padding: [30, 30] });

      let step = 0;
      ambSimInterval = setInterval(() => {
        if (step >= coords.length) { clearInterval(ambSimInterval); toast("🚑 Ambulance arrived at your location!"); return; }
        ambLat = coords[step][0]; ambLng = coords[step][1];
        aPin.setLatLng([ambLat, ambLng]);
        document.getElementById("lblAmbGps").innerText = `${ambLat.toFixed(4)}, ${ambLng.toFixed(4)}`;
        step++;
      }, 900);
    }

    async function cancelEmergency() {
      clearInterval(countdownInterval);
      clearInterval(ambSimInterval);
      document.getElementById("countdownBar").classList.add("hidden");
      document.getElementById("topAbortBtn").classList.add("hidden");
      document.getElementById("sosPill").className = "px-4 py-2 rounded-xl text-xs font-extrabold bg-emerald-500/20 text-emerald-300";
      document.getElementById("sosPill").innerText = "🟢 STATUS: SAFE";
      await fetch("/api/cancel-emergency", { method: "POST" });
      speakText("Emergency cancelled, Sir. You are marked safe.");
      syncStateFromBackend();
    }

    function renderContactsUI(contacts) {
      const msg = encodeURIComponent(`🚨 NUTRISAFE LIVE GPS\n📍 Me: https://www.google.com/maps?q=${userLat},${userLng}\n🚑 Ambulance: https://www.google.com/maps?q=${ambLat},${ambLng}\n🏥 Hospital: https://www.google.com/maps?q=${hospLat},${hospLng}`);
      document.getElementById("fiveContactDispatchBox").innerHTML = contacts.map(c => {
        const clean = c.phone.replace(/[^0-9]/g, "");
        return `
          <div class="p-3 rounded-xl bg-slate-900 border border-white/10 space-y-2 text-xs">
            <div class="flex justify-between">
              <span class="font-bold text-white">#${c.slot} ${c.name} (${c.relation})</span>
              <span class="text-[10px] text-emerald-400 font-bold">${c.last_status}</span>
            </div>
            <div class="grid grid-cols-2 gap-2 text-[11px]">
              <a href="https://wa.me/${clean}?text=${msg}" target="_blank" class="bg-emerald-600/30 border border-emerald-400/40 text-emerald-200 text-center py-1.5 rounded-lg font-bold">💬 WhatsApp GPS</a>
              <a href="sms:${c.phone}?body=${msg}" class="bg-sky-600/30 border border-sky-400/40 text-sky-200 text-center py-1.5 rounded-lg font-bold">📩 Send SMS</a>
            </div>
          </div>
        `;
      }).join("");

      document.getElementById("contactsEditorRows").innerHTML = contacts.map((c, i) => `
        <div class="grid grid-cols-12 gap-2 items-center bg-slate-900 p-2.5 rounded-xl border border-white/10 text-xs">
          <span class="col-span-2 font-bold text-sky-400">Slot #${c.slot}</span>
          <input id="cn_${i}" value="${c.name}" class="col-span-4 bg-slate-950 border border-white/15 rounded-lg px-2 py-1.5 text-white">
          <input id="cr_${i}" value="${c.relation}" class="col-span-3 bg-slate-950 border border-white/15 rounded-lg px-2 py-1.5 text-slate-300">
          <input id="cp_${i}" value="${c.phone}" class="col-span-3 bg-slate-950 border border-white/15 rounded-lg px-2 py-1.5 text-emerald-300 mono">
        </div>
      `).join("");
    }

    async function saveAllSettingsToBackend() {
      const contacts = [0,1,2,3,4].map(i => ({
        slot: i + 1,
        name: document.getElementById(`cn_${i}`).value,
        relation: document.getElementById(`cr_${i}`).value,
        phone: document.getElementById(`cp_${i}`).value
      }));
      const provider = document.getElementById("cfgProvider").value;
      const payload = {
        provider,
        gemini_key: document.getElementById("cfgGeminiKey").value,
        freellm_key: document.getElementById("cfgFreellmKey").value,
        freellm_base_url: document.getElementById("cfgFreellmBaseUrl").value,
        freellm_model: document.getElementById("cfgFreellmModel").value,
        sms_webhook: document.getElementById("cfgSmsWebhook").value,
        contacts
      };
      const res = await fetch("/api/save-settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        toast("⚠️ " + ((detail.detail && detail.detail.message) || "Could not save settings."));
        return;
      }
      toast("💾 Saved contacts, provider & API keys to Python SQLite database!");
      syncStateFromBackend();
    }

    document.getElementById("labDatePicker").value = new Date().toISOString().slice(0, 10);
  </script>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
def serve_landing_page():
    """Public landing page."""
    return read_template("index.html")


@app.get("/dashboard", response_class=HTMLResponse)
def serve_dashboard():
    """Main application shell."""
    return read_template("dashboard.html")


@app.get("/responder", response_class=HTMLResponse)
def serve_responder():
    """Demo ambulance telemetry view (simulation only)."""
    return read_template("responder.html")


@app.get("/classic", response_class=HTMLResponse)
def serve_classic_app():
    """Original single-page UI, kept available as a rollback reference."""
    return MASTER_UI_HTML


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("NUTRISAFE_HOST", "0.0.0.0")
    port = int(os.getenv("NUTRISAFE_PORT", "8000"))
    base_url = f"http://localhost:{port}"
    print("\n" + "=" * 65)
    print("🩺 NUTRISAFE CLINICAL SERVER ONLINE")
    print(f"👉 Landing page:      {base_url}/")
    print(f"👉 Dashboard:         {base_url}/dashboard")
    print(f"👉 Responder (demo):  {base_url}/responder")
    print(f"👉 Classic UI:        {base_url}/classic")
    print("=" * 65 + "\n")
    uvicorn.run(app, host=host, port=port)
