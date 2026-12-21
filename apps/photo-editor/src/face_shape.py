"""Targeted, deterministic lower-face refinement.

Jawline and double-chin refinement uses dense MediaPipe landmarks on the
selected face only. A smooth local displacement field narrows the lower jaw and
reduces the submental area. The mouth is protected and the rest of the photo is
not touched. This is geometric retouching, not a generative edit.
"""

from __future__ import annotations

import cv2
import numpy as np

import makeup
from retouch import _face_box


class FaceShapeError(ValueError):
    """The selected face cannot be refined safely."""


# Lower-face contour landmarks, ordered around the jaw. They are used as
# control points for the local displacement field.
JAW_INDICES = [172, 58, 136, 150, 149, 176, 148, 152, 377, 400, 378, 379, 365, 397, 288]

# Strength multipliers. At the default value 0.5 the change is visible but
# natural; the API caps the requested strengths at 1.0.
_JAW_FACTOR = 0.28
_CHIN_FACTOR = 0.20


def _smoothstep(edge0: float, edge1: float, value: np.ndarray) -> np.ndarray:
    span = max(edge1 - edge0, 1e-6)
    t = np.clip((value - edge0) / span, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _target_center(box: dict[str, int]) -> np.ndarray:
    return np.array([box["x"] + box["w"] / 2.0, box["y"] + box["h"] / 2.0])


def _detect_landmarks(rgb: np.ndarray, box: dict[str, int]) -> np.ndarray:
    """Detect one dense landmark set for the selected face box.

    Face Landmarker can miss faces in a crowded frame, while a crop around the
    selected face is much more reliable. Several crop margins are tried and the
    landmark set closest to the selected box center is kept.
    """
    height, width = rgb.shape[:2]
    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    center = _target_center(box)
    # (left, top, right, bottom) margins in face-box units.
    attempts = (
        (0.45, 0.45, 0.45, 1.00),
        (0.15, 0.25, 0.15, 0.55),
        (0.80, 0.80, 0.80, 1.30),
    )
    last_error: Exception | None = None
    for left_m, top_m, right_m, bottom_m in attempts:
        x0 = max(0, int(round(x - w * left_m)))
        y0 = max(0, int(round(y - h * top_m)))
        x1 = min(width, int(round(x + w * (1.0 + right_m))))
        y1 = min(height, int(round(y + h * (1.0 + bottom_m))))
        if x1 - x0 < 16 or y1 - y0 < 16:
            continue
        crop = rgb[y0:y1, x0:x1]
        try:
            candidates = makeup.detect_landmarks(crop)
        except makeup.MakeupError as exc:
            last_error = exc
            continue
        if not candidates:
            continue
        best = None
        best_distance = float("inf")
        for points in candidates:
            candidate_center = points.mean(axis=0) + np.array([x0, y0])
            distance = float(np.linalg.norm(candidate_center - center))
            if distance < best_distance:
                best = points
                best_distance = distance
        if best is not None:
            return best.astype(np.float32) + np.array([x0, y0], dtype=np.float32)
    if last_error is not None:
        raise FaceShapeError("Face landmarks could not be detected for the selected person.") from last_error
    raise FaceShapeError("Face landmarks could not be detected for the selected person.")


def refine_jawline(
    rgb: np.ndarray,
    alpha: np.ndarray | None,
    faces: list[dict],
    target: int,
    jawline: float = 0.45,
    double_chin: float = 0.40,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Narrow the selected lower face and lift the submental area.

    Only the selected face's jaw/chin region is warped. Eyes, nose, mouth,
    hair and the rest of the image are preserved. The result remains a
    deterministic remap of the original pixels.
    """
    if target < 0 or target >= len(faces):
        raise FaceShapeError("The selected face index is not available.")
    box = _face_box(faces[target])
    if not box:
        raise FaceShapeError("The selected face has no usable bounding box.")

    jawline = float(np.clip(jawline, 0.0, 1.0))
    double_chin = float(np.clip(double_chin, 0.0, 1.0))
    if jawline <= 0.0 and double_chin <= 0.0:
        return rgb.copy(), alpha.copy() if alpha is not None else None

    landmarks = _detect_landmarks(rgb, box)
    if len(landmarks) < 455:
        raise FaceShapeError("Face landmarks are incomplete for jawline refinement.")

    # Build a face-local coordinate system that follows the head roll.
    left, right = landmarks[234], landmarks[454]
    u = right - left
    face_width = float(np.linalg.norm(u))
    if face_width < 12.0:
        raise FaceShapeError("The selected face is too small to refine safely.")
    u = u / face_width
    v = np.array([-u[1], u[0]], dtype=np.float32)
    origin = (left + right) / 2.0

    def to_local(points: np.ndarray) -> np.ndarray:
        delta = np.asarray(points, dtype=np.float32) - origin
        return np.stack([delta @ u, delta @ v], axis=-1)

    def to_image(points: np.ndarray) -> np.ndarray:
        local = np.asarray(points, dtype=np.float32)
        return origin + local[..., 0:1] * u + local[..., 1:2] * v

    local = to_local(landmarks)
    chin_local = local[152]
    face_height = float(chin_local[1] - local[10][1])
    if face_height < 18.0:
        raise FaceShapeError("The selected face is too small to refine safely.")
    lip_bottom = float(np.max(local[makeup.LIP_OUTER][:, 1]))
    if chin_local[1] <= lip_bottom:
        raise FaceShapeError("The selected face has an unusable jaw geometry.")

    # The ROI contains the target face and the area under the chin. The rest of
    # the photo, including any other person, is copied back untouched.
    height, width = rgb.shape[:2]
    x0 = max(0, int(round(float(landmarks[:, 0].min()) - 0.45 * face_width)))
    x1 = min(width, int(round(float(landmarks[:, 0].max()) + 0.45 * face_width)))
    y0 = max(0, int(round(float(landmarks[:, 1].min()) - 0.18 * face_height)))
    y1 = min(height, int(round(float(landmarks[:, 1].max()) + 0.45 * face_height)))
    if x1 - x0 < 16 or y1 - y0 < 16:
        return rgb.copy(), alpha.copy() if alpha is not None else None

    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    local_pixels = to_local(np.stack([xx, yy], axis=-1).reshape(-1, 2)).reshape(yy.shape + (2,))
    local_x = local_pixels[..., 0]
    local_y = local_pixels[..., 1]

    # Protect the lips while allowing the lower jaw and chin to move.
    lip_mask = np.zeros((y1 - y0, x1 - x0), dtype=np.float32)
    lip_points = to_image(local[makeup.LIP_OUTER]) - np.array([x0, y0], dtype=np.float32)
    cv2.fillPoly(
        lip_mask,
        [np.round(lip_points).astype(np.int32)],
        1.0,
        lineType=cv2.LINE_AA,
    )
    lip_mask = cv2.GaussianBlur(lip_mask, (0, 0), max(1.0, face_width * 0.035))

    centerline_x = float(chin_local[0])
    sigma = max(5.0, face_width * 0.13)
    jaw_controls: list[tuple[np.ndarray, float, float]] = []
    for idx in JAW_INDICES:
        point = local[idx]
        lateral = centerline_x - float(point[0])
        if abs(lateral) < face_width * 0.12:
            lateral = 0.0
        weight = float(
            np.clip(
                (point[1] - lip_bottom) / (chin_local[1] - lip_bottom + 1e-6),
                0.0,
                1.0,
            )
        )
        jaw_controls.append((point, lateral, weight))

    jaw_weight = np.zeros_like(local_x)
    jaw_dx = np.zeros_like(local_x)
    jaw_dy = np.zeros_like(local_x)
    for point, lateral, weight in jaw_controls:
        gaussian = np.exp(
            -(((local_x - point[0]) ** 2 + (local_y - point[1]) ** 2) / (2.0 * sigma * sigma))
        )
        jaw_weight += gaussian
        jaw_dx += gaussian * lateral * _JAW_FACTOR * jawline * weight
        jaw_dy += gaussian * (-0.02 * face_height * jawline * weight * weight)
    jaw_dx = np.divide(jaw_dx, np.maximum(jaw_weight, 1e-6))
    jaw_dy = np.divide(jaw_dy, np.maximum(jaw_weight, 1e-6))
    jaw_gate = np.clip(jaw_weight / 0.35, 0.0, 1.0)
    jaw_dx *= jaw_gate
    jaw_dy *= jaw_gate

    # Submental control points below the chin. An inverse map that samples
    # lower pixels lifts the skin beneath the chin.
    chin_controls = [
        (np.array([chin_local[0] - 0.22 * face_width, chin_local[1] + 0.04 * face_height], dtype=np.float32), -0.22),
        (np.array([chin_local[0], chin_local[1] + 0.04 * face_height], dtype=np.float32), 0.0),
        (np.array([chin_local[0] + 0.22 * face_width, chin_local[1] + 0.04 * face_height], dtype=np.float32), 0.22),
        (np.array([chin_local[0], chin_local[1] + 0.14 * face_height], dtype=np.float32), 0.0),
    ]
    chin_weight = np.zeros_like(local_x)
    chin_dx = np.zeros_like(local_x)
    chin_dy = np.zeros_like(local_x)
    chin_sigma = sigma * 1.15
    for point, offset in chin_controls:
        gaussian = np.exp(
            -(
                ((local_x - point[0]) ** 2 + (local_y - point[1]) ** 2)
                / (2.0 * chin_sigma * chin_sigma)
            )
        )
        chin_weight += gaussian
        chin_dx += gaussian * (-offset * face_width * 0.02 * double_chin)
        chin_dy += gaussian * (-_CHIN_FACTOR * face_height * double_chin)
    chin_dx = np.divide(chin_dx, np.maximum(chin_weight, 1e-6))
    chin_dy = np.divide(chin_dy, np.maximum(chin_weight, 1e-6))
    chin_gate = np.clip(chin_weight / 0.30, 0.0, 1.0)
    chin_dx *= chin_gate
    chin_dy *= chin_gate

    displacement_x = (jaw_dx + chin_dx) * (1.0 - lip_mask)
    displacement_y = (jaw_dy + chin_dy) * (1.0 - lip_mask)
    src_x = (
        origin[0]
        + (local_x - displacement_x) * u[0]
        + (local_y - displacement_y) * v[0]
        - x0
    )
    src_y = (
        origin[1]
        + (local_x - displacement_x) * u[1]
        + (local_y - displacement_y) * v[1]
        - y0
    )

    output = rgb.copy()
    roi = output[y0:y1, x0:x1]
    output[y0:y1, x0:x1] = cv2.remap(
        roi,
        src_x.astype(np.float32),
        src_y.astype(np.float32),
        interpolation=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REFLECT_101,
    )
    output_alpha = None
    if alpha is not None:
        output_alpha = alpha.copy()
        alpha_roi = output_alpha[y0:y1, x0:x1]
        output_alpha[y0:y1, x0:x1] = cv2.remap(
            alpha_roi,
            src_x.astype(np.float32),
            src_y.astype(np.float32),
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_REFLECT_101,
        )
    return output, output_alpha
