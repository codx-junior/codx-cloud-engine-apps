"""Deterministic analysis and rendering primitives for Phase 1.

The AI planner only chooses a small set of semantic operations. This module is
the trusted renderer: every operation is a deterministic transform of the
uploaded base photo. No generative models are used here.
"""

from __future__ import annotations

import io
import os
import warnings
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

ALLOWED_FORMATS = {"JPEG", "MPO", "PNG", "WEBP"}
MAX_PIXELS = 16_000_000

STYLE_PARAMS: dict[str, dict[str, float]] = {
    "natural": {
        "wb": 0.10,
        "contrast": 0.55,
        "gamma_target": 0.48,
        "saturation": 0.05,
        "sharpen": 0.25,
    },
    "balanced": {
        "wb": 0.18,
        "contrast": 0.75,
        "gamma_target": 0.48,
        "saturation": 0.12,
        "sharpen": 0.35,
    },
    "vibrant": {
        "wb": 0.18,
        "contrast": 0.95,
        "gamma_target": 0.50,
        "saturation": 0.20,
        "sharpen": 0.45,
    },
}


class ImageDecodeError(ValueError):
    """The upload is not a supported, safely sized image."""


class RetouchError(ValueError):
    """A requested deterministic operation cannot be applied."""


@dataclass(frozen=True)
class DecodedImage:
    rgb: np.ndarray
    alpha: np.ndarray | None
    icc_profile: bytes | None
    source_format: str
    source_mode: str


def decode_image(data: bytes) -> DecodedImage:
    """Decode an uploaded image, applying EXIF orientation and validating size."""
    if not data:
        raise ImageDecodeError("The photo is empty.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            source_format = (image.format or "").upper()
            if source_format not in ALLOWED_FORMATS:
                raise ImageDecodeError(
                    "Unsupported image format. Upload a JPEG, PNG, or WebP photo."
                )
            if image.width * image.height > MAX_PIXELS:
                raise ImageDecodeError(
                    f"Photo is too large ({image.width}×{image.height}). "
                    f"The limit is {MAX_PIXELS:,} pixels."
                )
            source_mode = image.mode
            icc_profile = image.info.get("icc_profile")
            image.load()
    except ImageDecodeError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        Image.UnidentifiedImageError,
        OSError,
        ValueError,
    ) as exc:
        # Pillow errors can include crafted payload details; keep the API response generic.
        raise ImageDecodeError("The upload is not a readable image.") from exc

    try:
        image = ImageOps.exif_transpose(image)
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        if has_alpha:
            rgba = image.convert("RGBA")
            alpha = np.asarray(rgba.getchannel("A"), dtype=np.uint8).copy()
            rgb = np.asarray(rgba.convert("RGB"), dtype=np.uint8).copy()
        else:
            alpha = None
            rgb = np.asarray(image.convert("RGB"), dtype=np.uint8).copy()
    except (OSError, ValueError) as exc:
        raise ImageDecodeError("The upload is not a readable image.") from exc

    if rgb.shape[0] < 16 or rgb.shape[1] < 16:
        raise ImageDecodeError("The photo is too small; use an image at least 16×16 pixels.")
    return DecodedImage(
        rgb=rgb,
        alpha=alpha,
        icc_profile=icc_profile,
        source_format=source_format,
        source_mode=source_mode,
    )


def encode_png(
    rgb: np.ndarray, alpha: np.ndarray | None = None, icc_profile: bytes | None = None
) -> bytes:
    image = Image.fromarray(np.asarray(rgb, dtype=np.uint8), "RGB")
    if alpha is not None:
        image.putalpha(Image.fromarray(np.asarray(alpha, dtype=np.uint8), "L"))
    output = io.BytesIO()
    kwargs: dict[str, Any] = {"format": "PNG", "compress_level": 6}
    if icc_profile:
        kwargs["icc_profile"] = icc_profile
    image.save(output, **kwargs)
    return output.getvalue()


def encode_preview(
    rgb: np.ndarray,
    alpha: np.ndarray | None = None,
    *,
    max_size: int = 1100,
    quality: int = 86,
) -> bytes:
    """Create a small, opaque JPEG preview for the browser or the AI planner."""
    image = Image.fromarray(np.asarray(rgb, dtype=np.uint8), "RGB")
    if alpha is not None:
        rgba = image.convert("RGBA")
        rgba.putalpha(Image.fromarray(np.asarray(alpha, dtype=np.uint8), "L"))
        background = Image.new("RGB", rgba.size, (246, 246, 244))
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=quality, optimize=True, progressive=True)
    return output.getvalue()


