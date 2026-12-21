"""Controlled, non-generative face makeup.

Dense facial landmarks come from MediaPipe Face Landmarker. These landmarks
drive soft masks for lips, skin, eyes/brows (protected) and cheeks. The
operations only change color/texture inside masks; they never reshape the face.
"""

from __future__ import annotations

import os

import cv2
import numpy as np

from retouch import _lab_to_rgb, _rgb_to_lab


class MakeupError(ValueError):
    """Makeup cannot be applied to this image."""


DEFAULT_MODEL = "/opt/cj-photo-editor/models/face_landmarker.task"

# MediaPipe Face Mesh indices used by the Phase 2 makeup masks.
FACE_OVAL = [
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365,
    379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93,
    234, 127, 162, 21, 54, 103, 67, 109,
]
LIP_OUTER = [
    61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269,
    267, 0, 37, 39, 40, 185,
]
LIP_INNER = [
    78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308, 415, 310, 311,
    312, 13, 82, 81, 80, 191,
]
RIGHT_EYE = [33, 7, 163, 144, 145, 153, 154, 155, 133, 246, 161, 160, 159, 158, 157, 173]
LEFT_EYE = [263, 249, 390, 373, 374, 380, 381, 382, 362, 466, 388, 387, 386, 385, 384, 398]
RIGHT_BROW = [46, 53, 52, 65, 55, 70, 63, 105, 66, 107]
LEFT_BROW = [276, 283, 282, 295, 285, 300, 293, 334, 296, 336]

_RIGHT_CHEEK = 50
_LEFT_CHEEK = 280

LIP_SHADES = {
    "nude": "#b86b5f",
    "rose": "#b85067",
    "coral": "#c95d4e",
    "berry": "#8f3356",
    "red": "#b42b34",
}

BLUSH_SHADES = {
    "peach": "#e2957c",
    "rose": "#d37f8b",
    "terracotta": "#c8785c",
}


def model_path() -> str:
    return os.environ.get("PHOTO_EDITOR_FACE_LANDMARKER_MODEL", DEFAULT_MODEL)


def is_available() -> bool:
    path = model_path()
    return bool(path) and os.path.isfile(path)


def _mediapipe():
    # Native LiteRT logging is noisy and does not belong in request logs.
    os.environ.setdefault("GLOG_minloglevel", "2")
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    try:
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision
    except ImportError as exc:  # pragma: no cover - installation-dependent
        raise MakeupError("The face-landmark runtime is not installed.") from exc
    return mp, mp_python, vision


def detect_landmarks(rgb: np.ndarray) -> list[np.ndarray]:
    """Return dense 2-D face landmarks in the input image's pixel coordinates."""
    path = model_path()
    if not path or not os.path.isfile(path):
        raise MakeupError("The face-landmark model is not installed.")
    mp, mp_python, vision = _mediapipe()
    height, width = rgb.shape[:2]
    scale = min(1.0, 1280.0 / max(height, width))
    if scale < 1.0:
        small = cv2.resize(
            rgb,
            (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = rgb
    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(small))
    options = vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=path),
        output_face_blendshapes=False,
        output_facial_transformation_matrixes=False,
        num_faces=5,
        running_mode=vision.RunningMode.IMAGE,
    )
    try:
        with vision.FaceLandmarker.create_from_options(options) as landmarker:
            result = landmarker.detect(mp_image)
    except Exception as exc:  # native detector failures vary by platform
        raise MakeupError("Face landmarks could not be detected.") from exc
    faces: list[np.ndarray] = []
    for face in result.face_landmarks or []:
        points = np.array(
            [[landmark.x * width, landmark.y * height] for landmark in face],
            dtype=np.float32,
        )
        faces.append(points)
    return faces


def _polygon(points: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    mask = np.zeros(shape, dtype=np.uint8)
    polygon = np.round(points).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillPoly(mask, [polygon], 255, lineType=cv2.LINE_AA)
    return mask.astype(np.float32) / 255.0


def _hull(points: np.ndarray) -> np.ndarray:
    return cv2.convexHull(np.asarray(points, dtype=np.float32)).reshape(-1, 2)


def _face_scale(landmarks: np.ndarray) -> float:
    return float(max(30.0, np.linalg.norm(landmarks[454] - landmarks[234])))


def _feather(mask: np.ndarray, sigma: float) -> np.ndarray:
    return cv2.GaussianBlur(mask, (0, 0), max(0.6, sigma)).astype(np.float32)


def _face_masks(landmarks: np.ndarray, shape: tuple[int, int]) -> dict[str, np.ndarray]:
    width = _face_scale(landmarks)
    face = _polygon(landmarks[FACE_OVAL], shape)
    lips = np.clip(
        _polygon(landmarks[LIP_OUTER], shape)
        - _polygon(landmarks[LIP_INNER], shape),
        0.0,
        1.0,
    )
    eye_polygons = [
        _polygon(_hull(landmarks[indices]), shape)
        for indices in (RIGHT_EYE, LEFT_EYE)
    ]
    brow_polygons = [
        _polygon(_hull(landmarks[indices]), shape)
        for indices in (RIGHT_BROW, LEFT_BROW)
    ]
    eyes = np.maximum.reduce(eye_polygons)
    brows = np.maximum.reduce(brow_polygons)
    protection = np.maximum.reduce(
        [
            _feather(eyes, width * 0.006),
            _feather(brows, width * 0.006),
            _feather(lips, width * 0.006),
        ]
    )
    skin = face * (1.0 - np.clip(protection * 1.15, 0.0, 1.0))
    return {
        "face": face,
        "lips": _feather(lips, width * 0.005),
        "eyes": eyes,
        "brows": brows,
        "skin": skin,
        "width": width,
    }


def _hex_to_lab(value: str) -> np.ndarray:
    raw = value.lstrip("#")
    rgb = np.array(
        [[int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)]],
        dtype=np.float32,
    ).reshape(1, 1, 3) / 255.0
    return _rgb_to_lab(rgb)[0, 0]


