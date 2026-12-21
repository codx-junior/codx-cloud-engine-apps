"""Render a typed EditScript with all supported Phase 2 providers."""

from __future__ import annotations

from typing import Any

import numpy as np

import delivery
import face_shape
import makeup
import retouch


class PipelineError(ValueError):
    """An operation could not be rendered."""


def render_plan(
    rgb: np.ndarray,
    alpha: np.ndarray | None,
    plan: dict[str, Any],
    faces: list[dict[str, Any]],
) -> tuple[np.ndarray, np.ndarray | None]:
    """Execute a validated EditScript in canonical stage order."""
    output = rgb.copy()
    output_alpha = alpha.copy() if alpha is not None else None
    face_boxes = [box for face in faces if (box := retouch._face_box(face))]
    landmarks: list[np.ndarray] | None = None

    for operation in plan.get("ops", []):
        name = operation.get("op")
        params = operation.get("params", {}) or {}
        if name == "auto_tune":
            output = retouch.auto_tune(
                output,
                style=str(params.get("style", "natural")),
                strength=float(params.get("strength", 0.75)),
                faces=face_boxes,
            )
        elif name == "face_shadow_lift":
            output = retouch.face_shadow_lift(
                output,
                faces,
                strength=float(params.get("strength", 0.45)),
                feather=float(params.get("feather", 0.45)),
            )
        elif name == "face.jawline_refine":
            output, output_alpha = face_shape.refine_jawline(
                output,
                output_alpha,
                faces,
                target=int(params.get("target", -1)),
                jawline=float(params.get("jawline", 0.45)),
                double_chin=float(params.get("double_chin", 0.40)),
            )
            # Landmarks cached for makeup refer to the pre-warp geometry.
            landmarks = None
        elif name in {"makeup.skin_smooth", "makeup.lip_tint", "makeup.blush"}:
            if landmarks is None:
                landmarks = makeup.detect_landmarks(output)
            if not landmarks:
                raise PipelineError("No face was detected for makeup.")
            if name == "makeup.skin_smooth":
                output = makeup.skin_smooth(
                    output, landmarks, strength=float(params.get("strength", 0.35))
                )
            elif name == "makeup.lip_tint":
                output = makeup.lip_tint(
                    output,
                    landmarks,
                    shade=str(params.get("shade", "rose")),
                    intensity=float(params.get("intensity", 0.35)),
                )
            else:
                output = makeup.blush(
                    output,
                    landmarks,
                    shade=str(params.get("shade", "peach")),
                    intensity=float(params.get("intensity", 0.30)),
                )
        elif name == "export.instagram_feed":
            output, output_alpha = delivery.export_instagram_feed(
                output, output_alpha, faces
            )
        else:
            raise PipelineError(f"Unsupported EditScript operation: {name}")
    return output, output_alpha
