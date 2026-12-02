"""NutriSafe AI provider, schema and analysis tests.

Run with:
    python -m unittest discover -s tests -v

Isolated tests: the provider is mocked, so these never spend quota and never
touch the network. Live behaviour is covered by the optional
``NUTRISAFE_BASE_URL`` smoke test in ``test_api.py``.
"""

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ai_providers as providers  # noqa: E402
import nutrisafeee as app_module  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from starlette.datastructures import UploadFile  # noqa: E402
from fixtures import jpeg_bytes, pdf_bytes, png_bytes  # noqa: E402

PNG_BYTES = png_bytes()
JPEG_BYTES = jpeg_bytes()
PDF_BYTES = pdf_bytes()


def make_upload(content=PNG_BYTES, content_type="image/png", filename="meal.png"):
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers={"content-type": content_type},
    )


def valid_food_payload():
    return {
        "food_items": [{"name": "Vegetable khichdi", "portion_grams": 310}],
        "estimated_calories": 415,
        "macronutrients": {"protein_g": 14.2, "carbohydrates_g": 62.5,
                           "fat_g": 9.1, "fiber_g": 7.4},
        "ingredients": ["rice", "moong dal", "carrot", "ghee"],
        "nutritional_summary": "A balanced rice and lentil bowl with vegetables.",
        "recommendations": ["Add a side salad for extra fibre."],
        "confidence": 0.86,
    }


def valid_lab_payload():
    return {
        "metrics": [
            {"name": "Haemoglobin", "value": "11.2", "unit": "g/dL",
             "ref_range": "13.0-17.0", "status": "LOW", "out_of_range": True},
            {"name": "Platelets", "value": 185, "unit": "10^3/uL",
             "ref_range": "150-450", "status": "NORMAL", "out_of_range": False},
        ],
        "pathology_code": "BLOOD",
        "recommended_specialty": "General Medicine",
        "ai_clinical_analysis": "Haemoglobin is below the printed range. Only a "
                                "qualified clinician can interpret this.",
        "report_summary": "Complete blood count with liver and glucose markers.",
        "recommended_foods": [
            {"biomarker_target": "Haemoglobin", "foods": "spinach, lentils",
             "clinical_reason": "Iron-rich foods support haemoglobin formation."}
        ],
        "confidence": 0.91,
    }


class TempDatabaseTestCase(unittest.TestCase):
    """Isolated database per test; the real one is never touched."""

    def setUp(self):
        self._tmpdir = __import__("tempfile").TemporaryDirectory()
        self._original_db = app_module.DB_FILE
        app_module.DB_FILE = os.path.join(self._tmpdir.name, "test.db")
        app_module.init_db()

    def tearDown(self):
        app_module.DB_FILE = self._original_db
        self._tmpdir.cleanup()

    def configure_key(self):
        """Give the app a shape-valid key so the AI gate opens."""
        app_module.api_save_settings({"gemini_key": "valid-looking-key-1234567890"})

    def meal_count(self):
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        try:
            return conn.execute("SELECT COUNT(*) FROM meals").fetchone()[0]
        finally:
            conn.close()

    def report_count(self):
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        try:
            return conn.execute("SELECT COUNT(*) FROM lab_reports").fetchone()[0]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------
class TestFoodSchema(unittest.TestCase):
    def test_valid_payload_passes(self):
        analysis = app_module.FoodAnalysis.model_validate(valid_food_payload())
        self.assertEqual(analysis.food_items[0].name, "Vegetable khichdi")
        self.assertEqual(analysis.confidence, 0.86)

    def test_percentage_confidence_is_normalised(self):
        payload = valid_food_payload()
        payload["confidence"] = 86
        self.assertEqual(app_module.FoodAnalysis.model_validate(payload).confidence, 0.86)

    def test_confidence_is_clamped_to_one(self):
        payload = valid_food_payload()
        payload["confidence"] = 400
        self.assertEqual(app_module.FoodAnalysis.model_validate(payload).confidence, 1.0)

    def test_missing_required_key_is_rejected(self):
        payload = valid_food_payload()
        del payload["ingredients"]
        with self.assertRaises(ValidationError):
            app_module.FoodAnalysis.model_validate(payload)

    def test_empty_food_items_is_rejected(self):
        payload = valid_food_payload()
        payload["food_items"] = []
        with self.assertRaises(ValidationError):
            app_module.FoodAnalysis.model_validate(payload)

    def test_non_numeric_calories_are_rejected(self):
        payload = valid_food_payload()
        payload["estimated_calories"] = "lots"
        with self.assertRaises(ValidationError):
            app_module.FoodAnalysis.model_validate(payload)

    def test_legacy_aliases_are_derived_not_duplicated(self):
        payload = valid_food_payload()
        payload["food_items"] = [
            {"name": "Rice", "portion_grams": 200},
            {"name": "Curry", "portion_grams": 150},
        ]
        analysis = app_module.FoodAnalysis.model_validate(payload)
        data = app_module.build_food_response(analysis, "gemini", "gemini-3.8-flash")

        self.assertEqual(data["dish_name"], "Rice, Curry")
        self.assertEqual(data["portion_grams"], 350.0)
        self.assertEqual(data["calories"], analysis.estimated_calories)
        self.assertEqual(data["protein_g"], analysis.macronutrients.protein_g)
        self.assertEqual(data["clinical_summary"], analysis.nutritional_summary)
        self.assertEqual(data["demo"], False)
        self.assertEqual(data["saved"], True)
        # The honest schema has no iron figure, so none is invented.
        self.assertIsNone(data["iron_mg"])

    def test_unknown_portion_renders_as_none_not_zero(self):
        payload = valid_food_payload()
        payload["food_items"] = [{"name": "Soup"}]
        data = app_module.build_food_response(
            app_module.FoodAnalysis.model_validate(payload), "gemini", "m")
        self.assertIsNone(data["portion_grams"])


