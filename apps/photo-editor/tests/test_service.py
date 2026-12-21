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
os.environ["PHOTO_EDITOR_FACE_LANDMARKER_MODEL"] = "/nonexistent/face_landmarker.task"

import app as service  # noqa: E402
import delivery  # noqa: E402
import face_shape  # noqa: E402
import makeup  # noqa: E402
import pipeline  # noqa: E402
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


def synthetic_face_landmarks() -> np.ndarray:
    landmarks = np.zeros((478, 2), dtype=np.float32)
    landmarks[:] = [200.0, 180.0]
    landmarks[234] = [100.0, 200.0]
    landmarks[454] = [300.0, 200.0]
    landmarks[10] = [200.0, 100.0]
    landmarks[152] = [200.0, 260.0]
    for position, index in enumerate(makeup.LIP_OUTER):
        angle = 2.0 * np.pi * position / len(makeup.LIP_OUTER)
        landmarks[index] = [200.0 + 34.0 * np.cos(angle), 205.0 + 16.0 * np.sin(angle)]
    for position, index in enumerate(face_shape.JAW_INDICES):
        angle = np.deg2rad(160.0 - 140.0 * position / (len(face_shape.JAW_INDICES) - 1))
        landmarks[index] = [200.0 + 100.0 * np.cos(angle), 205.0 + 55.0 * np.sin(angle)]
    return landmarks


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

    def test_jawline_refinement_changes_only_its_local_region(self):
        rgb = gradient_image(400, 400)
        faces = [{"box": {"x": 100, "y": 100, "w": 200, "h": 160}}]
        with patch.object(
            face_shape, "_detect_landmarks", return_value=synthetic_face_landmarks()
        ):
            result, alpha = face_shape.refine_jawline(rgb, None, faces, 0, 0.7, 0.6)
        self.assertIsNone(alpha)
        self.assertEqual(result.shape, rgb.shape)
        self.assertFalse(np.array_equal(result, rgb))
        self.assertTrue(np.array_equal(result[:20, :20], rgb[:20, :20]))

    def test_jawline_refinement_rejects_unknown_face(self):
        rgb = gradient_image(400, 400)
        faces = [{"box": {"x": 100, "y": 100, "w": 200, "h": 160}}]
        with self.assertRaises(face_shape.FaceShapeError):
            face_shape.refine_jawline(rgb, None, faces, 1, 0.5, 0.4)

    def test_pipeline_rejects_unknown_operation(self):
        with self.assertRaises(pipeline.PipelineError):
            pipeline.render_plan(
                gradient_image(),
                None,
                {"ops": [{"op": "unknown.operation", "params": {}}]},
                [],
            )

    def test_pipeline_export_preserves_alpha_and_resizes(self):
        rgb = gradient_image(800, 1000)
        alpha = np.full((1000, 800), 255, dtype=np.uint8)
        output, output_alpha = pipeline.render_plan(
            rgb,
            alpha,
            {"ops": [{"op": "export.instagram_feed", "params": {}}]},
            [],
        )
        self.assertEqual(output.shape, (1350, 1080, 3))
        self.assertEqual(output_alpha.shape, (1350, 1080))

    def test_instagram_crop_centers_single_face(self):
        box = delivery._crop_for_instagram(
            1774, 2361, [{"box": {"x": 569, "y": 1127, "w": 477, "h": 665}}]
        )
        self.assertEqual(box, (188, 731, 1428, 2281))

    def test_instagram_crop_frames_entire_face_group(self):
        faces = [
            {"box": {"x": 400, "y": 500, "w": 80, "h": 100}},
            {"box": {"x": 600, "y": 480, "w": 80, "h": 100}},
            {"box": {"x": 330, "y": 560, "w": 60, "h": 80}},
        ]
        box = delivery._crop_for_instagram(1200, 1500, faces)
        self.assertEqual(box, (68, 166, 943, 1260))
        left, top, right, bottom = box
        for face in faces:
            face_box = face["box"]
            self.assertGreaterEqual(face_box["x"], left)
            self.assertGreaterEqual(face_box["y"], top)
            self.assertLessEqual(face_box["x"] + face_box["w"], right)
            self.assertLessEqual(face_box["y"] + face_box["h"], bottom)
        self.assertGreater(right - left, 2.6 * 80)
        self.assertAlmostEqual((left + right) / 2.0, 505, delta=1)


