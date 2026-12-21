"""Deterministic delivery/export operations."""

from __future__ import annotations

import numpy as np
from PIL import Image


INSTAGRAM_SIZE = (1080, 1350)


def _largest_face_box(faces: list[dict] | None) -> tuple[int, int, int, int] | None:
    best: tuple[int, int, int, int] | None = None
    best_area = 0
    for face in faces or []:
        box = face.get("box") if isinstance(face.get("box"), dict) else face
        if not isinstance(box, dict) or not all(k in box for k in ("x", "y", "w", "h")):
            continue
        x, y, w, h = (int(box[k]) for k in ("x", "y", "w", "h"))
        if w > 0 and h > 0 and w * h > best_area:
            best = (x, y, w, h)
            best_area = w * h
    return best


def _crop_for_instagram(
    width: int, height: int, face_box: tuple[int, int, int, int] | None
) -> tuple[int, int, int, int]:
    if face_box:
        fx, fy, fw, fh = face_box
        center_x = fx + fw / 2.0
        center_y = fy + fh / 2.0
        target_w = round(fw * 2.60)
    else:
        center_x = width / 2.0
        center_y = height / 2.0
        target_w = min(width, round(height * 4.0 / 5.0))

    target_w = max(16, min(target_w, width))
    crop_w = min(target_w, round(height * 4.0 / 5.0))
    crop_h = min(height, round(crop_w * 5.0 / 4.0))
    crop_w = min(width, round(crop_h * 4.0 / 5.0))

    left = round(center_x - crop_w / 2.0)
    top = round(center_y - 0.47 * crop_h)
    left = max(0, min(width - crop_w, left))
    top = max(0, min(height - crop_h, top))
    return left, top, left + crop_w, top + crop_h


def export_instagram_feed(
    rgb: np.ndarray,
    alpha: np.ndarray | None,
    faces: list[dict] | None,
    size: tuple[int, int] = INSTAGRAM_SIZE,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Face-aware 4:5 crop, resized to 1080x1350.

    This changes framing only. It does not generate, synthesize or reconstruct
    fabric/background pixels.
    """
    height, width = rgb.shape[:2]
    face_box = _largest_face_box(faces)
    box = _crop_for_instagram(width, height, face_box)
    image = Image.fromarray(np.asarray(rgb, dtype=np.uint8), "RGB").crop(box)
    image = image.resize(size, Image.Resampling.LANCZOS)
    out_alpha = None
    if alpha is not None:
        alpha_image = Image.fromarray(np.asarray(alpha, dtype=np.uint8), "L").crop(box)
        alpha_image = alpha_image.resize(size, Image.Resampling.LANCZOS)
        out_alpha = np.asarray(alpha_image, dtype=np.uint8)
    return np.asarray(image, dtype=np.uint8), out_alpha