class TestLabSchema(unittest.TestCase):
    def test_valid_payload_passes(self):
        analysis = app_module.LabAnalysis.model_validate(valid_lab_payload())
        self.assertEqual(len(analysis.metrics), 2)
        self.assertEqual(analysis.confidence, 0.91)

    def test_reported_values_are_preserved_as_printed(self):
        analysis = app_module.LabAnalysis.model_validate(valid_lab_payload())
        values = {m.name: m.value for m in analysis.metrics}
        self.assertEqual(values["Haemoglobin"], "11.2")
        # A JSON number 185 must not become "185.0".
        self.assertEqual(values["Platelets"], "185")

    def test_status_is_normalised_for_the_badge(self):
        payload = valid_lab_payload()
        payload["metrics"][0]["status"] = "Low (outside range)"
        analysis = app_module.LabAnalysis.model_validate(payload)
        self.assertEqual(analysis.metrics[0].status, "LOW")

    def test_missing_analysis_text_is_rejected(self):
        payload = valid_lab_payload()
        del payload["ai_clinical_analysis"]
        with self.assertRaises(ValidationError):
            app_module.LabAnalysis.model_validate(payload)

    def test_empty_metrics_is_rejected(self):
        payload = valid_lab_payload()
        payload["metrics"] = []
        with self.assertRaises(ValidationError):
            app_module.LabAnalysis.model_validate(payload)

    def test_out_of_range_flag_is_derived_from_status(self):
        payload = valid_lab_payload()
        payload["metrics"][1]["status"] = "HIGH"
        payload["metrics"][1]["out_of_range"] = False  # a contradictory model answer
        data = app_module.build_lab_response(
            app_module.LabAnalysis.model_validate(payload), "gemini", "m")
        self.assertTrue(data["metrics"][1]["out_of_range"])
        self.assertTrue(data["metrics"][0]["out_of_range"])

    def test_notice_counts_flagged_values(self):
        data = app_module.build_lab_response(
            app_module.LabAnalysis.model_validate(valid_lab_payload()), "gemini", "m")
        self.assertIn("1 of 2", data["notice"])
        self.assertIn("not a diagnosis", data["notice"])


# ---------------------------------------------------------------------------
# Upload content validation
# ---------------------------------------------------------------------------
class TestContentValidation(unittest.TestCase):
    def test_valid_signatures_are_accepted(self):
        self.assertEqual(app_module.content_problem(PNG_BYTES, "image/png"), "")
        self.assertEqual(app_module.content_problem(JPEG_BYTES, "image/jpeg"), "")
        self.assertEqual(app_module.content_problem(PDF_BYTES, "application/pdf"), "")
        self.assertEqual(app_module.content_problem(
            b"RIFF\x00\x00\x00\x00WEBPXX", "image/webp"), "")

    def test_mismatched_content_is_rejected(self):
        problem = app_module.content_problem(b"not an image at all", "image/png")
        self.assertIn("not a valid image/png", problem)

    def test_truncated_file_is_rejected(self):
        problem = app_module.content_problem(b"\x89PN", "image/png")
        self.assertIn("too small", problem)

    def test_webp_container_is_checked(self):
        problem = app_module.content_problem(b"RIFF\x00\x00\x00\x00NOPE", "image/webp")
        self.assertIn("not a valid image/webp", problem)

    def test_unknown_type_has_no_signature_check(self):
        self.assertEqual(app_module.content_problem(b"anything", "application/x-odd"), "")