def _apply_color_mask(
    rgb: np.ndarray,
    mask: np.ndarray,
    target_hex: str,
    strength: float,
    *,
    luminance_weight: float,
    chroma_weight: float,
) -> np.ndarray:
    arr = rgb.astype(np.float32) / 255.0
    lab = _rgb_to_lab(arr)
    target = _hex_to_lab(target_hex)
    alpha = np.clip(mask * strength, 0.0, 1.0)
    lab[..., 0] = lab[..., 0] * (1.0 - luminance_weight * alpha) + target[0] * (
        luminance_weight * alpha
    )
    lab[..., 1] = lab[..., 1] * (1.0 - chroma_weight * alpha) + target[1] * (
        chroma_weight * alpha
    )
    lab[..., 2] = lab[..., 2] * (1.0 - chroma_weight * alpha) + target[2] * (
        chroma_weight * alpha
    )
    out = np.clip(_lab_to_rgb(lab), 0.0, 1.0)
    return (out * 255.0 + 0.5).astype(np.uint8)


def skin_smooth(
    rgb: np.ndarray, landmarks: list[np.ndarray], strength: float = 0.35
) -> np.ndarray:
    """Edge-preserving smoothing restricted to facial skin."""
    strength = float(np.clip(strength, 0.0, 1.0))
    if not landmarks or strength <= 0.0:
        raise MakeupError("No face landmarks are available for skin smoothing.")
    shape = rgb.shape[:2]
    skin = np.zeros(shape, dtype=np.float32)
    for face in landmarks:
        skin = np.maximum(skin, _face_masks(face, shape)["skin"])
    if not bool(skin.any()):
        return rgb.copy()
    # Bilateral filtering preserves major edges (glasses, hair, lips) while
    # reducing pores and blotchiness inside the skin mask.
    smoothed = cv2.bilateralFilter(
        np.ascontiguousarray(rgb), 7, 28, 7
    ).astype(np.float32)
    blend = (skin * (0.62 * strength))[..., None]
    out = rgb.astype(np.float32) * (1.0 - blend) + smoothed * blend
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


def lip_tint(
    rgb: np.ndarray,
    landmarks: list[np.ndarray],
    shade: str = "rose",
    intensity: float = 0.35,
) -> np.ndarray:
    if not landmarks:
        raise MakeupError("No face landmarks are available for lip tint.")
    if shade not in LIP_SHADES:
        raise MakeupError(f"Unsupported lip shade: {shade}")
    intensity = float(np.clip(intensity, 0.0, 1.0))
    if intensity <= 0.0:
        return rgb.copy()
    shape = rgb.shape[:2]
    mask = np.zeros(shape, dtype=np.float32)
    for face in landmarks:
        mask = np.maximum(mask, _face_masks(face, shape)["lips"])
    if not bool(mask.any()):
        return rgb.copy()
    return _apply_color_mask(
        rgb,
        mask,
        LIP_SHADES[shade],
        intensity,
        luminance_weight=0.18,
        chroma_weight=0.82,
    )


def blush(
    rgb: np.ndarray,
    landmarks: list[np.ndarray],
    shade: str = "peach",
    intensity: float = 0.30,
) -> np.ndarray:
    if not landmarks:
        raise MakeupError("No face landmarks are available for blush.")
    if shade not in BLUSH_SHADES:
        raise MakeupError(f"Unsupported blush shade: {shade}")
    intensity = float(np.clip(intensity, 0.0, 1.0))
    if intensity <= 0.0:
        return rgb.copy()
    shape = rgb.shape[:2]
    mask = np.zeros(shape, dtype=np.float32)
    for face in landmarks:
        masks = _face_masks(face, shape)
        face_width = masks["width"]
        per_face = np.zeros(shape, dtype=np.float32)
        for index in (_RIGHT_CHEEK, _LEFT_CHEEK):
            cx, cy = face[index]
            cv2.ellipse(
                per_face,
                (int(round(cx)), int(round(cy + face_width * 0.018))),
                (max(4, int(face_width * 0.145)), max(3, int(face_width * 0.085))),
                0,
                0,
                360,
                1.0,
                -1,
                cv2.LINE_AA,
            )
        per_face = _feather(per_face, face_width * 0.055)
        skin_limit = np.clip(masks["face"] - masks["eyes"] - masks["lips"], 0.0, 1.0)
        mask = np.maximum(mask, per_face * skin_limit)
    if not bool(mask.any()):
        return rgb.copy()
    return _apply_color_mask(
        rgb,
        mask,
        BLUSH_SHADES[shade],
        intensity * 0.62,
        luminance_weight=0.05,
        chroma_weight=0.65,
    )

