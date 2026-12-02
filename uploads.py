"""Stream uploads to temporary disk storage.

The application accepts files up to 1 GiB, so nothing here may hold a whole
upload in memory. ``stream_upload`` copies the incoming ``UploadFile`` in
bounded chunks to a private temporary file, validates the real bytes (magic
signatures, not extensions), enforces the per-type limit while writing, and
guarantees cleanup through the returned context manager.

The module is deliberately independent of the FastAPI app so it can be tested
on its own. It only needs ``fastapi`` for ``HTTPException``.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass

from fastapi import HTTPException, UploadFile

DEFAULT_CHUNK_BYTES = 1024 * 1024          # 1 MiB
DEFAULT_MIN_FREE_BYTES = 64 * 1024 * 1024  # keep 64 MiB free on the device
DISK_CHECK_EVERY_BYTES = 64 * 1024 * 1024

# Declared content type -> accepted magic signatures. The declared type is
# only a hint: the bytes decide what the file really is.
_IMAGE_SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/bmp": (b"BM",),
    "image/tiff": (b"II*\x00", b"MM\x00*"),
}
_PDF_MAGIC = b"%PDF-"


def sniff_content_type(head: bytes) -> str | None:
    """Return the real content type from the first bytes, or ``None``.

    A PDF header is allowed anywhere in the first 1 KiB (the specification
    permits leading junk); image signatures must be at the start.
    """
    if not head:
        return None
    if _PDF_MAGIC in head[:1024]:
        return "application/pdf"
    for content_type, signatures in _IMAGE_SIGNATURES.items():
        if any(head.startswith(signature) for signature in signatures):
            return content_type
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


@dataclass
class UploadedFile:
    """A fully received upload living on disk."""

    path: str
    size: int
    content_type: str
    filename: str

    def cleanup(self) -> None:
        """Delete the temporary file. Safe to call more than once."""
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        except OSError:
            # Cleanup must never mask the original error.
            pass

    def __enter__(self) -> "UploadedFile":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.cleanup()


def _too_large(label: str, limit: int, is_pdf: bool) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail={
            "code": "file_too_large",
            "message": (
                f"{label}: the file is larger than the "
                f"{limit // 1048576} MB limit for "
                f"{'PDF reports' if is_pdf else 'photos'}. "
                "Choose a smaller file and retry."
            ),
            "max_bytes": limit,
            "retryable": False,
        },
    )


def _storage_error(label: str, detail: str = "") -> HTTPException:
    message = (
        f"{label}: the server does not have enough free storage to receive "
        "this file. Free some space and retry."
    )
    if detail:
        message = f"{message} ({detail})"
    return HTTPException(
        status_code=507,
        detail={
            "code": "insufficient_storage",
            "message": message,
            "retryable": True,
        },
    )


def _ensure_free_space(tmp_dir: str, min_free_bytes: int, label: str) -> None:
    try:
        free = shutil.disk_usage(tmp_dir).free
    except OSError as exc:
        raise _storage_error(label, type(exc).__name__) from exc
    if free < min_free_bytes:
        raise _storage_error(
            label, f"only {free // 1048576} MB free, need {min_free_bytes // 1048576} MB"
        )


async def stream_upload(
    file: UploadFile,
    allowed: set[str],
    label: str,
    *,
    max_bytes: int,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    tmp_dir: str | None = None,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
) -> UploadedFile:
    """Receive ``file`` into a temporary file without buffering it in RAM.

    ``allowed`` lists the accepted real content types. The declared content
    type is ignored when the bytes say otherwise, so a renamed executable is
    rejected rather than trusted.
    """
    declared = (file.content_type or "").lower()
    tmp_dir = tmp_dir or tempfile.gettempdir()
    try:
        os.makedirs(tmp_dir, exist_ok=True)
    except OSError as exc:
        raise _storage_error(label, type(exc).__name__) from exc

    _ensure_free_space(tmp_dir, min_free_bytes, label)

    fd, path = tempfile.mkstemp(prefix="nutrisafe-upload-", dir=tmp_dir)
    os.close(fd)
    size = 0
    detected: str | None = None
    next_disk_check = DISK_CHECK_EVERY_BYTES
    received = False

    try:
        with open(path, "wb") as out:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break

                if detected is None:
                    detected = sniff_content_type(chunk)
                    if detected not in allowed:
                        raise HTTPException(
                            status_code=400,
                            detail={
                                "code": "invalid_file",
                                "message": (
                                    f"{label}: the file content is not a supported "
                                    f"{'PDF or image' if 'application/pdf' in allowed else 'image'} "
                                    f"(declared '{declared or 'unknown'}'). "
                                    f"Allowed: {', '.join(sorted(allowed))}."
                                ),
                                "retryable": False,
                            },
                        )

                size += len(chunk)
                if size > max_bytes:
                    raise _too_large(label, max_bytes, detected == "application/pdf")

                if size >= next_disk_check:
                    _ensure_free_space(tmp_dir, min_free_bytes, label)
                    next_disk_check = size + DISK_CHECK_EVERY_BYTES

                out.write(chunk)

        if size == 0:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "empty_file",
                    "message": f"{label}: the uploaded file is empty.",
                    "retryable": True,
                },
            )
        if detected is None:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_file",
                    "message": f"{label}: the file content could not be identified.",
                    "retryable": False,
                },
            )

        uploaded = UploadedFile(
            path=path,
            size=size,
            content_type=detected,
            filename=file.filename or "upload",
        )
        received = True
        return uploaded
    except OSError as exc:
        # ENOSPC and friends: report storage pressure instead of a generic 500.
        raise _storage_error(label, type(exc).__name__) from exc
    except BaseException:
        # Includes cancellation and client disconnects.
        raise
    finally:
        # A partial file must never survive a failure, timeout or cancellation.
        if not received:
            try:
                os.unlink(path)
            except OSError:
                pass