# ---------------------------------------------------------------------------
# PII scrubbing
# ---------------------------------------------------------------------------
class TestPiiScrubbing(unittest.TestCase):
    def test_identifiers_are_removed(self):
        text = ("Patient: Rahul Sharma\nDOB: 14/03/1992\nMRN: 20260101-0451\n"
                "Email: rahul@example.com\nPhone: +91 98765 43210\n"
                "Haemoglobin 11.2 g/dL")
        cleaned = app_module.scrub_pii(text)
        for leaked in ("Rahul", "14/03/1992", "20260101", "example.com", "98765"):
            self.assertNotIn(leaked, cleaned)
        self.assertIn("Haemoglobin 11.2 g/dL", cleaned)

    def test_clinical_prose_is_left_alone(self):
        prose = ("Haemoglobin is below the printed reference range. "
                 "The name of the test is Haemoglobin.")
        self.assertEqual(app_module.scrub_pii(prose), prose)

    def test_empty_text_is_safe(self):
        self.assertEqual(app_module.scrub_pii(""), "")


# ---------------------------------------------------------------------------
# Provider error classification
# ---------------------------------------------------------------------------
class TestProviderErrors(unittest.TestCase):
    def test_invalid_key(self):
        err = providers._classify_status(401, "API_KEY_INVALID", "gemini", "m")
        self.assertEqual(err.code, "invalid_api_key")
        self.assertEqual(err.http_status, 401)
        self.assertFalse(err.retryable)

    def test_missing_model_names_the_model(self):
        body = "models/gemini-2.5-flash is no longer available to new users."
        err = providers._classify_status(404, body, "gemini", "gemini-3.8-flash")
        self.assertEqual(err.code, "model_unavailable")
        self.assertIn("gemini-3.8-flash", err.message)
        self.assertFalse(err.retryable)

    def test_quota_includes_the_provider_reset_hint(self):
        body = ("You exceeded your current quota. limit: 20, model: gemini-3.8-flash, "
                "description: Generate content requests per day limit exceeded on "
                "Free Tier. Please retry in 18h52m38.089328492s.")
        err = providers._classify_status(429, body, "gemini", "gemini-3.8-flash")
        self.assertEqual(err.code, "quota_exceeded")
        self.assertEqual(err.http_status, 429)
        self.assertTrue(err.retryable)
        self.assertIn("18h52m38", err.message)

    def test_server_errors_are_retryable(self):
        err = providers._classify_status(
            503, "This model is currently experiencing high demand.", "gemini", "m")
        self.assertEqual(err.code, "upstream_unavailable")
        self.assertTrue(err.retryable)

    def test_short_deadline_is_a_retryable_timeout(self):
        err = providers._classify_status(
            400, "Manually set deadline 9s is too short. Minimum allowed deadline is 10s.",
            "gemini", "m")
        self.assertEqual(err.code, "ai_timeout")
        self.assertTrue(err.retryable)

    def test_network_failure_is_retryable(self):
        err = providers._classify_exception(TimeoutError("timed out"), "gemini", "m")
        self.assertIn(err.code, ("ai_timeout", "ai_network"))
        self.assertTrue(err.retryable)

    def test_malformed_json_is_retryable_and_says_nothing_was_saved(self):
        with self.assertRaises(providers.AIError) as ctx:
            providers.parse_json("I could not decide on a format", provider="gemini", model="m")
        self.assertEqual(ctx.exception.code, "ai_invalid_response")
        self.assertTrue(ctx.exception.retryable)
        self.assertIn("discarded", ctx.exception.message)

    def test_empty_response_is_retryable(self):
        with self.assertRaises(providers.AIError) as ctx:
            providers.parse_json("   ", provider="gemini", model="m")
        self.assertEqual(ctx.exception.code, "ai_empty_response")

    def test_fenced_and_prose_wrapped_json_are_recovered(self):
        fenced = '```json\n{"a": 1}\n```'
        prose = 'Here is the result:\n{"b": 2}\nHope that helps.'
        self.assertEqual(providers.parse_json(fenced, provider="gemini", model="m"), {"a": 1})
        self.assertEqual(providers.parse_json(prose, provider="gemini", model="m"), {"b": 2})

    def test_a_key_never_appears_in_an_error(self):
        key = "AIza" + "b" * 35
        err = providers._classify_status(401, f"Request failed for key {key}", "gemini", "m")
        self.assertNotIn(key, err.message)
        self.assertNotIn(key, json.dumps(err.as_detail()))

    def test_detail_shape_is_stable(self):
        err = providers.AIError(503, "model_unavailable", "msg",
                                provider="gemini", model="m", hint="h", retryable=False)
        self.assertEqual(
            sorted(err.as_detail()),
            ["code", "hint", "message", "model", "provider", "retryable"],
        )


