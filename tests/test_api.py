"""NutriSafe AI backend tests.

Run with:
    python -m unittest discover -s tests -v

These tests use a temporary copy of the SQLite database, so your real data is
never touched. Network-dependent behaviour (Overpass/Nominatim) is stubbed.
"""

import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import nutrisafeee as app_module  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from starlette.datastructures import UploadFile  # noqa: E402


def make_upload(content=b"fake-image-bytes", content_type="image/png", filename="meal.png"):
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers={"content-type": content_type},
    )


class TempDatabaseTestCase(unittest.TestCase):
    """Give every test an isolated copy of the database."""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._original_db = app_module.DB_FILE
        app_module.DB_FILE = os.path.join(self._tmpdir.name, "test.db")
        app_module.init_db()
        app_module._OVERPASS_CACHE.update({"key": None, "ts": 0.0, "payload": None})

    def tearDown(self):
        app_module.DB_FILE = self._original_db
        self._tmpdir.cleanup()


class TestGeometry(unittest.TestCase):
    def test_haversine_one_degree_latitude(self):
        # One degree of latitude is ~111.2 km anywhere on the globe.
        self.assertAlmostEqual(app_module.haversine_km(0, 0, 1, 0), 111.19, places=1)

    def test_haversine_is_symmetric(self):
        forward = app_module.haversine_km(29.8543, 77.8880, 29.8690, 77.9030)
        backward = app_module.haversine_km(29.8690, 77.9030, 29.8543, 77.8880)
        self.assertEqual(forward, backward)

    def test_haversine_same_point_is_zero(self):
        self.assertEqual(app_module.haversine_km(29.85, 77.88, 29.85, 77.88), 0.0)


class TestOverpassParsing(unittest.TestCase):
    def test_node_element_is_normalised(self):
        element = {
            "type": "node",
            "id": 42,
            "lat": 29.87,
            "lon": 77.89,
            "tags": {"name": "Civil Hospital", "amenity": "hospital", "phone": "01332-000000"},
        }
        facility = app_module._normalise_element(element)
        self.assertEqual(facility["name"], "Civil Hospital")
        self.assertEqual(facility["facility_type"], "HOSPITAL")
        self.assertEqual(facility["phone"], "01332-000000")
        self.assertIn("openstreetmap.org/node/42", facility["osm_url"])

    def test_way_element_uses_center(self):
        element = {
            "type": "way",
            "id": 7,
            "center": {"lat": 29.86, "lon": 77.88},
            "tags": {"name": "City Clinic", "amenity": "clinic"},
        }
        facility = app_module._normalise_element(element)
        self.assertEqual(facility["lat"], 29.86)
        self.assertEqual(facility["facility_type"], "CLINIC")
        self.assertEqual(facility["phone"], "")

    def test_unnamed_or_positionless_elements_are_dropped(self):
        self.assertIsNone(app_module._normalise_element({"type": "node", "lat": 1, "lon": 2, "tags": {}}))
        self.assertIsNone(app_module._normalise_element(
            {"type": "node", "tags": {"name": "Nowhere"}}
        ))


class TestUploadValidation(unittest.TestCase):
    def setUp(self):
        self._original_limit = app_module.MAX_UPLOAD_BYTES

    def tearDown(self):
        app_module.MAX_UPLOAD_BYTES = self._original_limit

    def test_accepts_allowed_type(self):
        data = asyncio.run(app_module.read_upload(
            make_upload(b"abc", "image/png"), {"image/png"}, "Food photo"
        ))
        self.assertEqual(data, b"abc")

    def test_rejects_wrong_type(self):
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(app_module.read_upload(
                make_upload(b"abc", "text/plain"), {"image/png"}, "Food photo"
            ))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_rejects_empty_file(self):
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(app_module.read_upload(
                make_upload(b"", "image/png"), {"image/png"}, "Food photo"
            ))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_rejects_oversized_file(self):
        app_module.MAX_UPLOAD_BYTES = 4
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(app_module.read_upload(
                make_upload(b"12345", "image/png"), {"image/png"}, "Food photo"
            ))
        self.assertEqual(ctx.exception.status_code, 400)


