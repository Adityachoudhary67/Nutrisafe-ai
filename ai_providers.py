"""NutriSafe AI provider layer.

Single place where model IDs, credentials, timeouts, retries and provider
errors are defined. The FastAPI endpoints never talk to a provider directly.

Design rules
------------
* **No credential ever leaves this module.** Keys are read from the
  environment (resolved by the caller) and are redacted out of every message
  that can reach a client or a log line.
* **No silent substitution.** If the configured model is missing, the request
  fails with ``model_unavailable`` and the model ID that was used. We never
  fall back to a different model behind the caller's back.
* **Structured errors.** Every failure becomes an :class:`AIError` carrying an
  HTTP status, a stable ``code`` and a human message, so the API layer can map
  it to a response without string matching.
* **One JSON contract.** Both providers return a ``dict`` parsed from the
  model output; the caller validates the shape.

Environment variables
---------------------
===============================  ==========================================
``NUTRISAFE_AI_PROVIDER``        ``gemini`` (default), ``deepseek`` or ``freellmapi``
``GEMINI_API_KEY``               Google AI Studio key
``GEMINI_MODEL``                 default ``gemini-3.8-flash``
``GEMINI_API_MODE``              ``generate_content`` (default) or
                                 ``interactions`` (Google Interactions API)
``GEMINI_TIMEOUT_SECONDS``       per-attempt timeout, default 45
``GEMINI_MAX_ATTEMPTS``          total attempts incl. retries, default 3
``NUTRISAFE_AI_BUDGET_SECONDS``  hard ceiling for one request, default 70
``NUTRISAFE_AI_PROBE_TTL_SECONDS`` cache for the key/model probe, default 120
``DEEPSEEK_API_KEY``             DeepSeek API key
``DEEPSEEK_MODEL``               default ``deepseek-chat``
``DEEPSEEK_BASE_URL``            default ``https://api.deepseek.com/v1``
``DEEPSEEK_TIMEOUT_SECONDS``     per-attempt timeout, default 45
``DEEPSEEK_VISION``              ``0`` (default) / ``1`` - see note below
``FREELLM_API_KEY``              FreeLLMAPI Bearer token (required)
``FREELLM_BASE_URL``             default ``http://127.0.0.1:3001/v1``
``FREELLM_MODEL``                default ``auto``
``FREELLM_TIMEOUT_SECONDS``      per-attempt timeout, default 45
``FREELLM_MAX_ATTEMPTS``         total attempts incl. retries, default 3
===============================  ==========================================

The total budget must stay below the browser timeout configured in
``static/js/api.js`` (90 s for a scan), otherwise the client would give up
while the server is still retrying. Google also rejects a manually set
deadline shorter than 10 s, so the last attempt inside an almost-expired
budget is skipped instead of being sent.

DeepSeek note: the official DeepSeek Chat API is a text API. Image and PDF
analysis therefore requires a vision-capable provider. With ``DEEPSEEK_VISION=0``
(the default) uploads are refused with ``provider_no_vision`` rather than being
sent to an endpoint that cannot read them. Setting ``DEEPSEEK_VISION=1`` sends
OpenAI-style image parts and surfaces whatever the endpoint replies.

Nothing in this module is a production mock: if a provider cannot answer, the
caller receives an error, never invented content.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

log = logging.getLogger("nutrisafe.ai")

try:  # pragma: no cover - exercised through the dependency check
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types as genai_types

    GENAI_INSTALLED = True
except Exception:  # ImportError, or a broken install
    genai = None
    genai_errors = None
    genai_types = None
    GENAI_INSTALLED = False

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_FREELLM_MODEL = "auto"
DEFAULT_FREELLM_BASE_URL = "http://127.0.0.1:3001/v1"
SUPPORTED_PROVIDERS = ("gemini", "deepseek", "freellmapi")
SUPPORTED_API_MODES = ("generate_content", "interactions")
RETRYABLE_HTTP_STATUS = (408, 429, 500, 502, 503, 504)
# Google rejects a manually set deadline shorter than this, so a nearly-expired
# budget must stop retrying rather than send a request that is doomed to 400.
MIN_ATTEMPT_TIMEOUT = 10.0

_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z]{20,}")

# Values chosen in the Settings panel. They take precedence over the
# environment so a provider can be switched without restarting the server.
# Empty strings mean "fall back to the environment / built-in default".
_RUNTIME = {
    "provider": "",
    "freellm_base_url": "",
    "freellm_model": "",
    "freellm_api_key": "",
}


def set_runtime_config(
    *,
    provider: str | None = None,
    freellm_base_url: str | None = None,
    freellm_model: str | None = None,
    freellm_api_key: str | None = None,
) -> None:
    """Apply Settings values without mutating the process environment.

    Only non-empty, recognised values are kept; passing ``""`` clears an
    override and restores the environment/default behaviour. Credentials are
    never logged or returned by any public function.
    """
    if provider is not None:
        candidate = (provider or "").strip().lower()
        _RUNTIME["provider"] = candidate if candidate in SUPPORTED_PROVIDERS else ""
    if freellm_base_url is not None:
        _RUNTIME["freellm_base_url"] = (freellm_base_url or "").strip().rstrip("/")
    if freellm_model is not None:
        _RUNTIME["freellm_model"] = (freellm_model or "").strip()
    if freellm_api_key is not None:
        _RUNTIME["freellm_api_key"] = (freellm_api_key or "").strip()


def clear_runtime_config() -> None:
    """Drop every Settings override (used by tests and a hard reset)."""
    for key in _RUNTIME:
        _RUNTIME[key] = ""


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        raw = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, raw))


def _env_bool(name: str) -> bool:
    return (os.getenv(name, "") or "").strip().lower() in ("1", "true", "yes", "on")


def redact(text: str, secrets: tuple = ()) -> str:
    """Strip credential-shaped material out of a provider message.

    Applied to every string that is stored, logged or returned to a client.
    """
    if not text:
        return ""
    cleaned = str(text)
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    return _KEY_PATTERN.sub("***", cleaned)


# ---------------------------------------------------------------------------
# Structured errors
# ---------------------------------------------------------------------------
class AIError(Exception):
    """A provider failure that is safe to describe to a client."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        provider: str = "",
        model: str = "",
        hint: str = "",
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        self.provider = provider
        self.model = model
        self.hint = hint

    @property
    def http_status(self) -> int:
        return self.status

    def as_detail(self) -> dict:
        """JSON body for an HTTPException ``detail`` (never has a key)."""
        detail = {
            "code": self.code,
            "message": self.message,
            "provider": self.provider,
            "model": self.model,
        }
        if self.hint:
            detail["hint"] = self.hint
        detail["retryable"] = bool(self.retryable)
        return detail

    def __str__(self) -> str:  # pragma: no cover - display only
        return f"{self.code}: {self.message}"