class TestProviderConfiguration(unittest.TestCase):
    def test_default_model_is_the_requested_one(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_MODEL", None)
            self.assertEqual(providers.model_name("gemini"), "gemini-3.8-flash")

    def test_model_is_read_from_the_environment(self):
        with mock.patch.dict(os.environ, {"GEMINI_MODEL": "my-model-2"}):
            self.assertEqual(providers.model_name("gemini"), "my-model-2")

    def test_unknown_provider_falls_back_to_gemini(self):
        with mock.patch.dict(os.environ, {"NUTRISAFE_AI_PROVIDER": "skynet"}):
            self.assertEqual(providers.provider_name(), "gemini")

    def test_deepseek_is_text_only_unless_enabled(self):
        with mock.patch.dict(os.environ, {"NUTRISAFE_AI_PROVIDER": "deepseek"}):
            self.assertFalse(providers.supports_vision("deepseek"))
            with mock.patch.dict(os.environ, {"DEEPSEEK_VISION": "1"}):
                self.assertTrue(providers.supports_vision("deepseek"))

    def test_budget_stays_below_the_browser_timeout(self):
        self.assertLessEqual(providers.total_budget_seconds(), 89)

    def test_describe_never_returns_a_key(self):
        described = providers.describe(True)
        self.assertNotIn("key", json.dumps(described).lower().replace("key_configured", ""))


class _FakeResponse:
    """Minimal urlopen() response supporting the context-manager protocol."""

    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestFreeLLMAPIProvider(unittest.TestCase):
    """FreeLLMAPI is an OpenAI-compatible provider with Settings overrides."""

    def setUp(self):
        providers.clear_runtime_config()
        self.addCleanup(providers.clear_runtime_config)

    def test_runtime_config_selects_provider_and_settings(self):
        providers.set_runtime_config(
            provider="freellmapi",
            freellm_base_url="http://example.test/v1/",
            freellm_model="gateway-model",
            freellm_api_key="secret-token",
        )
        self.assertEqual(providers.provider_name(), "freellmapi")
        self.assertEqual(providers.model_name(), "gateway-model")
        self.assertEqual(providers.freellm_base_url(), "http://example.test/v1")
        self.assertEqual(providers.freellm_api_key(), "secret-token")
        self.assertTrue(providers.supports_vision())

    def test_unknown_runtime_provider_is_ignored(self):
        providers.set_runtime_config(provider="skynet")
        with mock.patch.dict(os.environ, {"NUTRISAFE_AI_PROVIDER": ""}):
            self.assertEqual(providers.provider_name(), "gemini")

    def test_blank_runtime_value_falls_back_to_environment(self):
        providers.set_runtime_config(freellm_base_url="")
        with mock.patch.dict(os.environ, {"FREELLM_BASE_URL": "http://env.test/v1"}):
            self.assertEqual(providers.freellm_base_url(), "http://env.test/v1")

    def test_freellm_messages_use_openai_image_and_file_parts(self):
        messages = providers._openai_messages(
            "freellmapi",
            [
                {"type": "text", "text": "describe"},
                {"type": "image", "data": b"img", "mime": "image/png"},
                {"type": "document", "data": b"pdf", "mime": "application/pdf",
                 "filename": "report.pdf"},
            ],
            "system",
        )
        self.assertEqual(messages[0], {"role": "system", "content": "system"})
        parts = messages[1]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "describe"})
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(parts[2]["type"], "file")
        self.assertEqual(parts[2]["file"]["filename"], "report.pdf")

    def test_call_freellmapi_sends_bearer_and_returns_content(self):
        providers.set_runtime_config(
            provider="freellmapi",
            freellm_base_url="http://gateway.test/v1",
            freellm_model="gateway-model",
            freellm_api_key="secret-token",
        )
        response = _FakeResponse({"choices": [{"message": {"content": '{"ok": true}'}}]})
        with mock.patch.object(providers.urllib.request, "urlopen",
                               return_value=response) as urlopen:
            text = providers._call_freellmapi(
                "secret-token", [{"type": "text", "text": "hi"}], None, "gateway-model"
            )
        self.assertEqual(text, '{"ok": true}')
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, "http://gateway.test/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        # The body is encoded once with compact separators, not pretty-printed.
        self.assertNotIn(b", ", request.data)
        self.assertNotIn(b'": ', request.data)
        self.assertEqual(json.loads(request.data)["model"], "gateway-model")

    def test_encode_json_body_is_compact_and_valid(self):
        body = providers._encode_json_body({"a": 1, "b": "x"})
        self.assertEqual(body, b'{"a":1,"b":"x"}')
        self.assertEqual(json.loads(body), {"a": 1, "b": "x"})

    def test_probe_accepts_an_available_model(self):
        providers.set_runtime_config(
            provider="freellmapi", freellm_model="gateway-model",
            freellm_base_url="http://gateway.test/v1",
        )
        response = _FakeResponse({"data": [{"id": "gateway-model"}]})
        with mock.patch.object(providers.urllib.request, "urlopen", return_value=response):
            result = providers.probe("secret-token", "freellmapi")
        self.assertTrue(result["available"])
        self.assertEqual(result["provider"], "freellmapi")

    def test_probe_reports_model_unavailable(self):
        providers.set_runtime_config(
            provider="freellmapi", freellm_model="missing-model",
            freellm_base_url="http://gateway.test/v1",
        )
        response = _FakeResponse({"data": [{"id": "other-model"}]})
        with mock.patch.object(providers.urllib.request, "urlopen", return_value=response):
            with self.assertRaises(providers.AIError) as ctx:
                providers.probe("secret-token", "freellmapi")
        self.assertEqual(ctx.exception.code, "model_unavailable")

    def test_verify_key_returns_a_dict_for_a_rejected_key(self):
        failure = providers.AIError(401, "invalid_api_key", "bad key",
                                    provider="freellmapi", model="auto")
        with mock.patch.object(providers, "probe", side_effect=failure):
            result = providers.verify_key("bad-key", "freellmapi")
        self.assertFalse(result["valid"])
        self.assertEqual(result["code"], "invalid_key")
        self.assertNotIn("bad-key", json.dumps(result))


