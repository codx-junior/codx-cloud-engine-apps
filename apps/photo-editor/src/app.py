"""HTTP service for the Phase 2 deterministic photo editor."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

import planner
import retouch
import makeup
import face_shape
import pipeline

APP_VERSION = os.environ.get("CJ_APP_VERSION", "0.2.3")
DATA_DIR = Path(os.environ.get("PHOTO_EDITOR_DATA_DIR", "/var/lib/cj-photo-editor"))
JOBS_DIR = DATA_DIR / "jobs"
STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = int(os.environ.get("PHOTO_EDITOR_MAX_UPLOAD_MB", "25")) * 1024 * 1024

JOBS_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
LOGGER = logging.getLogger("cj-photo-editor")

app = Flask(__name__, static_folder=None)
app.config.update(
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    JSON_SORT_KEYS=False,
)

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
REQUEST_LIMIT = 2000


class ClientError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def _read_upload() -> tuple[bytes, str]:
    upload = request.files.get("photo") or request.files.get("image") or request.files.get("file")
    if upload is None:
        raise ClientError("Attach a photo in the multipart field named 'photo'.")
    payload = upload.read(MAX_UPLOAD_BYTES + 1)
    if not payload:
        raise ClientError("The uploaded photo is empty.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ClientError(
            f"The photo exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.",
            status=413,
            code="too_large",
        )
    return payload, upload.filename or "photo"


def _read_request_text() -> str:
    text = (
        request.form.get("request")
        or request.form.get("prompt")
        or request.form.get("instruction")
        or ""
    ).strip()
    if not text:
        raise ClientError("Describe the edit you want in the 'request' field.")
    if len(text) > REQUEST_LIMIT:
        raise ClientError(f"Keep the edit request under {REQUEST_LIMIT} characters.")
    return text


def _job_dir(job_id: str) -> Path:
    if not JOB_ID_RE.fullmatch(job_id):
        raise ClientError("Invalid job id.", status=404, code="not_found")
    return JOBS_DIR / job_id


def _preview_data_uri(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


def _base_response(
    *,
    job_id: str,
    created_at: str,
    request_text: str,
    supported: bool,
    summary: str,
    analysis: dict[str, Any],
    plan: dict[str, Any],
    planner_info: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "created_at": created_at,
        "request": request_text,
        "supported": supported,
        "summary": summary,
        "message": summary,
        "analysis": analysis,
        "plan": plan,
        "planner": planner_info,
        "warnings": warnings,
    }


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; font-src 'self'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'",
    )
    return response


@app.errorhandler(RequestEntityTooLarge)
def _too_large(_error):
    return (
        jsonify(
            {
                "ok": False,
                "error": "too_large",
                "message": f"The photo exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.",
            }
        ),
        413,
    )


@app.errorhandler(ClientError)
def _client_error(error: ClientError):
    return jsonify({"ok": False, "error": error.code, "message": error.message}), error.status


@app.errorhandler(HTTPException)
def _http_error(error: HTTPException):
    if request.path.startswith("/api/"):
        return (
            jsonify(
                {
                    "ok": False,
                    "error": error.name.lower().replace(" ", "_"),
                    "message": error.description,
                }
            ),
            error.code or 500,
        )
    return error


@app.errorhandler(Exception)
def _unexpected(error: Exception):
    LOGGER.exception("Unhandled request error")
    return (
        jsonify(
            {
                "ok": False,
                "error": "internal_error",
                "message": "The editor hit an unexpected error. Check the service log and try again.",
            }
        ),
        500,
    )


@app.get("/")
def _index():
    return send_from_directory(STATIC_DIR, "index.html", max_age=0)


@app.get("/docs")
@app.get("/docs/")
def _docs():
    return send_from_directory(STATIC_DIR, "docs.html", max_age=60)


@app.get("/openapi.json")
def _openapi():
    return send_from_directory(
        STATIC_DIR, "openapi.json", mimetype="application/json", max_age=60
    )


@app.get("/static/<path:filename>")
def _static(filename: str):
    return send_from_directory(STATIC_DIR, filename, max_age=300)


@app.get("/healthz")
def _health():
    return jsonify({"ok": True, "service": "cj-photo-editor", "version": APP_VERSION})


@app.get("/api/v1/info")
def _info():
    config = planner.AIConfig.from_env()
    return jsonify(
        {
            "name": "Codx Photo Editor",
            "phase": 2,
            "version": APP_VERSION,
            "operations": [
                "auto_tune",
                "face_shadow_lift",
                "face.jawline_refine",
                "makeup.skin_smooth",
                "makeup.lip_tint",
                "makeup.blush",
                "export.instagram_feed",
            ],
            "capabilities": {
                "face_landmarks": makeup.is_available(),
                "face_shape": makeup.is_available(),
                "makeup": makeup.is_available(),
                "instagram_export": True,
            },
            "limits": {
                "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
                "max_pixels": retouch.MAX_PIXELS,
                "input_formats": sorted(retouch.ALLOWED_FORMATS),
                "request_chars": REQUEST_LIMIT,
                "output_format": "PNG",
            },
            "planner": {
                "type": "OpenAI-compatible chat completions",
                "model": config.model,
                "ai_configured": bool(config.api_key),
                "vision_enabled": config.vision,
            },
            "docs_url": "/docs",
            "openapi_url": "/openapi.json",
            "privacy": (
                "A downscaled preview is sent to the configured AI endpoint for planning. "
                "The full-resolution photo is processed by this service."
            ),
        }
    )


@app.post("/api/v1/edit")
def _edit():
    started = time.monotonic()
    raw_image, _filename = _read_upload()
    request_text = _read_request_text()
    try:
        decoded = retouch.decode_image(raw_image)
    except retouch.ImageDecodeError as exc:
        raise ClientError(str(exc)) from exc

    job_id = uuid.uuid4().hex
    created_at = _now()
    folder = JOBS_DIR / job_id
    folder.mkdir(parents=False, exist_ok=False)
    original_path = folder / "original.png"
    result_path = folder / "result.png"
    original_path.write_bytes(
        retouch.encode_png(decoded.rgb, decoded.alpha, decoded.icc_profile)
    )
    analysis = retouch.analyze_image(decoded.rgb, decoded)
    analysis["capabilities"] = {
        "face_shape": makeup.is_available(),
        "makeup": makeup.is_available(),
    }
    ai_preview = retouch.encode_preview(
        decoded.rgb, decoded.alpha, max_size=768, quality=82
    )
    config = planner.AIConfig.from_env()
    plan, planner_info = planner.plan_edit(request_text, analysis, ai_preview, config)
    warnings: list[str] = []
    if planner_info.get("fallback"):
        warning = "The AI planner was unavailable, so a deterministic fallback plan was used."
        reason = planner_info.get("fallback_reason")
        if reason:
            warning += f" ({reason})"
        warnings.append(warning)

    response = _base_response(
        job_id=job_id,
        created_at=created_at,
        request_text=request_text,
        supported=not plan.get("unsupported", False),
        summary=str(plan.get("summary") or ""),
        analysis=analysis,
        plan=plan,
        planner_info=planner_info,
        warnings=warnings,
    )
    stored = dict(response)
    stored["files"] = {"original": "original.png"}
    stored["image"] = {
        "width": analysis["image"]["width"],
        "height": analysis["image"]["height"],
        "has_alpha": analysis["image"]["has_alpha"],
    }

    if response["supported"]:
        try:
            rendered, rendered_alpha = pipeline.render_plan(
                decoded.rgb, decoded.alpha, plan, analysis["faces"]
            )
        except (
            retouch.RetouchError,
            makeup.MakeupError,
            face_shape.FaceShapeError,
            pipeline.PipelineError,
        ) as exc:
            response["supported"] = False
            response["summary"] = str(exc)
            response["message"] = str(exc)
            plan["unsupported"] = True
            plan["unsupported_reason"] = str(exc)
            plan["ops"] = []
            stored["supported"] = False
            stored["summary"] = str(exc)
            stored["plan"] = plan
        else:
            result_path.write_bytes(
                retouch.encode_png(rendered, rendered_alpha, decoded.icc_profile)
            )
            stored["files"]["result"] = "result.png"
            before_preview = retouch.encode_preview(decoded.rgb, decoded.alpha)
            after_preview = retouch.encode_preview(rendered, rendered_alpha)
            response["preview"] = {
                "before": _preview_data_uri(before_preview),
                "after": _preview_data_uri(after_preview),
            }
            response["output"] = {
                "width": int(rendered.shape[1]),
                "height": int(rendered.shape[0]),
            }
            stored["output"] = dict(response["output"])
            response["result_url"] = f"/api/v1/jobs/{job_id}/result"
            response["original_url"] = f"/api/v1/jobs/{job_id}/original"

    _write_json(folder / "job.json", stored)
    LOGGER.info(
        "edit job=%s supported=%s ops=%s planner=%s fallback=%s duration=%.2fs",
        job_id,
        response["supported"],
        [operation.get("op") for operation in plan.get("ops", [])],
        planner_info.get("provider"),
        planner_info.get("fallback"),
        time.monotonic() - started,
    )
    return jsonify(response)


@app.get("/api/v1/jobs")
def _jobs():
    try:
        limit = int(request.args.get("limit", "20"))
    except ValueError:
        limit = 20
    limit = max(1, min(100, limit))
    jobs: list[dict[str, Any]] = []
    try:
        folders = sorted(
            (path for path in JOBS_DIR.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        folders = []
    for folder in folders[:limit]:
        stored = _read_json(folder / "job.json") or {}
        if not stored:
            continue
        jobs.append(
            {
                "job_id": stored.get("job_id"),
                "created_at": stored.get("created_at"),
                "request": stored.get("request"),
                "supported": stored.get("supported"),
                "summary": stored.get("summary"),
                "result_url": (
                    f"/api/v1/jobs/{stored.get('job_id')}/result"
                    if stored.get("supported")
                    else None
                ),
            }
        )
    return jsonify({"jobs": jobs, "count": len(jobs)})


@app.get("/api/v1/jobs/<job_id>")
def _job(job_id: str):
    stored = _read_json(_job_dir(job_id) / "job.json")
    if not stored:
        raise ClientError("Job not found.", status=404, code="not_found")
    return jsonify(stored)


@app.get("/api/v1/jobs/<job_id>/original")
def _original(job_id: str):
    folder = _job_dir(job_id)
    path = folder / "original.png"
    if not path.is_file():
        raise ClientError("Original photo not found.", status=404, code="not_found")
    return send_file(path, mimetype="image/png", download_name=f"{job_id}-original.png", max_age=0)


@app.get("/api/v1/jobs/<job_id>/result")
def _result(job_id: str):
    folder = _job_dir(job_id)
    path = folder / "result.png"
    if not path.is_file():
        if not (folder / "job.json").is_file():
            raise ClientError("Job not found.", status=404, code="not_found")
        raise ClientError("This job has no rendered result.", status=404, code="no_result")
    return send_file(path, mimetype="image/png", download_name=f"{job_id}-edited.png", max_age=0)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), debug=False)
