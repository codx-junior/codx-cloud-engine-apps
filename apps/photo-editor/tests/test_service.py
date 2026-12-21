"""Offline unit and API tests.

These tests never call the real AI endpoint. They exercise the deterministic
renderer, plan validation, out-of-scope policy, and the HTTP fallback path.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

APP_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = APP_ROOT / "src"
sys.path.insert(0, str(SRC_ROOT))

_TEMP_DATA = tempfile.TemporaryDirectory(prefix="cj-photo-editor-test-")
os.environ["PHOTO_EDITOR_DATA_DIR"] = _TEMP_DATA.name
os.environ["AI_API_KEY"] = ""
os.environ["AI_BASE_URL"] = "https://example.invalid/v1"
os.environ["AI_MODEL"] = "test-model"
os.environ["AI_VISION"] = "0"
os.environ["PHOTO_EDITOR_YUNET_MODEL"] = "/nonexistent/yunet.onnx"

import app as service  # noqa: E402
import planner  # noqa: E402
import retouch  # noqa: E402


def gradient_image(width: int = 160, height: int = 120) -> np.ndarray:
    x = np.linspace(0, 255, width, dtype=np.float32)
    y = np.linspace(0, 255, height, dtype=np.float32)
    grid_x, grid_y = np.meshgrid(x, y)
    rgb = np.dstack(
        [
            np.clip(40 + grid_x * 0.6, 0, 255),
            np.clip(70 + grid_y * 0.5, 0, 255),
            np.clip(90 + (grid_x + grid_y) * 0.25, 0, 255),
        ]
    ).astype(np.uint8)
    return rgb


class RetouchTests(unittest.TestCase):
    def test_decode_rejects_non_image(self):
        with self.assertRaises(retouch.ImageDecodeError):
            retouch.decode_image(b"not an image")

    def test_auto_tune_is_deterministic_and_bounded(self):
        rgb = gradient_image()
        first = retouch.auto_tune(rgb, "balanced", 0.8)
        second = retouch.auto_tune(rgb, "balanced", 0.8)
        self.assertEqual(first.shape, rgb.shape)
        self.assertEqual(first.dtype, np.uint8)
        self.assertTrue(np.array_equal(first, second))
        self.assertFalse(np.array_equal(first, rgb))
        self.assertLessEqual(int(first.max()), 255)

    def test_face_shadow_lift_changes_face_and_not_outside(self):
        rgb = np.full((180, 180, 3), 150, dtype=np.uint8)
        rgb[45:135, 45:135] = 70
        rgb[45:90, 45:135] = 120
        faces = [{"x": 45, "y": 45, "w": 90, "h": 90}]
        result = retouch.face_shadow_lift(rgb, faces, 0.8, 0.4)
        self.assertEqual(result.shape, rgb.shape)
        self.assertGreater(
            float(result[90:130, 55:125].mean()),
            float(rgb[90:130, 55:125].mean()),
        )
        self.assertTrue(np.array_equal(result[:30, :30], rgb[:30, :30]))

    def test_face_shadow_lift_requires_face(self):
        with self.assertRaises(retouch.RetouchError):
            retouch.face_shadow_lift(gradient_image(), [], 0.4, 0.4)

    def test_render_plan_rejects_unknown_operation(self):
        with self.assertRaises(retouch.RetouchError):
            retouch.render_plan(
                gradient_image(),
                {"ops": [{"op": "makeup", "params": {}}]},
                [],
            )


class PlannerTests(unittest.TestCase):
    def analysis(self, faces: int = 0) -> dict:
        return {
            "faces": [{"index": i} for i in range(faces)],
            "suggestions": {
                "auto_tune": {"style": "natural", "strength": 0.7},
                "face_shadow_lift": {"applicable": bool(faces), "strength": 0.45, "feather": 0.45},
            },
        }

    def test_out_of_scope_examples(self):
        self.assertIsNotNone(planner.out_of_scope_reason("Face makeup, small changes"))
        self.assertIsNotNone(planner.out_of_scope_reason("Fit dress to my body"))
        self.assertIsNotNone(planner.out_of_scope_reason("Small changes in the face"))
        self.assertIsNotNone(planner.out_of_scope_reason("Retouch my face"))
        self.assertIsNone(planner.out_of_scope_reason("Remove the shadows around the face"))
        self.assertIsNone(planner.out_of_scope_reason("Auto tune this photo"))
        self.assertIsNone(planner.out_of_scope_reason("Auto tune this photo and remove face shadows"))

    def test_normalize_clamps_and_deduplicates(self):
        plan = planner.normalize_plan(
            {
                "intent": "auto_tune",
                "summary": "test",
                "ops": [
                    {"op": "auto_tune", "params": {"style": "unknown", "strength": 5}},
                    {"op": "auto_tune", "params": {"strength": 0.2}},
                ],
            },
            self.analysis(),
        )
        self.assertFalse(plan["unsupported"])
        self.assertEqual(len(plan["ops"]), 1)
        self.assertEqual(plan["ops"][0]["params"]["style"], "natural")
        self.assertEqual(plan["ops"][0]["params"]["strength"], 1.0)

    def test_normalize_rejects_unknown_operation(self):
        with self.assertRaises(planner.PlannerError):
            planner.normalize_plan(
                {"ops": [{"op": "dress_adjust", "params": {}}]}, self.analysis()
            )

    def test_face_shadow_without_face_is_unsupported(self):
        plan = planner.normalize_plan(
            {"ops": [{"op": "face_shadow_lift", "params": {}}]}, self.analysis(0)
        )
        self.assertTrue(plan["unsupported"])
        self.assertEqual(plan["ops"], [])

    def test_fallback_plans(self):
        auto = planner.heuristic_plan("Auto tune this photo", self.analysis())
        self.assertEqual([op["op"] for op in auto["ops"]], ["auto_tune"])
        both = planner.heuristic_plan(
            "Auto tune and remove the shadows around the face", self.analysis(1)
        )
        self.assertEqual(
            [op["op"] for op in both["ops"]], ["auto_tune", "face_shadow_lift"]
        )
        no_face = planner.heuristic_plan(
            "Remove the shadows around the face", self.analysis(0)
        )
        self.assertTrue(no_face["unsupported"])

    def test_unrequested_ai_operation_triggers_fallback(self):
        config = planner.AIConfig(api_key="test", vision=False)
        raw = {
            "intent": "both",
            "summary": "added an unrequested face edit",
            "ops": [
                {"op": "auto_tune", "params": {"style": "natural", "strength": 0.7}},
                {"op": "face_shadow_lift", "params": {"strength": 0.4}},
            ],
        }
        with patch.object(planner, "_chat", return_value=(raw, {})):
            plan, info = planner.plan_edit(
                "Auto tune this photo", self.analysis(1), None, config
            )
        self.assertEqual([op["op"] for op in plan["ops"]], ["auto_tune"])
        self.assertTrue(info["fallback"])
        self.assertEqual(info["provider"], "heuristic-fallback")

    def test_ai_unsupported_decision_is_respected(self):
        config = planner.AIConfig(api_key="test", vision=False)
        raw = {
            "intent": "unsupported",
            "summary": "No face detected.",
            "unsupported": True,
            "unsupported_reason": "No face detected.",
            "ops": [],
        }
        with patch.object(planner, "_chat", return_value=(raw, {})):
            plan, info = planner.plan_edit(
                "Remove the shadows around the face.", self.analysis(0), None, config
            )
        self.assertTrue(plan["unsupported"])
        self.assertFalse(info["fallback"])
        self.assertEqual(info["provider"], "openai-compatible")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = service.app.test_client()

    def test_health_and_info(self):
        healthy = self.client.get("/healthz")
        self.assertEqual(healthy.status_code, 200)
        self.assertTrue(healthy.get_json()["ok"])
        info = self.client.get("/api/v1/info")
        self.assertEqual(info.status_code, 200)
        self.assertEqual(
            info.get_json()["operations"], ["auto_tune", "face_shadow_lift"]
        )

    def test_fallback_edit_returns_script_and_preview(self):
        rgb = gradient_image(320, 240)
        buffer = io.BytesIO()
        Image.fromarray(rgb, "RGB").save(buffer, format="JPEG", quality=90)
        buffer.seek(0)
        response = self.client.post(
            "/api/v1/edit",
            data={
                "photo": (buffer, "gradient.jpg"),
                "request": "Auto tune this photo",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertTrue(payload["supported"])
        self.assertTrue(payload["planner"]["fallback"])
        self.assertEqual(payload["plan"]["ops"][0]["op"], "auto_tune")
        self.assertIn("preview", payload)
        self.assertTrue(payload["result_url"].endswith("/result"))
        result = self.client.get(payload["result_url"])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.mimetype, "image/png")
        result.close()

    def test_unsupported_request_is_declined(self):
        rgb = gradient_image(320, 240)
        buffer = io.BytesIO()
        Image.fromarray(rgb, "RGB").save(buffer, format="JPEG", quality=90)
        buffer.seek(0)
        response = self.client.post(
            "/api/v1/edit",
            data={
                "photo": (buffer, "gradient.jpg"),
                "request": "Fit dress to my body",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertFalse(payload["supported"])
        self.assertEqual(payload["plan"]["ops"], [])
        self.assertIsNone(payload["planner"]["fallback_reason"])

    def test_face_shadow_request_without_face_is_declined(self):
        rgb = gradient_image(320, 240)
        buffer = io.BytesIO()
        Image.fromarray(rgb, "RGB").save(buffer, format="JPEG", quality=90)
        buffer.seek(0)
        response = self.client.post(
            "/api/v1/edit",
            data={
                "photo": (buffer, "gradient.jpg"),
                "request": "Remove the shadows around the face.",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertFalse(payload["supported"])
        self.assertEqual(payload["plan"]["ops"], [])
        self.assertIn("No face", payload["message"])

    def test_missing_photo_is_a_client_error(self):
        response = self.client.post(
            "/api/v1/edit",
            data={"request": "Auto tune this photo"},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["ok"])


if __name__ == "__main__":
    unittest.main()