# ---------------------------------------------------------------------------
# Configuration readers
# ---------------------------------------------------------------------------
def provider_name() -> str:
    if _RUNTIME["provider"]:
        return _RUNTIME["provider"]
    name = _env_str("NUTRISAFE_AI_PROVIDER", "gemini").lower()
    return name if name in SUPPORTED_PROVIDERS else "gemini"


def api_mode() -> str:
    mode = _env_str("GEMINI_API_MODE", "generate_content").lower()
    return mode if mode in SUPPORTED_API_MODES else "generate_content"


def model_name(provider: str | None = None) -> str:
    which = provider or provider_name()
    if which == "deepseek":
        return _env_str("DEEPSEEK_MODEL", DEFAULT_DEEPSEEK_MODEL)
    if which == "freellmapi":
        return freellm_model()
    return _env_str("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)


def supports_vision(provider: str | None = None) -> bool:
    which = provider or provider_name()
    if which == "gemini":
        return True
    if which == "freellmapi":
        return True
    # DeepSeek: text API unless the operator explicitly enables image parts.
    return _env_bool("DEEPSEEK_VISION")


def timeout_seconds(provider: str | None = None) -> int:
    which = provider or provider_name()
    if which == "deepseek":
        name = "DEEPSEEK_TIMEOUT_SECONDS"
    elif which == "freellmapi":
        name = "FREELLM_TIMEOUT_SECONDS"
    else:
        name = "GEMINI_TIMEOUT_SECONDS"
    return _env_int(name, 45, 5, 300)


def total_budget_seconds() -> int:
    """Hard ceiling for one analysis request, including every retry.

    Kept below the browser timeout (90 s for a scan) so the client always
    receives a structured JSON error instead of a dropped connection.
    """
    return _env_int("NUTRISAFE_AI_BUDGET_SECONDS", 70, 10, 300)


def max_attempts() -> int:
    # Providers under load answer 5xx within a few seconds, so an extra cheap
    # attempt converts a flaky503 into a successful analysis.
    which = provider_name()
    if which == "deepseek":
        return _env_int("DEEPSEEK_MAX_ATTEMPTS", 3, 1, 5)
    elif which == "freellmapi":
        return _env_int("FREELLM_MAX_ATTEMPTS", 3, 1, 5)
    else:  # gemini
        return _env_int("GEMINI_MAX_ATTEMPTS", 3, 1, 5)


def deepseek_base_url() -> str:
    return _env_str("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL).rstrip("/")


def freellm_base_url() -> str:
    """Base URL for the FreeLLMAPI (OpenAI-compatible) endpoint."""
    return (_RUNTIME["freellm_base_url"]
            or _env_str("FREELLM_BASE_URL", DEFAULT_FREELLM_BASE_URL)).rstrip("/")


def freellm_model() -> str:
    return _RUNTIME["freellm_model"] or _env_str("FREELLM_MODEL", DEFAULT_FREELLM_MODEL)


def freellm_api_key() -> str:
    """Read the FreeLLMAPI Bearer token (Settings first, then environment)."""
    if provider_name() == "freellmapi":
        return _RUNTIME["freellm_api_key"] or (os.getenv("FREELLM_API_KEY") or "").strip()
    return ""


def describe(key_configured: bool) -> dict:
    """Credential-free description of the active AI configuration."""
    which = provider_name()
    return {
        "provider": which,
        "model": model_name(which),
        "api_mode": api_mode() if which == "gemini" else "chat_completions",
        "package_installed": GENAI_INSTALLED,
        "key_configured": bool(key_configured),
        "vision_supported": supports_vision(which),
        "timeout_seconds": timeout_seconds(which),
        "max_attempts": max_attempts(),
        "budget_seconds": total_budget_seconds(),
    }


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------
def parse_json(text: str, *, provider: str, model: str) -> dict:
    """Parse model output into a dict, tolerating fenced/leading prose."""
    if not text or not text.strip():
        raise AIError(
            502, "ai_empty_response",
            "The model returned an empty response. Nothing was analysed or saved.",
            provider=provider, model=model, retryable=True,
        )
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", candidate)
        candidate = re.sub(r"\s*```$", "", candidate).strip()

    for attempt in range(3):
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        # Recover the outermost object if the model wrapped it in prose.
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            break
        candidate = candidate[start:end + 1]
        _ = attempt

    raise AIError(
        502, "ai_invalid_response",
        "The model returned something that is not valid JSON, so it was discarded "
        "instead of being shown as an analysis. Please retry.",
        provider=provider, model=model, retryable=True,
    )


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------
_NETWORK_ERRORS = (
    ConnectionError,
    TimeoutError,
    OSError,
    urllib.error.URLError,
)


def _classify_status(status: int, text: str, provider: str, model: str) -> AIError:
    lowered = text.lower()
    if status in (401, 403):
        return AIError(
            401, "invalid_api_key",
            "The AI provider rejected the API key. Check it in Settings, or create a "
            "new one in the provider console.",
            provider=provider, model=model,
        )
    if status == 404 or "not_found" in lowered or "no longer available" in lowered:
        env_name = {
            "gemini": "GEMINI_MODEL",
            "deepseek": "DEEPSEEK_MODEL",
            "freellmapi": "FREELLM_MODEL",
        }.get(provider, "GEMINI_MODEL")
        return AIError(
            503, "model_unavailable",
            f"The configured model '{model}' is not available to this key or API version. "
            f"Set {env_name} to a model this key may use. The app will not substitute "
            "another model automatically.",
            provider=provider, model=model,
            hint="Run GET /api/ai-status to probe the model, or check the provider's model list.",
        )
    if status == 429:
        hint = ""
        match = re.search(r"retry in\s+([0-9hms.]+)", text, re.IGNORECASE)
        if match:
            hint = f" The provider says to retry in {match.group(1).rstrip('. ')}."
        elif "per day" in lowered or "daily" in lowered:
            hint = (" The configured model has a per-day free-tier allowance; try again "
                    "after it resets, raise GEMINI_MAX_ATTEMPTS only for transient errors, "
                    "or use a billed key.")
        return AIError(
            429, "quota_exceeded",
            "The provider rate limit or quota was reached. Wait before retrying - "
            "nothing was analysed or saved." + hint,
            provider=provider, model=model, retryable=True,
        )
    if status in (408, 500, 502, 503, 504):
        return AIError(
            502, "upstream_unavailable",
            "The AI provider is temporarily unavailable. Please retry shortly.",
            provider=provider, model=model, retryable=True,
        )
    if status == 400 and "deadline" in lowered:
        # Raised when the per-request deadline we set was too short to run.
        return AIError(
            504, "ai_timeout",
            "The request deadline expired before the model answered. Nothing was "
            "analysed or saved; please retry.",
            provider=provider, model=model, retryable=True,
        )
    if status == 400 and any(token in lowered for token in ("safety", "prohibited", "blocked", "harm_category")):
        return AIError(
            422, "content_blocked",
            "The provider refused this content under its safety policy, so nothing was "
            "analysed or saved.",
            provider=provider, model=model,
        )
    return AIError(
        502, "ai_error",
        f"The AI provider rejected the request (HTTP {status}): {text}".strip(),
        provider=provider, model=model,
    )


def _classify_exception(exc: Exception, provider: str, model: str, key: str = "") -> AIError:
    """Map any provider exception to a stable, credential-free AIError."""
    text = redact(str(getattr(exc, "message", None) or exc), (key,))
    status = getattr(exc, "code", None)
    if isinstance(status, int):
        return _classify_status(status, text, provider, model)

    if isinstance(exc, _NETWORK_ERRORS):
        return AIError(
            504, "ai_timeout" if "timeout" in text.lower() else "ai_network",
            "Could not reach the AI provider (network error or timeout). Check the "
            "server's internet connection and retry.",
            provider=provider, model=model, retryable=True,
        )
    if any(token in type(exc).__name__.lower() for token in ("timeout", "connect", "read", "socket")):
        return AIError(
            504, "ai_timeout",
            "Could not reach the AI provider before the timeout. Retry, or raise "
            "GEMINI_TIMEOUT_SECONDS if this keeps happening.",
            provider=provider, model=model, retryable=True,
        )
    return AIError(
        502, "ai_error",
        f"Unexpected AI provider failure: {redact(text, (key,))[:300]}",
        provider=provider, model=model, retryable=True,
    )


# ---------------------------------------------------------------------------
# Google Gemini
# ---------------------------------------------------------------------------
def _gemini_http_options(timeout: int | None = None):
    return genai_types.HttpOptions(
        timeout=int((timeout or timeout_seconds("gemini")) * 1000),
        # Our own retry loop owns the backoff, so the SDK does not multiply it.
        retry_options=genai_types.HttpRetryOptions(
            attempts=1, http_status_codes=list(RETRYABLE_HTTP_STATUS)
        ),
    )


def _gemini_client(key: str, timeout: int | None = None):
    return genai.Client(api_key=key, http_options=_gemini_http_options(timeout))


def _gemini_contents(parts: list) -> list:
    contents = []
    for part in parts:
        kind = part.get("type")
        if kind == "text":
            contents.append(part.get("text", ""))
        else:
            contents.append(
                genai_types.Part.from_bytes(
                    data=part["data"], mime_type=part.get("mime", "application/octet-stream")
                )
            )
    return contents


def _call_generate_content(key: str, parts: list, system: str | None, model: str,
                           timeout: int | None = None) -> str:
    client = _gemini_client(key, timeout)
    config = genai_types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0.2,
        system_instruction=system or None,
    )
    response = client.models.generate_content(
        model=model, contents=_gemini_contents(parts), config=config
    )
    try:
        text = response.text
    except Exception as exc:  # blocked / empty candidates
        raise _classify_exception(exc, "gemini", model, key)
    if not text:
        raise AIError(
            502, "ai_empty_response",
            "The model returned no content (possibly blocked or truncated). "
            "Nothing was analysed or saved.",
            provider="gemini", model=model, retryable=True,
        )
    return text


def _call_interactions(key: str, parts: list, system: str | None, model: str,
                       timeout: int | None = None) -> str:
    """Google Interactions API (``client.interactions.create``).

    Opt-in via ``GEMINI_API_MODE=interactions``. The response is read from
    ``output_text``; if the API returns something else, a clear
    ``ai_invalid_response`` is raised rather than guessing.
    """
    client = _gemini_client(key, timeout)
    payload = []
    for part in parts:
        kind = part.get("type")
        if kind == "text":
            payload.append({"type": "text", "text": part.get("text", "")})
        elif kind == "image":
            payload.append({"type": "image", "data": part["data"], "mime_type": part.get("mime", "image/jpeg")})
        else:
            payload.append({
                "type": "document",
                "data": part["data"],
                "mime_type": part.get("mime", "application/pdf"),
            })

    response = client.interactions.create(
        model=model,
        input=payload,
        system_instruction=system or None,
        response_mime_type="application/json",
        stream=False,
    )

    status = getattr(response, "status", "")
    if status and str(status).lower() not in ("completed", "succeeded", "ok", ""):
        errors = getattr(response, "errors", None) or []
        detail = "; ".join(
            redact(getattr(err, "message", None) or str(err), (key,)) for err in errors
        )
        raise AIError(
            502, "ai_error",
            f"Interactions API finished with status '{status}'"
            + (f": {detail}" if detail else "") + ".",
            provider="gemini", model=model,
        )

    text = getattr(response, "output_text", None)
    if not text:
        raise AIError(
            502, "ai_invalid_response",
            "The Interactions API returned no readable output. Set GEMINI_API_MODE="
            "generate_content and retry if this persists.",
            provider="gemini", model=model, retryable=True,
            hint="GEMINI_API_MODE=generate_content",
        )
    return text


# ---------------------------------------------------------------------------
# DeepSeek (OpenAI-compatible chat completions)
# ---------------------------------------------------------------------------
def _openai_messages(provider: str, parts: list, system: str | None) -> list:
    """Build OpenAI-compatible chat messages for DeepSeek / FreeLLMAPI.

    Images use the standard ``image_url`` data-URL part. PDFs use the OpenAI
    ``file`` part for FreeLLMAPI; DeepSeek keeps refusing documents because its
    Chat API has no document part.
    """
    messages = []
    if system:
        messages.append({"role": "system", "content": system})

    has_media = any(p.get("type") in ("image", "document") for p in parts)
    if has_media and not supports_vision(provider):
        raise AIError(
            400, "provider_no_vision",
            f"{provider} is configured as text-only, so it cannot read a photo or PDF. "
            "Use the gemini provider for uploads, or enable image parts for this "
            "provider if its endpoint accepts them.",
            provider=provider, model=model_name(provider),
            hint="NUTRISAFE_AI_PROVIDER=gemini for image/PDF analysis",
        )

    contents: list = []
    for part in parts:
        kind = part.get("type")
        if kind == "text":
            contents.append({"type": "text", "text": part.get("text", "")})
        elif kind == "image":
            encoded = base64.b64encode(part["data"]).decode("ascii")
            mime = part.get("mime", "image/jpeg")
            contents.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}"},
            })
        elif kind == "document":
            if provider != "freellmapi":
                raise AIError(
                    400, "provider_no_vision",
                    f"{provider} cannot read PDF uploads. Use the gemini provider for PDF "
                    "lab reports, or convert the report to an image first.",
                    provider=provider, model=model_name(provider),
                    hint="NUTRISAFE_AI_PROVIDER=gemini for PDF analysis",
                )
            encoded = base64.b64encode(part["data"]).decode("ascii")
            mime = part.get("mime", "application/pdf")
            contents.append({
                "type": "file",
                "file": {
                    "filename": part.get("filename") or "report.pdf",
                    "file_data": f"data:{mime};base64,{encoded}",
                },
            })

    if not contents:
        contents.append({"type": "text", "text": ""})
    messages.append({"role": "user", "content": contents if len(contents) > 1 else contents[0]})
    return messages


