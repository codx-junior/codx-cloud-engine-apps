from __future__ import annotations

import io
import json
import mimetypes
import re
import shutil
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Settings
from .db import new_id
from .errors import AppError

IMAGE_MAX_DIMENSION = 2_000
IMAGE_MIN_DIMENSION = 256

_TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".htm",
    ".css",
    ".js",
    ".ts",
    ".py",
    ".ini",
    ".cfg",
    ".conf",
    ".log",
    ".sql",
    ".sh",
    ".rst",
    ".tex",
}

_ATTACHMENT_ID_RE = re.compile(r"^att_[A-Za-z0-9_-]{8,80}$")
_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF", "ICO"}

# Reject pathological decompression-bomb images before Pillow allocates them.
Image.MAX_IMAGE_PIXELS = 50_000_000


def attachment_root(settings: Settings) -> Path:
    return settings.data_dir / "attachments"


def _safe_filename(name: str | None) -> str:
    raw = Path(name or "file").name.strip() or "file"
    cleaned: list[str] = []
    for char in raw:
        if char.isalnum() or char in "._- ()[]":
            cleaned.append(char)
        else:
            cleaned.append("_")
    result = "".join(cleaned).strip(" .")
    if not result:
        result = "file"
    if len(result) > 140:
        suffix = Path(result).suffix[:16]
        result = result[: 140 - len(suffix)] + suffix
    return result


def _guess_content_type(filename: str, provided: str | None) -> str:
    guessed = mimetypes.guess_type(filename)[0]
    if guessed:
        return guessed
    if provided and "/" in provided:
        return provided
    return "application/octet-stream"


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(
        buffer,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
    )
    return buffer.getvalue()


def _encode_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _fit_image(
    image: Image.Image,
    *,
    fmt: str,
    max_bytes: int,
) -> tuple[bytes, tuple[int, int]] | None:
    base = image.copy()
    if max(base.size) > IMAGE_MAX_DIMENSION:
        base.thumbnail((IMAGE_MAX_DIMENSION, IMAGE_MAX_DIMENSION), Image.Resampling.LANCZOS)

    scale = 1.0
    for _ in range(32):
        if scale >= 0.999:
            work = base
        else:
            work = base.resize(
                (
                    max(1, int(base.width * scale)),
                    max(1, int(base.height * scale)),
                ),
                Image.Resampling.LANCZOS,
            )
        if fmt == "PNG":
            data = _encode_png(work)
            if len(data) <= max_bytes:
                return data, work.size
        else:
            for quality in (88, 80, 72, 64, 56, 48, 40, 32):
                data = _encode_jpeg(work, quality)
                if len(data) <= max_bytes:
                    return data, work.size
        if min(work.size) <= IMAGE_MIN_DIMENSION:
            break
        scale *= 0.82

    # Very small remaining images should always fit with an aggressive JPEG.
    work = base.copy()
    work.thumbnail((IMAGE_MIN_DIMENSION, IMAGE_MIN_DIMENSION), Image.Resampling.LANCZOS)
    if fmt == "PNG":
        return None
    for quality in (64, 48, 32, 20, 12):
        data = _encode_jpeg(work, quality)
        if len(data) <= max_bytes:
            return data, work.size
    return None