# ---------------------------------------------------------------------------
# AI availability endpoints
# ---------------------------------------------------------------------------
class TestAiStatusEndpoint(TempDatabaseTestCase):
    def test_status_reports_configuration_without_probing(self):
        body = app_module.api_ai_status(probe=False)
        self.assertTrue(body["ok"])
        self.assertEqual(body["provider"], "gemini")
        self.assertEqual(body["model"], "gemini-3.8-flash")
        self.assertFalse(body["probe"]["performed"])
        self.assertEqual(body["probe"]["status"], "skipped")

    def test_probe_without_a_key_is_reported_not_attempted(self):
        body = app_module.api_ai_status(probe=True)
        self.assertEqual(body["probe"]["status"], "unconfigured")
        self.assertFalse(body["probe"]["performed"])

    def test_successful_probe_is_cached(self):
        self.configure_key()
        app_module._PROBE_CACHE.clear()
        fake = {"provider": "gemini", "model": "gemini-3.8-flash", "available": True,
                "detail": "Key accepted."}
        with mock.patch.object(providers, "probe", return_value=fake) as probe:
            first = app_module.api_ai_status(probe=True)
            second = app_module.api_ai_status(probe=True)

        self.assertEqual(first["probe"]["status"], "ok")
        self.assertFalse(second["probe"]["performed"])
        self.assertTrue(second["probe"]["cached"])
        self.assertEqual(probe.call_count, 1)

    def test_failed_probe_is_reported_with_its_code(self):
        self.configure_key()
        app_module._PROBE_CACHE.clear()
        failure = providers.AIError(503, "model_unavailable", "no such model",
                                    provider="gemini", model="gemini-3.8-flash")
        with mock.patch.object(providers, "probe", side_effect=failure):
            body = app_module.api_ai_status(probe=True)
        self.assertEqual(body["probe"]["status"], "error")
        self.assertEqual(body["probe"]["code"], "model_unavailable")
        self.assertFalse(body["probe"]["available"])

    def test_state_exposes_the_ai_block(self):
        state = app_module.api_get_state()
        self.assertIn("ai", state)
        self.assertEqual(state["ai"]["model"], "gemini-3.8-flash")
        self.assertEqual(state["provider"], "gemini")