def _deepseek_messages(key: str, parts: list, system: str | None) -> list:
    """Backwards-compatible wrapper used by the DeepSeek call path."""
    return _openai_messages("deepseek", parts, system)


def _encode_json_body(payload: dict) -> bytes:
    """Serialise once with compact separators.

    The provider body can contain a base64 image, so avoiding pretty-printed
    whitespace and a second full-size string copy keeps peak memory lower.
    """
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _call_deepseek(key: str, parts: list, system: str | None, model: str,
                   timeout: int | None = None) -> str:
    url = deepseek_base_url() + "/chat/completions"
    payload = {
        "model": model,
        "messages": _deepseek_messages(key, parts, system),
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    body = _encode_json_body(payload)
    # The encoded bytes are the only copy the request needs from here on.
    del payload
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "User-Agent": "NutriSafeAI/1.0",
        },
        method="POST",
    )
    budget = timeout or timeout_seconds("deepseek")
    try:
        with urllib.request.urlopen(request, timeout=budget) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:800]
        except Exception:
            detail = str(exc)
        raise _classify_status(exc.code, redact(detail, (key,)), "deepseek", model)
    except Exception as exc:
        raise _classify_exception(exc, "deepseek", model, key)

    try:
        text = payload["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise AIError(
            502, "ai_invalid_response",
            "DeepSeek returned an unexpected response shape, so it was discarded. "
            "Nothing was analysed or saved.",
            provider="deepseek", model=model, retryable=True,
        )
    if isinstance(text, list):  # some gateways return content parts
        text = "".join(
            block.get("text", "") for block in text if isinstance(block, dict)
        )
    if not text:
        raise AIError(
            502, "ai_empty_response",
            "DeepSeek returned an empty response. Please retry.",
            provider="deepseek", model=model, retryable=True,
        )
    return text


