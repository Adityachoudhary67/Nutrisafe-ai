"""Memory-conscious image and PDF processing.

Large uploads are never decoded as-is. Images are opened lazily, JPEGs are
drafted to a smaller decode size, the longest edge is capped at 1600 px and the
result is re-encoded as JPEG. PDFs are read one page at a time with hard page,
time, text and AI-context limits, so a 1 GiB report never becomes a 1 GiB
Python object.

Pillow and pypdf are imported defensively: if either is missing the caller gets
a clear ``503`` instead of an import-time crash.
"""

from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass

from fastapi import HTTPException

try:  # Pillow is installed on Termux; keep the app importable without it.
    from PIL import Image, ImageOps, UnidentifiedImageError
    PILLOW_AVAILABLE = True
except Exception:  # pragma: no cover - exercised only on a broken install
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    UnidentifiedImageError = OSError  # type: ignore[assignment,misc]
    PILLOW_AVAILABLE = False

try:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    PYPDF_AVAILABLE = True
except Exception:  # pragma: no cover
    PdfReader = None  # type: ignore[assignment]
    PdfReadError = OSError  # type: ignore[assignment,misc]
    PYPDF_AVAILABLE = False


class MediaError(HTTPException):
    """A user-facing processing failure with a stable machine code."""

    def __init__(self, status_code: int, code: str, message: str,
                 *, retryable: bool = False, **extra) -> None:
        detail = {"code": code, "message": message, "retryable": retryable}
        detail.update(extra)
        super().__init__(status_code=status_code, detail=detail)


@dataclass
class ProcessedImage:
    path: str
    width: int
    height: int
    size: int
    source_format: str
    quality: float

    def cleanup(self) -> None:
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def __enter__(self) -> "ProcessedImage":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.cleanup()


@dataclass
class ExtractedPdf:
    text: str
    ai_text: str
    pages_processed: int
    total_pages: int
    truncated: bool
    chars: int


_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF"}


def _unsupported_format(source_format: str | None) -> MediaError:
    return MediaError(
        400, "invalid_image",
        f"Unsupported image format '{source_format or 'unknown'}'. "
        "Use JPEG, PNG, WebP, GIF, BMP or TIFF.",
    )


def process_image(
    path: str,
    *,
    max_edge: int = 1600,
    quality: float = 0.85,
    max_pixels: int = 60_000_000,
    max_output_bytes: int = 8 * 1024 * 1024,
    tmp_dir: str | None = None,
) -> ProcessedImage:
    """Decode, orient, downscale and re-encode an image as JPEG.

    The original file is never loaded whole. ``draft`` lets Pillow decode JPEGs
    at a reduced scale, and the final JPEG is written to a new temporary file
    that the caller must clean up.
    """
    if not PILLOW_AVAILABLE:
        raise MediaError(
            503, "image_processing_unavailable",
            "Image processing is unavailable because Pillow is not installed "
            "on the server. Install it and retry.",
            retryable=False,
        )

    # Pillow refuses images above twice this value outright and warns above it.
    Image.MAX_IMAGE_PIXELS = max_pixels
    tmp_dir = tmp_dir or tempfile.gettempdir()
    out_path: str | None = None

    try:
        with Image.open(path) as opened:
            source_format = (opened.format or "").upper()
            if source_format not in _IMAGE_FORMATS:
                raise _unsupported_format(source_format)

            width, height = opened.size
            if width <= 0 or height <= 0:
                raise MediaError(400, "invalid_image",
                                 "The image has invalid dimensions.")
            if width * height > max_pixels:
                raise MediaError(
                    400, "image_too_large",
                    f"The image is {width} x {height} pixels, which is above "
                    f"the {max_pixels // 1_000_000} megapixel processing limit. "
                    "Choose a smaller photo.",
                )

            # Decode JPEG at 1/2, 1/4 or 1/8 scale when possible. This is the
            # single biggest memory saving for phone photos.
            try:
                opened.draft("RGB", (max_edge, max_edge))
            except Exception:
                pass

            try:
                opened.seek(0)
            except (EOFError, ValueError):
                pass

            image = ImageOps.exif_transpose(opened)
            rgb = image
            try:
                if image.mode in ("RGBA", "LA", "P"):
                    rgba = image.convert("RGBA")
                    background = Image.new("RGB", rgba.size, (255, 255, 255))
                    background.paste(rgba, mask=rgba.split()[-1])
                    rgba.close()
                    rgb = background
                elif image.mode != "RGB":
                    rgb = image.convert("RGB")
                else:
                    rgb = image

                rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

                fd, out_path = tempfile.mkstemp(
                    prefix="nutrisafe-image-", suffix=".jpg", dir=tmp_dir
                )
                os.close(fd)

                chosen_quality = quality
                for attempt_quality in (quality, 0.7, 0.6):
                    rgb.save(out_path, "JPEG", quality=int(attempt_quality * 100),
                             optimize=True)
                    chosen_quality = attempt_quality
                    if os.path.getsize(out_path) <= max_output_bytes:
                        break
                else:
                    raise MediaError(
                        400, "image_too_large",
                        "The resized image is still too large to analyse. "
                        "Choose a simpler photo.",
                    )

                final_width, final_height = rgb.size
                final_size = os.path.getsize(out_path)
            finally:
                if rgb is not image:
                    rgb.close()
                image.close()

        result = ProcessedImage(
            path=out_path,
            width=final_width,
            height=final_height,
            size=final_size,
            source_format=source_format,
            quality=chosen_quality,
        )
        out_path = None  # ownership moves to the caller
        return result
    except MediaError:
        raise
    except UnidentifiedImageError as exc:
        raise MediaError(
            400, "invalid_image",
            "The file could not be decoded as an image. It may be corrupted "
            "or use an unsupported format.",
        ) from exc
    except Image.DecompressionBombError as exc:
        raise MediaError(
            400, "image_too_large",
            "The image dimensions are too large to decode safely. "
            "Choose a smaller photo.",
        ) from exc
    except OSError as exc:
        raise MediaError(
            400, "invalid_image",
            "The image could not be read. It may be truncated or corrupted.",
        ) from exc
    finally:
        if out_path:
            try:
                os.unlink(out_path)
            except OSError:
                pass