def _process_image(
    data: bytes,
    filename: str,
    max_bytes: int,
) -> dict[str, Any] | None:
    try:
        with Image.open(io.BytesIO(data)) as source:
            source_format = (source.format or "").upper()
            if source_format and source_format not in _IMAGE_FORMATS:
                return None
            source.seek(0)
            source.load()
            image = ImageOps.exif_transpose(source)
            has_alpha = image.mode in {"RGBA", "LA"} or (
                image.mode == "P" and "transparency" in image.info
            )
            if has_alpha:
                image = image.convert("RGBA")
            else:
                image = image.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    except Image.DecompressionBombError as exc:
        raise AppError(
            "attachment_image_too_large",
            f"{filename} is an image with too many pixels to process safely.",
            status_code=422,
        ) from exc

    stem = Path(filename).stem or "image"
    if has_alpha:
        fitted = _fit_image(image, fmt="PNG", max_bytes=max_bytes)
        if fitted is not None:
            return {
                "data": fitted[0],
                "name": stem + ".png",
                "content_type": "image/png",
                "kind": "image",
                "width": fitted[1][0],
                "height": fitted[1][1],
            }

        # Transparent images that cannot meet the size limit as PNG are
        # flattened onto white and saved as JPEG.
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.getchannel("A"))
        image = background

    fitted = _fit_image(image, fmt="JPEG", max_bytes=max_bytes)
    if fitted is None:
        raise AppError(
            "attachment_image_too_large",
            f"{filename} could not be resized below {max_bytes // 1024} KB.",
            status_code=422,
        )
    return {
        "data": fitted[0],
        "name": stem + ".jpg",
        "content_type": "image/jpeg",
        "kind": "image",
        "width": fitted[1][0],
        "height": fitted[1][1],
    }


def store_attachment(
    settings: Settings,
    *,
    filename: str | None,
    content_type: str | None,
    data: bytes,
) -> dict[str, Any]:
    if len(data) > settings.attachment_max_bytes:
        raise AppError(
            "attachment_too_large",
            f"Each attachment is limited to {settings.attachment_max_bytes // (1024 * 1024)} MB.",
            status_code=413,
        )

    safe_name = _safe_filename(filename)
    processed = _process_image(
        data,
        safe_name,
        max_bytes=settings.attachment_image_max_bytes,
    )
    if processed is not None:
        final_data = processed["data"]
        final_name = processed["name"]
        final_content_type = processed["content_type"]
        kind = processed["kind"]
        width = processed["width"]
        height = processed["height"]
    else:
        final_data = data
        final_name = safe_name
        extension = Path(final_name).suffix.lower()
        final_content_type = _guess_content_type(final_name, content_type)
        kind = (
            "text"
            if extension in _TEXT_EXTENSIONS or final_content_type.startswith("text/")
            else "file"
        )
        width = None
        height = None

    attachment_id = new_id("att")
    directory = attachment_root(settings) / attachment_id
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / final_name
    path.write_bytes(final_data)
    metadata: dict[str, Any] = {
        "id": attachment_id,
        "name": final_name,
        "content_type": final_content_type,
        "size": len(final_data),
        "kind": kind,
        "width": width,
        "height": height,
        "path": str(path),
        "created_at": time.time(),
    }
    (directory / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    return metadata


def delete_attachment(settings: Settings, attachment_id: str) -> None:
    if not _ATTACHMENT_ID_RE.match(attachment_id):
        return
    shutil.rmtree(attachment_root(settings) / attachment_id, ignore_errors=True)


def load_attachment(settings: Settings, attachment_id: str) -> dict[str, Any]:
    if not _ATTACHMENT_ID_RE.match(attachment_id):
        raise AppError("not_found", "Attachment was not found.", status_code=404)
    directory = attachment_root(settings) / attachment_id
    meta_file = directory / "meta.json"
    if not meta_file.is_file():
        raise AppError("not_found", "Attachment was not found.", status_code=404)
    try:
        metadata = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AppError("not_found", "Attachment was not found.", status_code=404) from exc
    path = Path(str(metadata.get("path") or "")).resolve()
    try:
        path.relative_to(directory.resolve())
    except ValueError:
        raise AppError("not_found", "Attachment was not found.", status_code=404) from None
    if not path.is_file():
        raise AppError("not_found", "Attachment was not found.", status_code=404)
    metadata["path"] = str(path)
    return metadata


def load_attachments(settings: Settings, attachment_ids: list[str]) -> list[dict[str, Any]]:
    if len(attachment_ids) > settings.attachment_max_count:
        raise AppError(
            "too_many_attachments",
            f"At most {settings.attachment_max_count} attachments can be sent with one message.",
            status_code=422,
        )
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for attachment_id in attachment_ids:
        if attachment_id in seen:
            continue
        seen.add(attachment_id)
        result.append(load_attachment(settings, attachment_id))
    return result