class TestRateLimit(unittest.TestCase):
    def setUp(self):
        self._original_limit = app_module.AI_RATE_LIMIT_PER_MINUTE
        app_module._RATE_LIMIT_BUCKETS.clear()

    def tearDown(self):
        app_module.AI_RATE_LIMIT_PER_MINUTE = self._original_limit
        app_module._RATE_LIMIT_BUCKETS.clear()

    def test_requests_are_allowed_up_to_limit(self):
        app_module.AI_RATE_LIMIT_PER_MINUTE = 2
        now = 1_700_000_000.0
        self.assertFalse(app_module.rate_limit_exceeded("203.0.113.5", now))
        self.assertFalse(app_module.rate_limit_exceeded("203.0.113.5", now + 1))
        self.assertTrue(app_module.rate_limit_exceeded("203.0.113.5", now + 2))

    def test_limit_is_per_client_and_per_minute(self):
        app_module.AI_RATE_LIMIT_PER_MINUTE = 1
        now = 1_700_000_000.0
        self.assertFalse(app_module.rate_limit_exceeded("203.0.113.5", now))
        self.assertTrue(app_module.rate_limit_exceeded("203.0.113.5", now + 1))
        self.assertFalse(app_module.rate_limit_exceeded("203.0.113.6", now + 1))
        self.assertFalse(app_module.rate_limit_exceeded("203.0.113.5", now + 61))

    def test_zero_disables_limit(self):
        app_module.AI_RATE_LIMIT_PER_MINUTE = 0
        for _ in range(100):
            self.assertFalse(
                app_module.rate_limit_exceeded("203.0.113.5", 1_700_000_000.0)
            )


class TestApiKeyValidation(TempDatabaseTestCase):
    def test_key_with_spaces_is_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            app_module.api_save_settings({"gemini_key": "this is not a real key"})
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "invalid_api_key")

    def test_invalid_stored_key_is_reported_honestly(self):
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        conn.execute(
            "UPDATE config SET gemini_key=? WHERE id=1",
            ("not a real key with spaces",),
        )
        conn.commit()
        conn.close()

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            state = app_module.api_get_state()
        self.assertFalse(state["has_api_key"])
        self.assertIn("does not look valid", state["ai_reason"])

    def test_environment_key_is_used_when_stored_key_is_invalid(self):
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        conn.execute(
            "UPDATE config SET gemini_key=? WHERE id=1",
            ("not a real key with spaces",),
        )
        conn.commit()
        conn.close()

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "env-valid-key-1234567890"}):
            self.assertEqual(
                app_module.get_stored_api_key(),
                "env-valid-key-1234567890",
            )

    def test_valid_shaped_key_is_accepted(self):
        app_module.api_save_settings({"gemini_key": "valid-looking-key-1234567890"})
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertTrue(app_module.api_get_state()["has_api_key"])

    def test_reset_clears_the_stored_key(self):
        app_module.api_save_settings({"gemini_key": "valid-looking-key-1234567890"})
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertTrue(app_module.api_get_state()["has_api_key"])

            result = app_module.api_reset_api_key()

            self.assertTrue(result["ok"])
            self.assertTrue(result["reset"])
            self.assertFalse(result["env_key_still_active"])
            self.assertFalse(app_module.api_get_state()["has_api_key"])

    def test_key_from_env_line_is_normalized(self):
        self.assertEqual(
            app_module.normalize_gemini_key('GEMINI_API_KEY="AIza' + "b" * 35 + '"'),
            "AIza" + "b" * 35,
        )

    def test_wrapped_key_is_normalized(self):
        wrapped = "AIza" + "b" * 17 + "\n" + "b" * 18
        self.assertEqual(app_module.normalize_gemini_key(wrapped), "AIza" + "b" * 35)

    def test_internal_space_still_explains_the_problem(self):
        problem = app_module.gemini_key_problem("AIza" + "b" * 17 + " " + "b" * 17)
        self.assertIn("spaces", problem)

    def test_verify_rejects_malformed_value_without_network(self):
        result = app_module.api_verify_api_key({"api_key": "my new key"})
        self.assertFalse(result["valid"])
        self.assertEqual(result["code"], "invalid_shape")
        self.assertIn("spaces", result["message"])

    def test_verify_without_key_reports_no_key(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            result = app_module.api_verify_api_key({})
        self.assertFalse(result["valid"])
        self.assertEqual(result["code"], "no_key")

    def test_health_reports_ok(self):
        self.assertTrue(app_module.health()["ok"])

    def test_reset_reports_an_active_environment_key(self):
        app_module.api_save_settings({"gemini_key": "valid-looking-key-1234567890"})
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "env-valid-key-1234567890"}):
            result = app_module.api_reset_api_key()

            self.assertTrue(result["env_key_still_active"])
            self.assertIn("environment", result["message"].lower())
            self.assertTrue(app_module.api_get_state()["has_api_key"])