def _luma(rgb: np.ndarray) -> np.ndarray:
    return 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]


def _rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(np.asarray(rgb, dtype=np.float32), cv2.COLOR_RGB2LAB)


def _lab_to_rgb(lab: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(np.asarray(lab, dtype=np.float32), cv2.COLOR_LAB2RGB)


def _smoothstep(values: np.ndarray, lower: float, upper: float) -> np.ndarray:
    if upper <= lower:
        return np.zeros_like(values, dtype=np.float32)
    scaled = np.clip((values - lower) / (upper - lower), 0.0, 1.0)
    return (scaled * scaled * (3.0 - 2.0 * scaled)).astype(np.float32)


_CASCADE_CACHE: dict[str, cv2.CascadeClassifier] = {}


def _cascade(name: str) -> cv2.CascadeClassifier:
    if name not in _CASCADE_CACHE:
        path = f"{cv2.data.haarcascades}{name}"
        classifier = cv2.CascadeClassifier(path)
        if classifier.empty():
            raise RuntimeError(f"OpenCV face cascade is unavailable: {name}")
        _CASCADE_CACHE[name] = classifier
    return _CASCADE_CACHE[name]


def _iou(left: dict[str, int], right: dict[str, int]) -> float:
    x1 = max(left["x"], right["x"])
    y1 = max(left["y"], right["y"])
    x2 = min(left["x"] + left["w"], right["x"] + right["w"])
    y2 = min(left["y"] + left["h"], right["y"] + right["h"])
    intersection = max(0, x2 - x1) * max(0, y2 - y1)
    if not intersection:
        return 0.0
    left_area = left["w"] * left["h"]
    right_area = right["w"] * right["h"]
    return intersection / float(left_area + right_area - intersection)


def _yunet_model_path() -> str:
    return os.environ.get(
        "PHOTO_EDITOR_YUNET_MODEL",
        "/opt/cj-photo-editor/models/face_detection_yunet_2023mar.onnx",
    )


def _face_detector_name() -> str:
    path = _yunet_model_path()
    return "yunet" if path and os.path.isfile(path) else "haar"


def _downscaled_for_detection(rgb: np.ndarray) -> tuple[np.ndarray, float]:
    height, width = rgb.shape[:2]
    scale = min(1.0, 960.0 / max(height, width))
    if scale >= 1.0:
        return rgb, scale
    return (
        cv2.resize(
            rgb,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        ),
        scale,
    )


def _detect_yunet_faces(rgb: np.ndarray) -> list[dict[str, Any]]:
    small, scale = _downscaled_for_detection(rgb)
    height, width = rgb.shape[:2]
    try:
        detector = cv2.FaceDetectorYN.create(
            _yunet_model_path(),
            "",
            (small.shape[1], small.shape[0]),
            0.80,
            0.30,
            5000,
        )
        _result, detections = detector.detect(cv2.cvtColor(small, cv2.COLOR_RGB2BGR))
    except (cv2.error, OSError, ValueError):
        return []
    if detections is None:
        return []

    faces: list[dict[str, Any]] = []
    for row in detections:
        x, y, w, h = (float(value) for value in row[:4])
        if w <= 0 or h <= 0:
            continue
        box = {
            "x": max(0, min(width - 1, int(round(x / scale)))),
            "y": max(0, min(height - 1, int(round(y / scale)))),
            "w": max(1, int(round(w / scale))),
            "h": max(1, int(round(h / scale))),
        }
        box["w"] = min(box["w"], width - box["x"])
        box["h"] = min(box["h"], height - box["y"])
        landmarks = []
        for index in range(5):
            px = max(0, min(width - 1, int(round(float(row[4 + index * 2]) / scale))))
            py = max(0, min(height - 1, int(round(float(row[4 + index * 2 + 1]) / scale))))
            landmarks.append([px, py])
        faces.append(
            {
                **box,
                "score": round(float(row[14]), 3),
                "landmarks": landmarks,
            }
        )
    faces.sort(key=lambda item: item["w"] * item["h"], reverse=True)
    return faces[:10]


def _detect_haar_faces(rgb: np.ndarray) -> list[dict[str, Any]]:
    """Fallback detector when the YuNet model is not installed.

    This is deliberately a deterministic detector, not a generative model. It
    returns pixel boxes in the uploaded photo's coordinate space. Haar output
    is noisier on busy backgrounds, so the dominant-face threshold below is
    intentionally conservative.
    """
    height, width = rgb.shape[:2]
    small, scale = _downscaled_for_detection(rgb)

    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gray = cv2.equalizeHist(gray)
    min_side = max(26, int(0.03 * min(gray.shape[:2])))
    boxes: list[dict[str, Any]] = []
    # alt2/alt are substantially more precise on portraits. The default cascade
    # is only a fallback: on busy backgrounds it tends to return hands, ties or
    # flags as extra "faces". Lifting those would damage the photo.
    primary = ("haarcascade_frontalface_alt2.xml", "haarcascade_frontalface_alt.xml")
    for cascade_name in primary:
        rects = _cascade(cascade_name).detectMultiScale(
            gray,
            scaleFactor=1.08,
            minNeighbors=5,
            minSize=(min_side, min_side),
        )
        for x, y, w, h in rects:
            if w <= 0 or h <= 0:
                continue
            box = {
                "x": int(round(x / scale)),
                "y": int(round(y / scale)),
                "w": int(round(w / scale)),
                "h": int(round(h / scale)),
            }
            box["x"] = max(0, min(width - 1, box["x"]))
            box["y"] = max(0, min(height - 1, box["y"]))
            box["w"] = max(1, min(width - box["x"], box["w"]))
            box["h"] = max(1, min(height - box["y"], box["h"]))
            ratio = box["h"] / float(box["w"])
            if 0.65 <= ratio <= 1.65:
                boxes.append(box)

    if not boxes:
        rects = _cascade("haarcascade_frontalface_default.xml").detectMultiScale(
            gray,
            scaleFactor=1.08,
            minNeighbors=6,
            minSize=(min_side, min_side),
        )
        for x, y, w, h in rects:
            if w <= 0 or h <= 0:
                continue
            box = {
                "x": int(round(x / scale)),
                "y": int(round(y / scale)),
                "w": int(round(w / scale)),
                "h": int(round(h / scale)),
            }
            box["x"] = max(0, min(width - 1, box["x"]))
            box["y"] = max(0, min(height - 1, box["y"]))
            box["w"] = max(1, min(width - box["x"], box["w"]))
            box["h"] = max(1, min(height - box["y"], box["h"]))
            if 0.65 <= box["h"] / float(box["w"]) <= 1.65:
                boxes.append(box)

    boxes.sort(key=lambda item: item["w"] * item["h"], reverse=True)
    if boxes:
        largest_area = boxes[0]["w"] * boxes[0]["h"]
        boxes = [
            box for box in boxes if (box["w"] * box["h"]) >= 0.20 * largest_area
        ]
    kept: list[dict[str, Any]] = []
    for box in boxes:
        if all(_iou(box, existing) < 0.35 for existing in kept):
            kept.append(box)
        if len(kept) >= 10:
            break
    return kept


def detect_faces(rgb: np.ndarray) -> list[dict[str, Any]]:
    """Detect faces with YuNet when its model is present, otherwise Haar.

    If a YuNet model is installed its result is authoritative, including an
    empty result; this avoids a noisy second detector inventing faces in a
    background. Haar is only used when the model is unavailable.
    """
    if _face_detector_name() == "yunet":
        return _detect_yunet_faces(rgb)
    return _detect_haar_faces(rgb)


def _face_box(face: dict[str, Any]) -> dict[str, int] | None:
    if not isinstance(face, dict):
        return None
    box = face.get("box") if isinstance(face.get("box"), dict) else face
    if not all(key in box for key in ("x", "y", "w", "h")):
        return None
    try:
        return {
            "x": int(box["x"]),
            "y": int(box["y"]),
            "w": int(box["w"]),
            "h": int(box["h"]),
        }
    except (TypeError, ValueError):
        return None


def _face_statistics(rgb: np.ndarray, faces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not faces:
        return []
    arr = rgb.astype(np.float32) / 255.0
    lab = _rgb_to_lab(arr)
    lightness = lab[..., 0]
    luma = _luma(arr)
    height, width = rgb.shape[:2]
    entries: list[dict[str, Any]] = []
    for index, face in enumerate(faces):
        box = _face_box(face)
        if not box:
            continue
        x, y, w, h = box["x"], box["y"], box["w"], box["h"]
        x2, y2 = min(width, x + w), min(height, y + h)
        patch = lightness[y:y2, x:x2]
        if patch.size == 0:
            continue
        median = float(np.median(patch))
        shadow_ratio = float(np.mean(patch < median * 0.82))
        entry: dict[str, Any] = {
            "index": index,
            "box": {"x": x, "y": y, "w": w, "h": h},
            "box_normalized": {
                "x": round(x / width, 4),
                "y": round(y / height, 4),
                "w": round(w / width, 4),
                "h": round(h / height, 4),
            },
            "luma_median": round(float(np.median(luma[y:y2, x:x2])), 4),
            "shadow_ratio": round(shadow_ratio, 4),
        }
        if face.get("landmarks"):
            entry["landmarks"] = face["landmarks"]
        if face.get("score") is not None:
            entry["score"] = face["score"]
        entries.append(entry)
    return entries


def analyze_image(rgb: np.ndarray, image: DecodedImage | None = None) -> dict[str, Any]:
    """Return compact, user-visible diagnostics and planning hints."""
    arr = rgb.astype(np.float32) / 255.0
    luma = _luma(arr)
    lightness = _rgb_to_lab(arr)[..., 0]
    maximum = arr.max(axis=2)
    minimum = arr.min(axis=2)
    saturation = np.divide(
        maximum - minimum,
        maximum,
        out=np.zeros_like(maximum),
        where=maximum > 1e-6,
    )
    midtone = (luma > 0.12) & (luma < 0.88)
    mid_rgb = arr[midtone] if bool(midtone.any()) else arr.reshape(-1, 3)
    means = mid_rgb.mean(axis=0)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    faces = detect_faces(rgb)
    face_entries = _face_statistics(rgb, faces)
    p05, p50, p95, p99 = [float(value) for value in np.percentile(luma, [5, 50, 95, 99])]
    p01 = float(np.percentile(luma, 0.5))
    p995 = float(np.percentile(luma, 99.5))
    max_shadow_ratio = max((entry["shadow_ratio"] for entry in face_entries), default=0.0)

    face_luma_medians = [entry["luma_median"] for entry in face_entries]
    well_lit_face = bool(face_luma_medians) and max(face_luma_medians) >= 0.52
    if well_lit_face:
        # Do not push an already well-exposed face brighter just because a dark
        # background or dark clothing dragged down the global median.
        style, strength = "natural", 0.70
    elif p50 < 0.36:
        style, strength = "balanced", 0.85
    elif p95 - p05 < 0.48:
        style, strength = "balanced", 0.85
    elif float(saturation.mean()) < 0.22:
        style, strength = "vibrant", 0.80
    else:
        style, strength = "natural", 0.75

    analysis: dict[str, Any] = {
        "image": {
            "width": int(rgb.shape[1]),
            "height": int(rgb.shape[0]),
            "source_format": image.source_format if image else "UNKNOWN",
            "source_mode": image.source_mode if image else "RGB",
            "has_alpha": bool(image.alpha is not None) if image else False,
            "has_icc_profile": bool(image.icc_profile) if image else False,
            "face_detector": _face_detector_name(),
        },
        "tone": {
            "luma_mean": round(float(luma.mean()), 4),
            "luma_median": round(p50, 4),
            "luma_p05": round(p05, 4),
            "luma_p95": round(p95, 4),
            "luma_std": round(float(luma.std()), 4),
            "shadow_clip_pct": round(float(np.mean(luma < 0.01) * 100), 2),
            "highlight_clip_pct": round(float(np.mean(luma > 0.99) * 100), 2),
            "auto_black_point": round(p01, 4),
            "auto_white_point": round(p995, 4),
        },
        "color": {
            "saturation_mean": round(float(saturation.mean()), 4),
            "midtone_mean_rgb": [round(float(value), 4) for value in means],
        },
        "sharpness": {
            "laplacian_variance": round(sharpness, 2),
        },
        "faces": face_entries,
        "suggestions": {
            "auto_tune": {"style": style, "strength": strength},
            "face_shadow_lift": {
                "applicable": bool(face_entries),
                "strength": round(min(0.60, 0.32 + 0.65 * max_shadow_ratio), 2),
                "feather": 0.45,
            },
        },
    }
    return analysis


def auto_tune(
    rgb: np.ndarray,
    style: str = "natural",
    strength: float = 0.75,
    faces: list[dict[str, int]] | None = None,
) -> np.ndarray:
    """Non-generative auto tone, subtle white balance, color and sharpening."""
    style = style if style in STYLE_PARAMS else "natural"
    strength = float(np.clip(strength, 0.0, 1.0))
    if strength <= 0.0:
        return rgb.copy()
    params = STYLE_PARAMS[style]
    arr = rgb.astype(np.float32) / 255.0

    # Gray-world correction restricted to low-saturation midtones. Skin and
    # strongly colored objects are deliberately excluded from the estimate.
    if params["wb"] > 0:
        luma = _luma(arr)
        maximum = arr.max(axis=2)
        minimum = arr.min(axis=2)
        saturation = np.divide(
            maximum - minimum,
            maximum,
            out=np.zeros_like(maximum),
            where=maximum > 1e-6,
        )
        mask = (luma > 0.12) & (luma < 0.88) & (saturation < 0.35)
        if mask.sum() < max(100, int(0.005 * luma.size)):
            mask = (luma > 0.12) & (luma < 0.88)
        if bool(mask.any()):
            channel_means = arr[mask].mean(axis=0)
            if bool(np.all(channel_means > 1e-5)):
                target = float(channel_means.mean())
                gains = target / channel_means
                gains = gains / (float(np.prod(gains)) ** (1.0 / 3.0))
                gains = np.clip(gains, 0.90, 1.10)
                gains = 1.0 + (gains - 1.0) * (params["wb"] * strength)
                arr = np.clip(arr * gains[None, None, :], 0.0, 1.0)

    lab = _rgb_to_lab(arr)
    lightness = lab[..., 0].copy()
    a_channel = lab[..., 1].copy()
    b_channel = lab[..., 2].copy()

    low, high = [float(value) for value in np.percentile(lightness, [0.5, 99.5])]
    if high - low < 1.0:
        high = min(100.0, low + 1.0)
    contrast = min(1.0, params["contrast"] * strength)
    stretched = np.clip((lightness - low) / max(high - low, 1e-4), 0.0, 1.0) * 100.0
    lightness = lightness * (1.0 - contrast) + stretched * contrast

    # Face-aware exposure guard: a bright face must not be brightened further
    # merely because black clothing or a dark background lowered the global median.
    face_lit = False
    if faces:
        face_medians: list[float] = []
        height, width = lightness.shape[:2]
        for face in faces:
            box = _face_box(face)
            if not box:
                continue
            x, y, w, h = box["x"], box["y"], box["w"], box["h"]
            x2, y2 = min(width, x + w), min(height, y + h)
            if x2 > x and y2 > y:
                face_medians.append(float(np.median(lightness[y:y2, x:x2])))
        face_lit = bool(face_medians) and float(np.median(face_medians)) >= 50.0

    median = float(np.clip(np.median(lightness), 1.0, 99.0)) / 100.0
    gamma = float(np.clip(np.log(params["gamma_target"]) / np.log(median), 0.80, 1.25))
    gamma_effective = 1.0 + (gamma - 1.0) * strength
    if face_lit:
        gamma_effective = 1.0
    lightness = 100.0 * np.power(np.clip(lightness / 100.0, 0.0, 1.0), gamma_effective)

    saturation_factor = 1.0 + params["saturation"] * strength
    a_channel *= saturation_factor
    b_channel *= saturation_factor

    if params["sharpen"] > 0:
        blurred = cv2.GaussianBlur(lightness, (0, 0), 1.2)
        lightness = lightness + (params["sharpen"] * strength) * (lightness - blurred)

    lab = np.dstack(
        [np.clip(lightness, 0.0, 100.0), a_channel, b_channel]
    ).astype(np.float32)
    result = np.clip(_lab_to_rgb(lab), 0.0, 1.0)
    return (result * 255.0 + 0.5).astype(np.uint8)


def face_shadow_lift(
    rgb: np.ndarray,
    faces: list[dict[str, Any]],
    strength: float = 0.45,
    feather: float = 0.45,
) -> np.ndarray:
    """Lift midtone shadows inside detected face regions.

    Deep blacks (pupils, nostrils, strong eyeliner) are faded out, and the
    region is feathered to avoid a visible mask boundary. This is a local
    tone/color correction only; it does not synthesize or reshape pixels.
    """
    if not faces:
        raise RetouchError("No face was detected, so face shadows cannot be corrected.")
    strength = float(np.clip(strength, 0.0, 1.0))
    feather = float(np.clip(feather, 0.0, 1.0))
    if strength <= 0.0:
        return rgb.copy()

    arr = rgb.astype(np.float32) / 255.0
    lab = _rgb_to_lab(arr)
    lightness = lab[..., 0].copy()
    a_channel = lab[..., 1].copy()
    b_channel = lab[..., 2].copy()
    height, width = rgb.shape[:2]

    for face in faces:
        box = _face_box(face)
        if not box:
            continue
        x, y, w, h = box["x"], box["y"], box["w"], box["h"]
        if w < 8 or h < 8:
            continue
        ellipse = np.zeros((height, width), dtype=np.float32)
        center = (int(x + w * 0.5), int(y + h * 0.53))
        axes = (max(2, int(w * 0.50)), max(2, int(h * 0.55)))
        cv2.ellipse(ellipse, center, axes, 0, 0, 360, 1.0, -1, cv2.LINE_AA)
        region = ellipse > 0.5
        if not bool(region.any()):
            continue
        values = lightness[region]
        # Use the brighter quartile as the target. A large cast shadow can drag
        # the whole face median down, which would otherwise make the correction
        # under-estimate the person's normally lit skin.
        median = float(np.percentile(values, 75))
        if median <= 1.0:
            continue
        a_median = float(np.median(a_channel[region]))
        b_median = float(np.median(b_channel[region]))
        sigma = max(1.5, min(w, h) * (0.02 + 0.08 * feather))
        feathered = cv2.GaussianBlur(ellipse, (0, 0), sigma)
        protection = np.zeros((height, width), dtype=np.float32)
        landmarks = face.get("landmarks") or []
        if isinstance(landmarks, list) and len(landmarks) == 5:
            try:
                for eye in landmarks[:2]:
                    cv2.ellipse(
                        protection,
                        (int(eye[0]), int(eye[1])),
                        (max(2, int(w * 0.08)), max(2, int(h * 0.05))),
                        0,
                        0,
                        360,
                        1.0,
                        -1,
                        cv2.LINE_AA,
                    )
                mouth_left = landmarks[3]
                mouth_right = landmarks[4]
                mouth_center = (
                    int((mouth_left[0] + mouth_right[0]) / 2),
                    int((mouth_left[1] + mouth_right[1]) / 2),
                )
                cv2.ellipse(
                    protection,
                    mouth_center,
                    (max(2, int(w * 0.20)), max(2, int(h * 0.08))),
                    0,
                    0,
                    360,
                    1.0,
                    -1,
                    cv2.LINE_AA,
                )
                protection = cv2.GaussianBlur(
                    protection, (0, 0), max(1.0, min(w, h) * 0.02)
                )
            except (TypeError, ValueError, IndexError):
                protection = np.zeros((height, width), dtype=np.float32)
        # Prefer shadows; fade deep blacks (eyes, lashes) and highlights.
        band = _smoothstep(lightness, 0.08 * median, 0.30 * median) * (
            1.0 - _smoothstep(lightness, 0.85 * median, 1.10 * median)
        )
        weight = band * feathered * strength
        if bool(protection.any()):
            weight = weight * (1.0 - 0.85 * np.clip(protection, 0.0, 1.0))
        lightness = lightness + 0.85 * weight * (median - lightness)
        # Match shadow chroma to the surrounding face tone, reducing cast.
        a_channel = a_channel + 0.15 * weight * (a_median - a_channel)
        b_channel = b_channel + 0.15 * weight * (b_median - b_channel)

    lab = np.dstack(
        [np.clip(lightness, 0.0, 100.0), a_channel, b_channel]
    ).astype(np.float32)
    result = np.clip(_lab_to_rgb(lab), 0.0, 1.0)
    return (result * 255.0 + 0.5).astype(np.uint8)


def render_plan(
    rgb: np.ndarray,
    plan: dict[str, Any],
    faces: list[dict[str, Any]],
) -> np.ndarray:
    """Execute a validated EditScript plan in order."""
    output = rgb.copy()
    face_boxes = [_face_box(face) for face in faces]
    boxes = [box for box in face_boxes if box]
    for operation in plan.get("ops", []):
        name = operation.get("op")
        params = operation.get("params", {}) or {}
        if name == "auto_tune":
            output = auto_tune(
                output,
                style=str(params.get("style", "natural")),
                strength=float(params.get("strength", 0.75)),
                faces=boxes,
            )
        elif name == "face_shadow_lift":
            output = face_shadow_lift(
                output,
                faces,
                strength=float(params.get("strength", 0.45)),
                feather=float(params.get("feather", 0.45)),
            )
        else:
            raise RetouchError(f"Unsupported EditScript operation: {name}")
    return output