# ---------------------------------------------------------------------------
# Food analysis (provider mocked)
# ---------------------------------------------------------------------------
class TestScanFoodWithProvider(TempDatabaseTestCase):
    def _scan(self, upload=None):
        return asyncio.run(app_module.api_scan_food(
            image=upload or make_upload(), api_key=""))

    def test_refused_without_a_key(self):
        with self.assertRaises(HTTPException) as ctx:
            self._scan()
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail["code"], "ai_unavailable")
        self.assertIn("No sample", ctx.exception.detail["message"])

    def test_garbage_bytes_are_rejected_before_the_provider_sees_them(self):
        self.configure_key()
        with mock.patch.object(providers, "generate_json") as generate:
            with self.assertRaises(HTTPException) as ctx:
                self._scan(make_upload(b"definitely not a png", "image/png"))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "invalid_file")
        generate.assert_not_called()
        self.assertEqual(self.meal_count(), 0)

    def test_successful_analysis_is_saved_with_the_honest_schema(self):
        self.configure_key()
        with mock.patch.object(providers, "generate_json",
                               return_value=valid_food_payload()) as generate:
            result = self._scan()

        self.assertEqual(result["saved"], True)
        self.assertEqual(result["demo"], False)
        self.assertEqual(result["provider"], "gemini")
        self.assertEqual(result["confidence"], 0.86)
        self.assertIn("food_items", result)
        self.assertIn("macronutrients", result)
        self.assertIn("nutritional_summary", result)
        # Legacy aliases still reach the existing dashboard cards.
        self.assertEqual(result["dish_name"], "Vegetable khichdi")
        self.assertEqual(result["calories"], 415)
        self.assertEqual(generate.call_count, 1)

        self.assertEqual(self.meal_count(), 1)
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        row = conn.execute(
            "SELECT dish_name, confidence, analysis_json FROM meals").fetchone()
        conn.close()
        self.assertEqual(row[0], "Vegetable khichdi")
        self.assertAlmostEqual(row[1], 0.86)
        stored = json.loads(row[2])
        self.assertEqual(stored["estimated_calories"], 415)
        self.assertIn("ingredients", stored)

    def test_provider_failure_saves_nothing_and_returns_a_retryable_error(self):
        self.configure_key()
        failure = providers.AIError(429, "quota_exceeded", "Quota reached.",
                                    provider="gemini", model="m", retryable=True)
        with mock.patch.object(providers, "generate_json", side_effect=failure):
            with self.assertRaises(HTTPException) as ctx:
                self._scan()

        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.detail["code"], "quota_exceeded")
        self.assertTrue(ctx.exception.detail["retryable"])
        self.assertEqual(self.meal_count(), 0)

    def test_unusable_payload_is_reported_as_incomplete(self):
        self.configure_key()
        broken = valid_food_payload()
        del broken["macronutrients"]["protein_g"]
        with mock.patch.object(providers, "generate_json", return_value=broken):
            with self.assertRaises(HTTPException) as ctx:
                self._scan()

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual(ctx.exception.detail["code"], "ai_incomplete")
        self.assertTrue(ctx.exception.detail["retryable"])
        self.assertEqual(self.meal_count(), 0)

    def test_unidentified_food_is_not_saved_as_a_fake_meal(self):
        self.configure_key()
        payload = valid_food_payload()
        payload["food_items"] = []
        with mock.patch.object(providers, "generate_json", return_value=payload):
            with self.assertRaises(HTTPException) as ctx:
                self._scan()

        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["code"], "food_not_identified")
        self.assertEqual(self.meal_count(), 0)


