"""Tests for the shared client-side image preparation helper.

The helper is plain JavaScript, so the pure dimension logic is exercised with
Node. The browser-only ``prepareImage`` path is covered by syntax checks and
by the fact that it is exported as a function; decoding needs a real browser.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "static" / "js" / "image-utils.js"
NODE = shutil.which("node")


@unittest.skipUnless(NODE and MODULE.exists(), "node or image-utils.js unavailable")
class TestImageUtils(unittest.TestCase):
    def run_js(self, expression):
        script = (
            "const u = require(" + json.dumps(str(MODULE)) + ");"
            "process.stdout.write(JSON.stringify(" + expression + "));"
        )
        output = subprocess.check_output(
            [NODE, "-e", script], text=True, timeout=30
        )
        return json.loads(output)

    def test_constants_match_the_upload_contract(self):
        self.assertEqual(self.run_js("u.MAX_EDGE"), 1600)
        self.assertEqual(self.run_js("u.JPEG_QUALITY"), 0.85)

    def test_landscape_image_is_capped_on_its_longest_edge(self):
        self.assertEqual(
            self.run_js("u.fitDimensions(3200, 1600, 1600)"),
            {"width": 1600, "height": 800, "scaled": True},
        )

    def test_portrait_image_is_capped_on_its_longest_edge(self):
        self.assertEqual(
            self.run_js("u.fitDimensions(1200, 3000, 1600)"),
            {"width": 640, "height": 1600, "scaled": True},
        )

    def test_small_image_is_not_upscaled(self):
        self.assertEqual(
            self.run_js("u.fitDimensions(800, 600, 1600)"),
            {"width": 800, "height": 600, "scaled": False},
        )

    def test_square_image_keeps_its_aspect_ratio(self):
        self.assertEqual(
            self.run_js("u.fitDimensions(4000, 4000, 1600)"),
            {"width": 1600, "height": 1600, "scaled": True},
        )

    def test_invalid_dimensions_are_rejected(self):
        self.assertIsNone(self.run_js("u.fitDimensions(0, 100, 1600)"))
        self.assertIsNone(self.run_js("u.fitDimensions('x', 100, 1600)"))

    def test_prepare_image_is_exported(self):
        self.assertTrue(self.run_js("typeof u.prepareImage === 'function'"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