def _call_freellmapi(key: str, parts: list, system: str | None, model: str,
                     timeout: int | None = None) -> str:
    """Call FreeLLMAPI's chat completions endpoint."""
    url = freellm_base_url() + "/chat/completions"
    payload = {
        "model": model,
        "messages": _openai_messages("freellmapi", parts, system),
        "temperature": 0.2,
    }
    body = _encode_json_body(payload)
    # Drop the message tree (and its base64 strings) before the network call.
    del payload
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "User-Agent": "NutriSafeAI/1.0",
        },
        method="POST",
    )
    budget = timeout or timeout_seconds("freellmapi")
    try:
        with urllib.request.urlopen(request, timeout=budget) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:800]
        except Exception:
            detail = str(exc)
        raise _classify_status(exc.code, redact(detail, (key,)), "freellmapi", model)
    except Exception as exc:
        raise _classify_exception(exc, "freellmapi", model, key)

    try:
        text = payload["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise AIError(
            502, "ai_invalid_response",
            "FreeLLMAPI returned an unexpected response shape, so it was discarded. "
            "Nothing was analysed or saved.",
            provider="freellmapi", model=model, retryable=True,
        )
    if isinstance(text, list):  # some gateways return content parts
        text = "".join(
            block.get("text", "") for block in text if isinstance(block, dict)
        )
    if not text:
        raise AIError(
            502, "ai_empty_response",
            "FreeLLMAPI returned an empty response. Please retry.",
            provider="freellmapi", model=model, retryable=True,
        )
    return text


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------
def generate_json(
    key: str,
    parts: list,
    *,
    system: str | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> dict:
    """Run one structured (JSON) analysis request against the active provider.

    ``parts`` is a list of ``{"type": "text"|"image"|"document", ...}``
    dictionaries. Retries are applied only to retryable failures (timeouts,
    429, 5xx) - a rejected key or a missing model fails immediately.
    """
    which = provider or provider_name()
    if not key:
        raise AIError(
            503, "ai_unavailable",
            "No AI API key is configured, so real analysis cannot run.",
            provider=which, model=model or model_name(which),
        )
    if which == "gemini" and not GENAI_INSTALLED:
        raise AIError(
            503, "ai_unavailable",
            "The google-genai package is not installed on this server.",
            provider=which, model=model_name(which),
        )

    model_id = model or model_name(which)
    attempts = max_attempts()
    last_error: AIError | None = None

    # One hard deadline for the whole request (attempts + backoff) so the
    # browser always gets JSON rather than a dropped connection.
    deadline = time.monotonic() + total_budget_seconds()
    retry_reserve = 8.0

    for attempt in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining < MIN_ATTEMPT_TIMEOUT:
            break
        # Leave part of the budget for a retry when one is still possible.
        usable = remaining - (retry_reserve if attempt < attempts - 1 else 0.0)
        if usable < MIN_ATTEMPT_TIMEOUT:
            usable = remaining
        attempt_timeout = int(min(float(timeout_seconds(which)), usable))
        if attempt_timeout < MIN_ATTEMPT_TIMEOUT:
            break
        try:
            if which == "deepseek":
                raw = _call_deepseek(key, parts, system, model_id, attempt_timeout)
            elif which == "freellmapi":
                raw = _call_freellmapi(key, parts, system, model_id, attempt_timeout)
            elif api_mode() == "interactions":
                raw = _call_interactions(key, parts, system, model_id, attempt_timeout)
            else:
                raw = _call_generate_content(key, parts, system, model_id, attempt_timeout)
            return parse_json(raw, provider=which, model=model_id)
        except AIError as err:
            if not err.retryable or attempt == attempts - 1:
                raise
            last_error = err
        except Exception as exc:  # defensive: everything becomes an AIError
            classified = _classify_exception(exc, which, model_id, key)
            if not classified.retryable or attempt == attempts - 1:
                raise classified from exc
            last_error = classified
        if last_error:
            log.info(
                "AI retry %s/%s after %s (%s)",
                attempt + 2, attempts, last_error.code, which,
            )
            time.sleep(min(0.6 * (attempt + 1), max(0.0, deadline - time.monotonic())))

    if last_error:
        raise last_error
    raise AIError(
        504, "ai_timeout",
        "The analysis used its full time budget without completing. Nothing was "
        "analysed or saved; please retry.",
        provider=which, model=model_id, retryable=True,
    )


def verify_key(key: str, provider: str | None = None) -> dict:
    """Check that a key (and the configured model) exist. Never spends tokens.

    Returns a dict with ``ok``/``valid``/``code``/``message`` - HTTP 200 by
    design so the dashboard can render a precise explanation.
    """
    which = provider or provider_name()
    model_id = model_name(which)
    if not key:
        return {
            "ok": False, "valid": False, "code": "no_key",
            "message": "No API key is configured. Paste one and save it first.",
        }
    if which == "gemini" and not GENAI_INSTALLED:
        return {
            "ok": False, "valid": False, "code": "ai_unavailable",
            "message": "The google-genai package is not installed on this server.",
        }

    try:
        probe(key, which)
    except AIError as err:
        if err.code == "invalid_api_key":
            label = "Google" if which == "gemini" else ("FreeLLMAPI" if which == "freellmapi" else "DeepSeek")
            return {
                "ok": False, "valid": False, "code": "invalid_key",
                "message": f"{label} rejected this key ({err.code}). Create a new key in "
                           "the provider console and paste it again.",
            }
        if err.code == "model_unavailable":
            return {
                "ok": False, "valid": False, "code": "model_unavailable",
                "message": err.message,
            }
        return {
            "ok": False, "valid": False, "code": err.code, "message": err.message,
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "ok": False, "valid": False, "code": "verify_failed",
            "message": redact(str(exc), (key,))[:300],
        }

    return {
        "ok": True, "valid": True, "code": "valid",
        "message": f"{which} accepted this key and the model '{model_id}' is available. "
                   "Live AI analysis is active.",
    }


def probe(key: str, provider: str | None = None) -> dict:
    """Probe key validity + model availability without spending tokens."""
    which = provider or provider_name()
    model_id = model_name(which)

    if not key:
        raise AIError(
            503, "ai_unavailable", "No API key is configured.",
            provider=which, model=model_id,
        )

    if which == "deepseek":
        request = urllib.request.Request(
            deepseek_base_url() + "/models",
            headers={"Authorization": f"Bearer {key}", "User-Agent": "NutriSafeAI/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds("deepseek")) as response:
                payload = json.loads(response.read().decode("utf-8"))
            ids = [m.get("id") for m in payload.get("data", []) if isinstance(m, dict)]
        except urllib.error.HTTPError as exc:
            body = redact((exc.read().decode("utf-8", "replace")[:400] if hasattr(exc, "read") else str(exc)), (key,))
            raise _classify_status(exc.code, body, "deepseek", model_id)
        except Exception as exc:
            raise _classify_exception(exc, "deepseek", model_id, key)

        available = (not ids) or model_id in ids
        if not available:
            raise AIError(
                503, "model_unavailable",
                f"DeepSeek returned no model named '{model_id}'. Set DEEPSEEK_MODEL to one "
                f"of the available models (e.g. {', '.join(ids[:5]) or 'deepseek-chat'}).",
                provider="deepseek", model=model_id,
            )
        return {
            "provider": which, "model": model_id, "available": True,
            "detail": f"Key accepted; '{model_id}' is available.",
        }

    if which == "freellmapi":
        request = urllib.request.Request(
            freellm_base_url() + "/models",
            headers={"Authorization": f"Bearer {key}", "User-Agent": "NutriSafeAI/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds("freellmapi")) as response:
                payload = json.loads(response.read().decode("utf-8"))
            ids = [m.get("id") for m in payload.get("data", []) if isinstance(m, dict)]
        except urllib.error.HTTPError as exc:
            body = redact((exc.read().decode("utf-8", "replace")[:400] if hasattr(exc, "read") else str(exc)), (key,))
            raise _classify_status(exc.code, body, "freellmapi", model_id)
        except Exception as exc:
            raise _classify_exception(exc, "freellmapi", model_id, key)

        available = (not ids) or model_id in ids
        if not available:
            raise AIError(
                503, "model_unavailable",
                f"FreeLLMAPI returned no model named '{model_id}'. Set FREELLM_MODEL to one "
                f"of the available models (e.g. {', '.join(ids[:5]) or 'freellmapi-model'}).",
                provider="freellmapi", model=model_id,
            )
        return {
            "provider": which, "model": model_id, "available": True,
            "detail": f"Key accepted; '{model_id}' is available.",
        }

    if not GENAI_INSTALLED:
        raise AIError(
            503, "ai_unavailable",
            "The google-genai package is not installed on this server.",
            provider=which, model=model_id,
        )

    try:
        client = _gemini_client(key)
        client.models.get(model=model_id)
    except Exception as exc:
        raise _classify_exception(exc, which, model_id, key) from exc

    return {
        "provider": which, "model": model_id, "available": True,
        "detail": f"Key accepted; '{model_id}' is available.",
    }