def extract_pdf_text(
    path: str,
    *,
    max_pages: int = 200,
    max_seconds: float = 120.0,
    max_chars: int = 500_000,
    ai_max_chars: int = 60_000,
) -> ExtractedPdf:
    """Extract text page by page without loading the whole PDF into memory.

    Limits are enforced before each page and after each extraction. The AI
    context is a separate, smaller truncation of the same text.
    """
    if not PYPDF_AVAILABLE:
        raise MediaError(
            503, "pdf_processing_unavailable",
            "PDF processing is unavailable because pypdf is not installed on "
            "the server. Install it and retry.",
        )

    started = time.monotonic()
    try:
        reader = PdfReader(path, strict=False)
    except (PdfReadError, OSError, ValueError) as exc:
        raise MediaError(
            400, "invalid_pdf",
            "The PDF could not be read. It may be corrupted or not a real PDF.",
        ) from exc

    try:
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:
                unlocked = 0
            if not unlocked:
                raise MediaError(
                    400, "pdf_encrypted",
                    "The PDF is password-protected. Remove the password and "
                    "upload it again.",
                )

        try:
            total_pages = len(reader.pages)
        except Exception as exc:
            raise MediaError(400, "invalid_pdf",
                             "The PDF page tree could not be read.") from exc

        chunks: list[str] = []
        collected = 0
        pages_processed = 0
        truncated = False
        failed_pages = 0

        for index in range(min(total_pages, max_pages)):
            if time.monotonic() - started > max_seconds:
                truncated = True
                break

            try:
                page = reader.pages[index]
                text = page.extract_text() or ""
            except Exception:
                failed_pages += 1
                continue
            finally:
                page = None  # drop the page reference before the next one

            pages_processed += 1
            if not text:
                continue

            remaining = max_chars - collected
            if len(text) > remaining:
                chunks.append(text[:remaining])
                collected = max_chars
                truncated = True
                break

            chunks.append(text)
            collected += len(text)
            if collected >= max_chars:
                truncated = True
                break

        if total_pages > max_pages:
            truncated = True

        text = "\n".join(chunks).strip()
        if not text:
            if failed_pages and not pages_processed:
                raise MediaError(
                    400, "invalid_pdf",
                    "No page of this PDF could be read. The file may be "
                    "corrupted. Re-export it and retry.",
                )
            raise MediaError(
                422, "pdf_no_text",
                "No selectable text was found in this PDF. It looks like a "
                "scan. Upload clear photos of the report pages instead.",
                retryable=True,
            )

        ai_text = text[:ai_max_chars]
        ai_truncated = truncated or len(text) > ai_max_chars
        if len(text) > ai_max_chars:
            ai_text = ai_text.rstrip() + "\n\n[... report truncated to fit the AI context ...]"

        return ExtractedPdf(
            text=text,
            ai_text=ai_text,
            pages_processed=pages_processed,
            total_pages=total_pages,
            truncated=ai_truncated,
            chars=len(text),
        )
    finally:
        del reader