class TestAiAvailability(TempDatabaseTestCase):
    def test_state_reports_ai_availability(self):
        state = app_module.api_get_state()
        for field in ("has_api_key", "genai_installed", "ai_available", "ai_reason", "demo_mode"):
            self.assertIn(field, state)
        self.assertEqual(state["ai_available"], state["genai_installed"] and state["has_api_key"])
        self.assertEqual(state["demo_mode"], not state["ai_available"])
        self.assertTrue(state["ai_reason"])

    def test_food_analysis_is_refused_without_ai(self):
        before = len(app_module.api_get_state()["meals"])
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(app_module.api_scan_food(image=make_upload(), api_key=""))
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail["code"], "ai_unavailable")
        self.assertIn("No sample", ctx.exception.detail["message"])
        self.assertEqual(len(app_module.api_get_state()["meals"]), before)

    def test_lab_analysis_is_refused_without_ai(self):
        before = len(app_module.api_get_state()["reports"])
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(app_module.api_analyze_lab(
                report_file=make_upload(), report_date="2026-01-01", api_key=""
            ))
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail["code"], "ai_unavailable")
        self.assertIn("No sample", ctx.exception.detail["message"])
        self.assertEqual(len(app_module.api_get_state()["reports"]), before)


class TestSettings(TempDatabaseTestCase):
    def test_blank_key_does_not_erase_existing_key(self):
        app_module.api_save_settings({"gemini_key": "test-only-gemini-key-placeholder"})
        self.assertTrue(app_module.api_get_state()["has_api_key"])

        app_module.api_save_settings({"gemini_key": "   "})
        self.assertTrue(app_module.api_get_state()["has_api_key"])

    def test_sms_webhook_is_persisted(self):
        app_module.api_save_settings({"sms_webhook": "https://example.com/hook"})
        self.assertEqual(app_module.api_get_state()["sms_webhook"], "https://example.com/hook")

    def test_contact_slots_are_created_and_cleared(self):
        app_module.api_save_settings({"contacts": [
            {"slot": 1, "name": "Test Contact", "relation": "Friend", "phone": "+10000000000"},
        ]})
        contacts = app_module.api_get_state()["contacts"]
        self.assertEqual(len(contacts), 1)
        self.assertEqual(contacts[0]["name"], "Test Contact")

        app_module.api_save_settings({"contacts": [
            {"slot": 1, "name": "", "relation": "", "phone": ""},
        ]})
        self.assertEqual(app_module.api_get_state()["contacts"], [])


class TestSeedCleanup(TempDatabaseTestCase):
    def test_fresh_database_has_no_fake_contacts_or_telemetry(self):
        state = app_module.api_get_state()
        self.assertEqual(state["contacts"], [])
        self.assertIsNone(state["ambulance"])

    def _insert_legacy_seed_rows(self):
        """Insert a synthetic legacy seed set and return its fingerprints.

        The real placeholder details are deliberately absent from the source;
        only their hashes are stored, so the test patches the expected hashes
        with the ones for this synthetic set.
        """
        rows = [
            (slot, f"Seed Contact {slot}", "Friend", f"+1000000000{slot}")
            for slot in range(1, 6)
        ]
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        conn.executemany(
            "INSERT INTO contacts VALUES (?, ?, ?, ?, ?)",
            [(slot, name, relation, phone, "Standby") for slot, name, relation, phone in rows],
        )
        conn.commit()
        conn.close()
        return [app_module.seed_contact_fingerprint(*row) for row in rows]

    def test_untouched_seed_rows_are_removed(self):
        fingerprints = self._insert_legacy_seed_rows()
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        conn.execute("INSERT INTO ambulance_telemetry VALUES (1, ?, ?, ?, ?)",
                     (*app_module.SEED_TELEMETRY, "Stationed at Civil Hospital", "2026-01-01T00:00:00"))
        conn.commit()
        conn.close()

        with mock.patch.object(app_module, "SEED_CONTACT_FINGERPRINTS", fingerprints):
            removed = app_module.clear_seed_placeholders()
        self.assertEqual(sorted(removed), ["contacts", "telemetry"])
        self.assertEqual(app_module.api_get_state()["contacts"], [])

    def test_edited_contacts_are_kept(self):
        fingerprints = self._insert_legacy_seed_rows()
        conn = app_module.sqlite3.connect(app_module.DB_FILE)
        conn.execute("UPDATE contacts SET phone='+10000000009' WHERE slot=1")
        conn.commit()
        conn.close()

        with mock.patch.object(app_module, "SEED_CONTACT_FINGERPRINTS", fingerprints):
            removed = app_module.clear_seed_placeholders()
        self.assertNotIn("contacts", removed)
        self.assertEqual(len(app_module.api_get_state()["contacts"]), 5)