# ---------------------------------------------------------------------------
# Lab analysis (provider mocked)
# ---------------------------------------------------------------------------
class TestAnalyzeLabWithProvider(TempDatabaseTestCase):
    def _analyze(self, upload=None):
        return asyncio.run(app_module.api_analyze_lab(
            report_file=upload or make_upload(PDF_BYTES, "application/pdf", "r.pdf"),
            report_date="2026-12-01", api_key=""))

    def test_refused_without_a_key(self):
        with self.assertRaises(HTTPException) as ctx:
            self._analyze()
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail["code"], "ai_unavailable")
        self.assertIn("No sample", ctx.exception.detail["message"])

    def test_garbage_pdf_is_rejected_before_the_provider_sees_them(self):
        self.configure_key()
        with mock.patch.object(providers, "generate_json") as generate:
            with self.assertRaises(HTTPException) as ctx:
                self._analyze(make_upload(b"not a pdf", "application/pdf", "r.pdf"))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "invalid_file")
        generate.assert_not_called()
        self.assertEqual(self.report_count(), 0)

    def test_successful_extraction_is_saved_verbatim(self):
        self.configure_key()
        with mock.patch.object(providers, "generate_json",
                               return_value=valid_lab_payload()):
            result = self._analyze()

        self.assertEqual(result["saved"], True)
        self.assertEqual(result["demo"], False)
        self.assertEqual(len(result["metrics"]), 2)
        self.assertEqual(result["metrics"][0]["value"], "11.2")
        self.assertEqual(result["metrics"][1]["value"], "185")
        self.assertTrue(result["metrics"][0]["out_of_range"])
        self.assertIn("not a diagnosis", result["notice"])

        self.assertEqual(self.report_count(), 1)
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        row = conn.execute(
            "SELECT metrics_json, confidence FROM lab_reports").fetchone()
        conn.close()
        stored = json.loads(row[0])
        self.assertEqual(stored[0]["name"], "Haemoglobin")
        self.assertAlmostEqual(row[1], 0.91)

    def test_patient_identifiers_are_not_stored(self):
        self.configure_key()
        payload = valid_lab_payload()
        payload["ai_clinical_analysis"] = ("Patient: Rahul Sharma, DOB 14/03/1992. "
                                           "Haemoglobin is below range.")
        payload["report_summary"] = "MRN: 20260101-0451 complete blood count."
        with mock.patch.object(providers, "generate_json", return_value=payload):
            result = self._analyze()

        blob = json.dumps(result)
        for leaked in ("Rahul", "14/03/1992", "20260101"):
            self.assertNotIn(leaked, blob)

        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        row = conn.execute(
            "SELECT ai_clinical_analysis, analysis_json FROM lab_reports").fetchone()
        conn.close()
        for leaked in ("Rahul", "14/03/1992", "20260101"):
            self.assertNotIn(leaked, row[0] + row[1])

    def test_unreadable_report_is_not_saved(self):
        self.configure_key()
        payload = valid_lab_payload()
        payload["metrics"] = []
        with mock.patch.object(providers, "generate_json", return_value=payload):
            with self.assertRaises(HTTPException) as ctx:
                self._analyze()

        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["code"], "no_readable_results")
        self.assertEqual(self.report_count(), 0)

    def test_provider_failure_saves_nothing(self):
        self.configure_key()
        failure = providers.AIError(504, "ai_timeout", "Deadline expired.",
                                    provider="gemini", model="m", retryable=True)
        with mock.patch.object(providers, "generate_json", side_effect=failure):
            with self.assertRaises(HTTPException) as ctx:
                self._analyze()

        self.assertEqual(ctx.exception.status_code, 504)
        self.assertEqual(ctx.exception.detail["code"], "ai_timeout")
        self.assertEqual(self.report_count(), 0)


class TestUploadPipeline(TempDatabaseTestCase):
    """End-to-end checks that large files become small AI inputs and clean up."""

    def setUp(self):
        super().setUp()
        self._upload_tmp = tempfile.TemporaryDirectory()
        self._original_upload_tmp = app_module.UPLOAD_TMP_DIR
        app_module.UPLOAD_TMP_DIR = self._upload_tmp.name

    def tearDown(self):
        app_module.UPLOAD_TMP_DIR = self._original_upload_tmp
        self._upload_tmp.cleanup()
        super().tearDown()

    def _scan(self, upload):
        return asyncio.run(app_module.api_scan_food(image=upload, api_key=""))

    def _analyze(self, upload):
        return asyncio.run(app_module.api_analyze_lab(
            report_file=upload, report_date="2026-12-01", api_key=""))

    def test_food_image_is_resized_to_jpeg_before_the_provider(self):
        self.configure_key()
        with mock.patch.object(providers, "generate_json",
                               return_value=valid_food_payload()) as generate:
            self._scan(make_upload(png_bytes(2400, 1200), "image/png"))

        parts = generate.call_args.args[1]
        self.assertEqual(parts[0]["type"], "image")
        self.assertEqual(parts[0]["mime"], "image/jpeg")
        self.assertEqual(parts[0]["data"][:2], b"\xff\xd8")
        from PIL import Image
        with Image.open(io.BytesIO(parts[0]["data"])) as resized:
            self.assertLessEqual(max(resized.size), 1600)
        self.assertEqual(os.listdir(self._upload_tmp.name), [])

    def test_pdf_is_reduced_to_extracted_text_not_a_document_part(self):
        self.configure_key()
        with mock.patch.object(providers, "generate_json",
                               return_value=valid_lab_payload()) as generate:
            self._analyze(make_upload(pdf_bytes("Haemoglobin 11.2", pages=2),
                                      "application/pdf", "r.pdf"))

        parts = generate.call_args.args[1]
        self.assertFalse(any(part.get("type") == "document" for part in parts))
        text = "\n".join(part.get("text", "") for part in parts)
        self.assertIn("REPORT TEXT", text)
        self.assertIn("Haemoglobin 11.2", text)
        self.assertEqual(os.listdir(self._upload_tmp.name), [])

    def test_corrupted_image_never_reaches_the_provider(self):
        self.configure_key()
        broken = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        with mock.patch.object(providers, "generate_json") as generate:
            with self.assertRaises(HTTPException) as ctx:
                self._scan(make_upload(broken, "image/png"))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "invalid_image")
        generate.assert_not_called()
        self.assertEqual(os.listdir(self._upload_tmp.name), [])

    def test_scan_pdf_is_reported_without_saving(self):
        self.configure_key()
        from pypdf import PdfWriter
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        buffer = io.BytesIO()
        writer.write(buffer)
        with mock.patch.object(providers, "generate_json") as generate:
            with self.assertRaises(HTTPException) as ctx:
                self._analyze(make_upload(buffer.getvalue(), "application/pdf", "scan.pdf"))
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["code"], "pdf_no_text")
        generate.assert_not_called()
        self.assertEqual(self.report_count(), 0)
        self.assertEqual(os.listdir(self._upload_tmp.name), [])

    def test_temp_files_are_removed_after_a_provider_failure(self):
        self.configure_key()
        failure = providers.AIError(504, "ai_timeout", "Deadline expired.",
                                    provider="gemini", model="m", retryable=True)
        with mock.patch.object(providers, "generate_json", side_effect=failure):
            with self.assertRaises(HTTPException):
                self._scan(make_upload())
        self.assertEqual(os.listdir(self._upload_tmp.name), [])