class PlannerTests(unittest.TestCase):
    def analysis(
        self,
        faces: int = 0,
        makeup_available: bool = True,
        face_shape_available: bool = True,
    ) -> dict:
        return {
            "faces": [
                {
                    "index": i,
                    "box": {"x": 80 + i * 160, "y": 100, "w": 100, "h": 120},
                }
                for i in range(faces)
            ],
            "capabilities": {
                "makeup": makeup_available,
                "face_shape": face_shape_available,
            },
            "suggestions": {
                "auto_tune": {"style": "natural", "strength": 0.7},
                "face_shadow_lift": {"applicable": bool(faces), "strength": 0.45, "feather": 0.45},
            },
        }

    def test_out_of_scope_examples(self):
        self.assertIsNone(planner.out_of_scope_reason("Face makeup, small changes"))
        self.assertIsNone(planner.out_of_scope_reason("Apply natural makeup"))
        self.assertIsNone(planner.out_of_scope_reason("Give me red lips and blush"))
        self.assertIsNone(planner.out_of_scope_reason("Smooth my skin"))
        self.assertIsNone(planner.out_of_scope_reason("Crop this photo to 4:5 for Instagram"))
        self.assertIsNotNone(planner.out_of_scope_reason("Eyeshadow and blush"))
        self.assertIsNotNone(planner.out_of_scope_reason("Fit dress to my body"))
        self.assertIsNotNone(planner.out_of_scope_reason("Small changes in the face"))
        self.assertIsNotNone(planner.out_of_scope_reason("Retouch my face"))
        self.assertIsNotNone(planner.out_of_scope_reason("Remove makeup"))
        self.assertIsNone(planner.out_of_scope_reason("Remove the shadows around the face"))
        self.assertIsNone(planner.out_of_scope_reason("Auto tune this photo"))
        self.assertIsNone(planner.out_of_scope_reason("Auto tune this photo and remove face shadows"))
        self.assertIsNone(
            planner.out_of_scope_reason(
                "Suaviza la mandíbula y papada de la chica rubia, prepara la foto para IG"
            )
        )
        self.assertIsNone(
            planner.out_of_scope_reason("Slim the jawline and double chin of the woman on the right")
        )
        self.assertIsNotNone(planner.out_of_scope_reason("Reshape my nose"))

    def test_request_scope_for_makeup(self):
        scope = planner.request_scope("Face makeup")
        self.assertEqual(scope.allowed, planner.MAKEUP_OPS)
        self.assertEqual(scope.required, frozenset())
        self.assertEqual(scope.any_of, (planner.MAKEUP_OPS,))
        specific = planner.request_scope("Give me red lips and blush")
        self.assertEqual(
            specific.allowed, frozenset({"makeup.lip_tint", "makeup.blush"})
        )

    def test_request_scope_for_instagram(self):
        scope = planner.request_scope(
            "Auto tune this photo and remove face shadows for Instagram"
        )
        self.assertEqual(
            scope.required,
            frozenset({"auto_tune", "face_shadow_lift", "export.instagram_feed"}),
        )
        broad = planner.request_scope("Improve photo for IG")
        self.assertEqual(
            broad.required, frozenset({"auto_tune", "export.instagram_feed"})
        )

    def test_request_scope_for_jawline_target(self):
        scope = planner.request_scope(
            "Suaviza la mandíbula y papada de la chica rubia, prepara la foto para IG"
        )
        self.assertEqual(
            scope.required,
            frozenset({"face.jawline_refine", "export.instagram_feed"}),
        )
        self.assertIn("auto_tune", scope.allowed)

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

    def test_normalize_makeup_and_export_sorted(self):
        plan = planner.normalize_plan(
            {
                "summary": "makeup test",
                "ops": [
                    {"op": "makeup.lip_tint", "params": {"shade": "unknown", "intensity": 5}},
                    {"op": "auto_tune", "params": {"style": "natural", "strength": 0.7}},
                    {"op": "export.instagram_feed", "params": {}},
                    {"op": "makeup.blush", "params": {"shade": "peach", "intensity": 0.3}},
                    {"op": "makeup.skin_smooth", "params": {"strength": 0.3}},
                ],
            },
            self.analysis(1),
        )
        self.assertFalse(plan["unsupported"])
        self.assertEqual(
            [op["op"] for op in plan["ops"]],
            [
                "auto_tune",
                "makeup.skin_smooth",
                "makeup.lip_tint",
                "makeup.blush",
                "export.instagram_feed",
            ],
        )
        self.assertEqual(plan["ops"][2]["params"]["shade"], "rose")
        self.assertEqual(plan["ops"][2]["params"]["intensity"], 1.0)

    def test_normalize_jawline_targets_one_face(self):
        plan = planner.normalize_plan(
            {
                "summary": "jawline",
                "ops": [
                    {
                        "op": "face.jawline_refine",
                        "params": {"target": 1, "jawline": 0.6, "double_chin": 0.5},
                    }
                ],
            },
            self.analysis(2),
        )
        self.assertFalse(plan["unsupported"])
        self.assertEqual(
            plan["ops"][0]["params"],
            {"target": 1, "jawline": 0.6, "double_chin": 0.5},
        )
        invalid = planner.normalize_plan(
            {
                "summary": "jawline",
                "ops": [{"op": "face.jawline_refine", "params": {"target": 4}}],
            },
            self.analysis(2),
        )
        self.assertTrue(invalid["unsupported"])
        missing = planner.normalize_plan(
            {
                "summary": "jawline",
                "ops": [{"op": "face.jawline_refine", "params": {}}],
            },
            self.analysis(2),
        )
        self.assertTrue(missing["unsupported"])
        single = planner.normalize_plan(
            {
                "summary": "jawline",
                "ops": [{"op": "face.jawline_refine", "params": {}}],
            },
            self.analysis(1),
        )
        self.assertEqual(single["ops"][0]["params"]["target"], 0)
        with self.assertRaises(planner.PlannerError):
            planner.normalize_plan(
                {
                    "summary": "jawline",
                    "ops": [
                        {"op": "face.jawline_refine", "params": {"target": 0}},
                        {"op": "face.jawline_refine", "params": {"target": 1}},
                    ],
                },
                self.analysis(2),
            )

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

    def test_makeup_without_face_is_unsupported(self):
        plan = planner.normalize_plan(
            {"ops": [{"op": "makeup.lip_tint", "params": {}}]}, self.analysis(0)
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
        makeup_plan = planner.heuristic_plan("Face makeup", self.analysis(1))
        self.assertEqual(
            [op["op"] for op in makeup_plan["ops"]],
            ["makeup.skin_smooth", "makeup.lip_tint", "makeup.blush"],
        )
        ig_plan = planner.heuristic_plan(
            "Crop to 4:5 for Instagram", self.analysis(0)
        )
        self.assertEqual([op["op"] for op in ig_plan["ops"]], ["export.instagram_feed"])
        jaw_plan = planner.heuristic_plan(
            "Slim the jawline on the right", self.analysis(2)
        )
        self.assertEqual(
            jaw_plan["ops"],
            [
                {
                    "op": "face.jawline_refine",
                    "params": {"target": 1, "jawline": 0.4, "double_chin": 0.35},
                }
            ],
        )

    def test_face_makeup_requires_landmark_runtime(self):
        config = planner.AIConfig(api_key="test", vision=False)
        plan, info = planner.plan_edit(
            "Face makeup", self.analysis(1, makeup_available=False), None, config
        )
        self.assertTrue(plan["unsupported"])
        self.assertEqual(info["provider"], "capability-check")

    def test_jawline_requires_landmark_runtime(self):
        config = planner.AIConfig(api_key="test", vision=False)
        plan, info = planner.plan_edit(
            "Slim the jawline of the woman on the right",
            self.analysis(2, face_shape_available=False),
            None,
            config,
        )
        self.assertTrue(plan["unsupported"])
        self.assertEqual(info["provider"], "capability-check")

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

    def test_generic_makeup_ai_can_choose_one_operation(self):
        config = planner.AIConfig(api_key="test", vision=False)
        raw = {
            "summary": "subtle lip tint",
            "ops": [{"op": "makeup.lip_tint", "params": {"shade": "rose", "intensity": 0.3}}],
        }
        with patch.object(planner, "_chat", return_value=(raw, {})):
            plan, info = planner.plan_edit(
                "Face makeup", self.analysis(1), None, config
            )
        self.assertFalse(plan["unsupported"])
        self.assertEqual([op["op"] for op in plan["ops"]], ["makeup.lip_tint"])
        self.assertFalse(info["fallback"])

    def test_ai_plan_targets_one_face_for_jawline(self):
        config = planner.AIConfig(api_key="test", vision=False)
        raw = {
            "summary": "jpg",
            "ops": [
                {
                    "op": "face.jawline_refine",
                    "params": {"target": 1, "jawline": 0.55, "double_chin": 0.5},
                }
            ],
        }
        with patch.object(planner, "_chat", return_value=(raw, {})):
            plan, info = planner.plan_edit(
                "Suaviza la mandíbula de la chica rubia",
                self.analysis(2),
                None,
                config,
            )
        self.assertFalse(plan["unsupported"])
        self.assertFalse(info["fallback"])
        self.assertEqual(plan["ops"][0]["params"]["target"], 1)

    def test_missing_requested_makeup_operation_triggers_fallback(self):
        config = planner.AIConfig(api_key="test", vision=False)
        raw = {
            "summary": "only a lip tint",
            "ops": [{"op": "makeup.lip_tint", "params": {"shade": "red", "intensity": 0.4}}],
        }
        with patch.object(planner, "_chat", return_value=(raw, {})):
            plan, info = planner.plan_edit(
                "Give me red lips and blush", self.analysis(1), None, config
            )
        self.assertEqual(
            [op["op"] for op in plan["ops"]],
            ["makeup.lip_tint", "makeup.blush"],
        )
        self.assertTrue(info["fallback"])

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
                "Remove the shadows around the face.", self.analysis(1), None, config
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
            info.get_json()["operations"],
            [
                "auto_tune",
                "face_shadow_lift",
                "face.jawline_refine",
                "makeup.skin_smooth",
                "makeup.lip_tint",
                "makeup.blush",
                "export.instagram_feed",
            ],
        )
        self.assertEqual(info.get_json()["phase"], 2)
        self.assertEqual(info.get_json()["docs_url"], "/docs")
        self.assertEqual(info.get_json()["openapi_url"], "/openapi.json")

    def test_public_docs_and_openapi(self):
        docs = self.client.get("/docs")
        self.assertEqual(docs.status_code, 200)
        self.assertEqual(docs.mimetype, "text/html")
        self.assertIn(b"API reference", docs.data)
        docs.close()
        schema_response = self.client.get("/openapi.json")
        self.assertEqual(schema_response.status_code, 200)
        schema = schema_response.get_json()
        self.assertEqual(schema["openapi"], "3.1.0")
        self.assertEqual(schema["info"]["version"], service.APP_VERSION)
        self.assertIn("/api/v1/edit", schema["paths"])
        self.assertIn(
            "face.jawline_refine",
            schema["components"]["schemas"]["Operation"]["properties"]["op"]["enum"],
        )
        self.assertEqual(
            schema["components"]["securitySchemes"]["basicAuth"]["scheme"], "basic"
        )
        schema_response.close()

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

    def test_makeup_request_without_face_is_declined(self):
        rgb = gradient_image(320, 240)
        buffer = io.BytesIO()
        Image.fromarray(rgb, "RGB").save(buffer, format="JPEG", quality=90)
        buffer.seek(0)
        response = self.client.post(
            "/api/v1/edit",
            data={
                "photo": (buffer, "gradient.jpg"),
                "request": "Apply face makeup with lip tint and blush.",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertFalse(payload["supported"])
        self.assertIn("No face", payload["message"])

    def test_instagram_export_fallback(self):
        rgb = gradient_image(800, 1000)
        buffer = io.BytesIO()
        Image.fromarray(rgb, "RGB").save(buffer, format="JPEG", quality=90)
        buffer.seek(0)
        response = self.client.post(
            "/api/v1/edit",
            data={
                "photo": (buffer, "landscape.jpg"),
                "request": "Crop this for Instagram.",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertTrue(payload["supported"])
        self.assertEqual(payload["plan"]["ops"][0]["op"], "export.instagram_feed")
        self.assertEqual(payload["output"], {"width": 1080, "height": 1350})
        result = self.client.get(payload["result_url"])
        self.assertEqual(result.status_code, 200)
        image = Image.open(io.BytesIO(result.data))
        self.assertEqual(image.size, (1080, 1350))
        result.close()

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