class TestEmergencySimulation(TempDatabaseTestCase):
    def _configure_contacts(self):
        app_module.api_save_settings({"contacts": [
            {"slot": 1, "name": "Test One", "relation": "Friend", "phone": "+10000000001"},
            {"slot": 2, "name": "Test Two", "relation": "Family", "phone": "+10000000002"},
        ]})

    def test_dispatch_requires_location_and_facility(self):
        with self.assertRaises(HTTPException) as ctx:
            app_module.api_emergency_dispatch({"reason": "unit test"})
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "location_required")

        with self.assertRaises(HTTPException) as ctx:
            app_module.api_emergency_dispatch({"user_lat": 29.85, "user_lng": 77.88})
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "facility_required")

    def test_dispatch_is_labelled_as_simulation(self):
        self._configure_contacts()
        result = app_module.api_emergency_dispatch({
            "reason": "unit test",
            "user_lat": 29.85, "user_lng": 77.88,
            "hosp_lat": 29.86, "hosp_lng": 77.89,
            "hosp_name": "Test District Hospital",
        })
        self.assertTrue(result["simulated"])
        self.assertFalse(result["message_sent"])
        self.assertEqual(len(result["dispatched"]), 2)
        self.assertEqual(result["contacts_configured"], 2)
        self.assertIn("no ambulance was dispatched", result["message_text"])
        self.assertIn("Test District Hospital", result["message_text"])

        telemetry = app_module.api_get_telemetry()
        self.assertIn("Simulated dispatch", telemetry["status"])

    def test_dispatch_without_contacts_still_reports_nobody_notified(self):
        result = app_module.api_emergency_dispatch({
            "user_lat": 29.85, "user_lng": 77.88,
            "hosp_lat": 29.86, "hosp_lng": 77.89,
            "hosp_name": "Test District Hospital",
        })
        self.assertEqual(result["dispatched"], [])
        self.assertIn("no emergency contacts are configured", result["notice"])

    def test_cancel_resets_statuses(self):
        self._configure_contacts()
        app_module.api_emergency_dispatch({
            "user_lat": 29.85, "user_lng": 77.88,
            "hosp_lat": 29.86, "hosp_lng": 77.89,
            "hosp_name": "Test District Hospital",
        })
        app_module.api_cancel_emergency()
        statuses = {contact["last_status"] for contact in app_module.api_get_state()["contacts"]}
        self.assertEqual(statuses, {"Standby (Confirmed Safe)"})

    def test_telemetry_rejects_out_of_range_values(self):
        with self.assertRaises(HTTPException) as ctx:
            app_module.api_set_telemetry({"lat": 120, "lng": 0})
        self.assertEqual(ctx.exception.status_code, 400)


class TestNearbyMedical(TempDatabaseTestCase):
    def test_live_result_is_mapped_and_cached(self):
        fake = {
            "source": "overpass",
            "source_label": "OpenStreetMap Overpass",
            "top_3_matches": [
                {"name": "Test Hospital", "facility_type": "HOSPITAL", "phone": "",
                 "lat": 29.86, "lng": 77.89, "distance_km": 1.2, "address": "",
                 "osm_url": "", "maps_url": ""}
            ],
            "total_found": 1,
        }
        with mock.patch.object(app_module, "lookup_nearby", return_value=fake):
            first = app_module.api_nearby_medical(29.8543, 77.8880)
            second = app_module.api_nearby_medical(29.8543, 77.8880)

        self.assertEqual(first["source"], "overpass")
        self.assertEqual(len(first["top_3_matches"]), 1)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])

    def test_failure_returns_empty_list_not_placeholders(self):
        with mock.patch.object(app_module, "lookup_nearby", side_effect=RuntimeError("offline")):
            result = app_module.api_nearby_medical(1.0, 2.0)
        self.assertEqual(result["source"], "unavailable")
        self.assertEqual(result["top_3_matches"], [])
        self.assertIn("error", result)


class TestLiveServer(unittest.TestCase):
    """Optional smoke test: set NUTRISAFE_BASE_URL to a running server."""

    def test_pages_and_state(self):
        base = os.environ.get("NUTRISAFE_BASE_URL")
        if not base:
            self.skipTest("NUTRISAFE_BASE_URL not set")

        import urllib.request

        for path in ("/", "/dashboard", "/responder", "/classic", "/static/js/home.js", "/api/state"):
            with urllib.request.urlopen(base.rstrip("/") + path, timeout=10) as response:
                self.assertEqual(response.status, 200, path)

        with urllib.request.urlopen(base.rstrip("/") + "/", timeout=10) as response:
            landing = response.read().decode("utf-8")
        self.assertIn("/static/js/home.js", landing)
        for fabricated in ("NYU Langone", "Mount Sinai", "NewYork-Presbyterian", "Calibrated Homestyle"):
            self.assertNotIn(fabricated, landing)

        with urllib.request.urlopen(base.rstrip("/") + "/classic", timeout=10) as response:
            classic = response.read().decode("utf-8")
        self.assertIn("Legacy demo interface", classic)

        with urllib.request.urlopen(base.rstrip("/") + "/api/state", timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertIn("demo_mode", payload)
        self.assertIn("ai_available", payload)
        self.assertIn("ai_reason", payload)


if __name__ == "__main__":
    unittest.main(verbosity=2)