# ---------------------------------------------------------------------------
# Database migration
# ---------------------------------------------------------------------------
class TestSchemaMigration(TempDatabaseTestCase):
    def _insert_legacy_row(self):
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        conn.execute(
            """INSERT INTO meals (timestamp, dish_name, portion_grams, calories,
                                  protein_g, carbs_g, fat_g, iron_mg, fiber_g,
                                  organ_synergy, clinical_summary)
               VALUES ('2025-01-01 09:00', 'Legacy dish', 200, 300, 10, 40, 5, 2, 4,
                       'old badge', 'old summary')""")
        conn.commit()
        conn.close()

    def test_new_columns_exist(self):
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        meals = {r[1] for r in conn.execute("PRAGMA table_info(meals)")}
        labs = {r[1] for r in conn.execute("PRAGMA table_info(lab_reports)")}
        conn.close()
        self.assertIn("analysis_json", meals)
        self.assertIn("confidence", meals)
        self.assertIn("analysis_json", labs)
        self.assertIn("confidence", labs)

    def test_existing_rows_survive_the_migration(self):
        self._insert_legacy_row()
        app_module.init_db()  # running it again must not drop anything
        app_module.init_db()

        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        row = conn.execute("SELECT dish_name, calories FROM meals").fetchone()
        conn.close()
        self.assertEqual(row, ("Legacy dish", 300))

    def test_state_still_returns_legacy_rows(self):
        self._insert_legacy_row()
        meals = app_module.api_get_state()["meals"]
        self.assertEqual(len(meals), 1)
        self.assertEqual(meals[0]["dish_name"], "Legacy dish")
        self.assertEqual(meals[0]["iron_mg"], 2)


# ---------------------------------------------------------------------------
# Security configuration
# ---------------------------------------------------------------------------
class TestSecurityConfiguration(unittest.TestCase):
    def test_cors_is_restricted_by_default(self):
        # Same-origin only: no CORS middleware is installed, so a browser on
        # another origin cannot call the API with the user's cookies.
        self.assertEqual(app_module.CORS_ORIGINS, [])
        installed = [m.cls.__name__ for m in app_module.app.user_middleware]
        self.assertNotIn("CORSMiddleware", installed)

    def test_cors_env_var_opens_specific_origins_only(self):
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["NUTRISAFE_CORS_ORIGINS"] = "https://app.example.com"
            env["NUTRISAFE_DB"] = os.path.join(tmp, "probe.db")
            result = subprocess.run(
                [sys.executable, "-c",
                 "import nutrisafeee as m; print(m.CORS_ORIGINS); "
                 "print([x.cls.__name__ for x in m.app.user_middleware])"],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
            )
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertIn("https://app.example.com", result.stdout)
        self.assertIn("CORSMiddleware", result.stdout)

    def test_error_handlers_are_registered(self):
        handlers = app_module.app.exception_handlers
        self.assertIn(providers.AIError, handlers)
        self.assertIn(Exception, handlers)

    def test_upload_limits_are_one_gibibyte(self):
        self.assertEqual(app_module.MAX_IMAGE_UPLOAD_BYTES, 1024 ** 3)
        self.assertEqual(app_module.MAX_PDF_UPLOAD_BYTES, 1024 ** 3)
        self.assertEqual(app_module.MAX_UPLOAD_BYTES, 1024 ** 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
