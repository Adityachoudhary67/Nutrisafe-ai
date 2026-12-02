"""Image and PDF processing tests.

Fixtures are real files built with Pillow and pypdf, so these exercise the
same decode/extract paths as production. Everything runs on temporary files
and cleans up after itself.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import media  # noqa: E402
from fixtures import jpeg_bytes, pdf_bytes, png_bytes  # noqa: E402
from pypdf import PdfWriter  # noqa: E402


def _write(tmp_dir, name, data):
    path = os.path.join(tmp_dir, name)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


class ImageProcessingTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = self._tmpdir.name

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_landscape_image_is_resized_and_reencoded_as_jpeg(self):
        source = _write(self.tmp, "wide.png", png_bytes(200, 100))
        result = media.process_image(source, max_edge=100, tmp_dir=self.tmp)
        try:
            self.assertEqual((result.width, result.height), (100, 50))
            self.assertEqual(result.source_format, "PNG")
            self.assertTrue(result.path.endswith(".jpg"))
            from PIL import Image
            with Image.open(result.path) as output:
                self.assertEqual(output.format, "JPEG")
                self.assertEqual(output.size, (100, 50))
        finally:
            result.cleanup()
        self.assertFalse(os.path.exists(result.path))

    def test_portrait_image_keeps_its_aspect_ratio(self):
        source = _write(self.tmp, "tall.png", png_bytes(100, 200))
        result = media.process_image(source, max_edge=100, tmp_dir=self.tmp)
        try:
            self.assertEqual((result.width, result.height), (50, 100))
        finally:
            result.cleanup()

    def test_exif_orientation_is_applied(self):
        # Orientation 6 means "rotate 90 degrees clockwise" on display.
        source = _write(self.tmp, "rotated.jpg",
                        jpeg_bytes(40, 20, orientation=6))
        result = media.process_image(source, max_edge=1600, tmp_dir=self.tmp)
        try:
            self.assertEqual((result.width, result.height), (20, 40))
        finally:
            result.cleanup()

    def test_corrupted_image_is_rejected(self):
        source = _write(self.tmp, "broken.png",
                        b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        with self.assertRaises(media.MediaError) as ctx:
            media.process_image(source, tmp_dir=self.tmp)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "invalid_image")

    def test_unsupported_format_is_rejected(self):
        source = _write(self.tmp, "image.ppm", b"P6\n2 2\n255\n" + b"\x00" * 12)
        with self.assertRaises(media.MediaError) as ctx:
            media.process_image(source, tmp_dir=self.tmp)
        self.assertEqual(ctx.exception.detail["code"], "invalid_image")

    def test_excessive_dimensions_are_rejected_before_decoding(self):
        source = _write(self.tmp, "big.png", png_bytes(200, 100))
        with self.assertRaises(media.MediaError) as ctx:
            media.process_image(source, max_pixels=1000, tmp_dir=self.tmp)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "image_too_large")

    def test_missing_pillow_is_reported_as_503(self):
        source = _write(self.tmp, "ok.png", png_bytes(20, 20))
        with mock.patch.object(media, "PILLOW_AVAILABLE", False):
            with self.assertRaises(media.MediaError) as ctx:
                media.process_image(source, tmp_dir=self.tmp)
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail["code"], "image_processing_unavailable")


class PdfProcessingTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = self._tmpdir.name

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_text_is_extracted_page_by_page(self):
        source = _write(self.tmp, "report.pdf", pdf_bytes("Haemoglobin 11.2", pages=2))
        result = media.extract_pdf_text(source)
        self.assertIn("Haemoglobin 11.2 page 1", result.text)
        self.assertIn("Haemoglobin 11.2 page 2", result.text)
        self.assertEqual(result.pages_processed, 2)
        self.assertFalse(result.truncated)

    def test_page_limit_stops_processing(self):
        source = _write(self.tmp, "many.pdf", pdf_bytes("Marker", pages=5))
        result = media.extract_pdf_text(source, max_pages=2)
        self.assertEqual(result.pages_processed, 2)
        self.assertTrue(result.truncated)
        self.assertIn("page 2", result.text)
        self.assertNotIn("page 3", result.text)

    def test_character_limit_truncates_extracted_text(self):
        source = _write(self.tmp, "chars.pdf", pdf_bytes("Marker", pages=3))
        result = media.extract_pdf_text(source, max_chars=10)
        self.assertEqual(result.chars, 10)
        self.assertTrue(result.truncated)

    def test_ai_context_has_its_own_smaller_limit(self):
        source = _write(self.tmp, "ai.pdf", pdf_bytes("Marker", pages=3))
        result = media.extract_pdf_text(source, max_chars=10_000, ai_max_chars=12)
        self.assertLessEqual(len(result.ai_text), 12 + 60)
        self.assertIn("truncated", result.ai_text.lower())

    def test_time_limit_stops_before_the_next_page(self):
        source = _write(self.tmp, "time.pdf", pdf_bytes("Marker", pages=3))
        # started=0, first page check=0, second page check=1000 -> stop.
        with mock.patch.object(media.time, "monotonic", side_effect=[0, 0, 1000]):
            result = media.extract_pdf_text(source, max_seconds=10)
        self.assertEqual(result.pages_processed, 1)
        self.assertTrue(result.truncated)

    def test_pdf_without_text_is_reported_clearly(self):
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        buffer = io.BytesIO()
        writer.write(buffer)
        source = _write(self.tmp, "scan.pdf", buffer.getvalue())
        with self.assertRaises(media.MediaError) as ctx:
            media.extract_pdf_text(source)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["code"], "pdf_no_text")

    def test_encrypted_pdf_is_reported_clearly(self):
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.encrypt("secret")
        buffer = io.BytesIO()
        writer.write(buffer)
        source = _write(self.tmp, "locked.pdf", buffer.getvalue())
        with self.assertRaises(media.MediaError) as ctx:
            media.extract_pdf_text(source)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.detail["code"], "pdf_encrypted")

    def test_corrupted_pdf_is_rejected(self):
        source = _write(self.tmp, "broken.pdf", b"%PDF-1.4\n" + b"garbage")
        with self.assertRaises(media.MediaError) as ctx:
            media.extract_pdf_text(source)
        self.assertIn(ctx.exception.detail["code"], {"invalid_pdf", "pdf_no_text"})

    def test_missing_pypdf_is_reported_as_503(self):
        source = _write(self.tmp, "ok.pdf", pdf_bytes())
        with mock.patch.object(media, "PYPDF_AVAILABLE", False):
            with self.assertRaises(media.MediaError) as ctx:
                media.extract_pdf_text(source)
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.detail["code"], "pdf_processing_unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
