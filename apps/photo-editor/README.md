# Photo Editor — Phase 2

A deterministic photo-editor service for the codx-junior engine. It takes one
base photo and a natural-language request, has an OpenAI-compatible planner
produce a small typed `EditScript`, validates that script, and renders it with
OpenCV, MediaPipe and Pillow.

## Operations

Phase 2 supports exactly these operations:

| Operation | What it does |
| --- | --- |
| `auto_tune` | Non-generative automatic levels, brightness, contrast, subtle white balance, saturation and sharpening. A bright detected face is protected from further brightening caused only by dark clothing/background. |
| `face_shadow_lift` | Finds the dominant detected face(s), builds a feathered elliptical mask, lifts mid-shadow tones, matches shadow chroma to the face, and protects eyes and lips when landmarks are available. |
| `face.jawline_refine` | Targeted, non-generative lower-face refinement: narrows the selected person's jawline and lifts the submental/double-chin area. It uses a face-local displacement field, protects the lips and upper face, and does not touch other people. |
| `makeup.skin_smooth` | Edge-preserving smoothing on facial skin. Eyes, brows and lips are masked out. It does not change facial geometry. |
| `makeup.lip_tint` | Tints the existing lips while preserving lip luminance and texture. Shades: `nude`, `rose`, `coral`, `berry`, `red`. |
| `makeup.blush` | Adds a soft tint to the cheeks. Shades: `peach`, `rose`, `terracotta`. |
| `export.instagram_feed` | Group-aware 4:5 crop followed by resizing to 1080×1350. Frames all detected faces. This operation is always last. |

The endpoint deliberately declines requests it cannot render within this
allowlist: other face reshaping (the lower-face jaw/chin refinement above is
the only structural face edit), eye makeup, eyeliner, lashes, eyebrows/brow
makeup, dress/body fitting, background replacement, inpainting and generative
edits.

The model never receives raw GIMP/PDB access, shell access, or the ability to
generate pixels. The face landmark model constructs masks for color/texture
operations and the local displacement field for the targeted jawline/chin
refinement; it does not synthesize pixels.

## Runtime

- Python 3.12, Flask, Gunicorn
- OpenCV 4.14 (headless), NumPy, Pillow
- MediaPipe 1.5 Face Landmarker for makeup masks
- Nginx on port 80 with generated HTTP basic-auth credentials
- Systemd unit `cj-photo-editor`
- Persistent jobs in `/var/lib/cj-photo-editor/jobs`
- Secrets in `/etc/cj-photo-editor/ai.env` (mode 600)

Two models are downloaded by the installer and checksum-verified:

1. YuNet (`face_detection_yunet_2023mar.onnx`, OpenCV Zoo, MIT): face boxes for
   shadow lifting and auto-tune face awareness.
2. MediaPipe Face Landmarker (`face_landmarker.task`, Apache-2.0): 478 dense
   landmarks for makeup masks and jawline/double-chin refinement.

If YuNet is unavailable, the service falls back to OpenCV Haar cascades. If the
Face Landmarker model is unavailable, the service still starts, but makeup
and jawline refinement are reported unavailable and refused. The model files
are not stored in this repository or in `install.sh`.

MediaPipe is installed with `--no-deps` and a small pinned dependency set to
keep the headless OpenCV 4.14 runtime; see `requirements-mediapipe.txt`.
`libegl1`, `libgles2`, `libgl1`, `libglib2.0-0t64` and `libgomp1` are installed
as system runtime libraries.

## Request flow

1. Validate and normalize the upload (JPEG/PNG/WebP, max 25 MB, max 16 MP).
   EXIF orientation is applied; alpha and the ICC profile are preserved in the
   PNG result.
2. Compute deterministic analysis: luminance percentiles, clipping, color
   saturation, midtone channel means, sharpness, YuNet face boxes and
   shadow metrics. Report whether the MediaPipe landmark runtime is available.
3. Build a request scope from the wording. The planner may only use operations
   the wording permits. A generic “face makeup” request permits the three makeup
   operations; a specific request such as “red lips” permits only lip tint. A
   jawline/double-chin request permits `face.jawline_refine` and requires a
   single target face.
4. Send a downscaled preview plus analysis to the configured OpenAI-compatible
   planner. For targeted face requests, the planning preview includes numbered
   face badges so the planner can select the person named by the user. Validate
   the returned JSON, parameters, palette names, target face index, face
   availability and requested-operation coverage.
5. Render with MediaPipe landmarks/OpenCV/Pillow. Canonical order is:
   `auto_tune` → `face_shadow_lift` → `face.jawline_refine` →
   `makeup.skin_smooth` → `makeup.lip_tint` → `makeup.blush` →
   `export.instagram_feed`.
6. Store a new job containing the original, analysis, script, planner metadata
   and PNG result. The original is never overwritten.

The planner is optional. If the endpoint/key is unavailable, times out, or
returns invalid/unrequested operations, the service uses a deterministic
fallback script and marks that in the response (`planner.fallback = true`) and
UI.

`AI_API_KEY` is only read server-side. The UI and API never return it. A
downscaled JPEG preview is sent to the planner endpoint; full-resolution image
pixels stay on the guest.

## API

All routes except `/healthz` require the generated HTTP basic-auth credentials
shown in the engine's usage output.

### `GET /healthz`

```json
{"ok": true, "service": "cj-photo-editor", "version": "0.2.3"}
```

### `GET /api/v1/info`

Returns supported operations, capabilities, limits, planner model/config state
and a privacy note. `capabilities.makeup` and `capabilities.face_shape` report
whether the MediaPipe landmark runtime is available.

### Documentation

- `GET /docs` — public, client-facing documentation page
- `GET /openapi.json` — public OpenAPI 3.1 schema for the API

### `POST /api/v1/edit`

Multipart form:

| Field | Required | Value |
| --- | --- | --- |
| `photo` | yes | JPEG, PNG or WebP image |
| `request` | yes | natural-language edit request, up to 2000 characters |

```bash
curl -u editor:<password> \
  -F "photo=@portrait.jpg" \
  -F "request=Apply natural face makeup with skin smoothing, a rose lip tint and a soft peach blush." \
  https://<hostname>/api/v1/edit
```

The response contains:

- `job_id`, `supported`, `summary` / `message`
- `analysis`: measurements, detected faces and capabilities
- `plan`: the generated `EditScript`
- `planner`: provider, model, whether the image was sent, fallback state and
  token usage when available
- `warnings`: fallback or other non-fatal notes
- `preview.before` / `preview.after`: JPEG data URIs (when rendered)
- `output`: final rendered dimensions (for example 1080×1350 after an
  Instagram export)
- `result_url` / `original_url`: authenticated download paths

Unsupported requests return HTTP 200 with `supported: false`, a safe reason and
an empty `ops` array. Malformed uploads/requests are 4xx errors.

### Job routes

- `GET /api/v1/jobs?limit=20`
- `GET /api/v1/jobs/<job_id>`
- `GET /api/v1/jobs/<job_id>/original` — normalized original PNG
- `GET /api/v1/jobs/<job_id>/result` — rendered PNG

Each job is a new version. Job data is retained until the operator removes it.

## Good test requests

```text
Auto tune this photo to find the best brightness, contrast and color settings.
Remove the shadows around the face.
Apply face makeup with skin smoothing, a subtle rose lip tint and a soft peach blush.
Give me red lips and blush.
Smooth my skin.
Improve photo for IG
Suaviza la mandíbula y papada de la chica rubia, prepara la foto para IG
Auto tune this photo, remove the shadows around the face, and export it as a 4:5 Instagram post.
```

Expected refusals:

```text
Face makeup and eye makeup — eye/brow makeup is not supported.
Fit dress to my body — dress/body fitting is Phase 3.
Reshape my nose — only targeted jawline/double-chin refinement is supported.
Remove the background — not supported.
Apply makeup without a detected face — no-face capability refusal.
```

## Local development

```bash
python3 -m venv /tmp/photo-editor-venv
/tmp/photo-editor-venv/bin/pip install -r src/requirements.txt
/tmp/photo-editor-venv/bin/pip install --no-deps -r src/requirements-mediapipe.txt

export PHOTO_EDITOR_DATA_DIR=/tmp/photo-editor-data
export AI_API_KEY='...'
export AI_BASE_URL='https://api.deepseek.com/v1'
export AI_MODEL='deepseek-flash'
export AI_VISION=1
export PHOTO_EDITOR_YUNET_MODEL=/path/to/face_detection_yunet_2023mar.onnx
export PHOTO_EDITOR_FACE_LANDMARKER_MODEL=/path/to/face_landmarker.task

cd src
PYTHONPATH=. /tmp/photo-editor-venv/bin/gunicorn \
  --workers 1 --bind 127.0.0.1:8000 --timeout 240 app:app
```

Without the face landmark model the service starts but makeup and jawline
capabilities are reported unavailable. Without `AI_API_KEY` it uses the
deterministic fallback planner (a multi-person jawline request still needs the
AI to identify the named person).

Tests are offline and never call a real AI endpoint:

```bash
PYTHONPATH=src /tmp/photo-editor-venv/bin/python -m unittest discover -s tests -v
```

## Build and deploy

The engine only ships the selected app's `install.sh` to the guest. For that
reason `build_install.py` packs `src/` into a deterministic base64 tar and
replaces `__PAYLOAD__` in `install.template.sh`.

```bash
python3 build_install.py
bash -n install.sh
```

`app.json` declares the AI environment variables:

- `AI_BASE_URL` (default `https://api.deepseek.com/v1`)
- `AI_API_KEY` (required, secret)
- `AI_MODEL` (default `deepseek-flash`)
- `AI_VISION` (default `1`)
- `AI_TIMEOUT` (default `60` seconds)

`AI_MODEL` must accept OpenAI-style `image_url` content when `AI_VISION=1`.

The app is part of the official app catalog on `main` and can also be deployed
from its Phase 2 branch:

```text
https://github.com/codx-junior/codx-cloud-engine-apps.git#feat/photo-editor-phase2::apps/photo-editor
```

After the engine creates the server, the generated basic-auth password is in
the server's app usage output. The DeepSeek key is stored only as a deployment
secret and is never written to `install.sh`, Git, logs or the usage file.

## Limits and safety

- Makeup is limited to masked color/texture changes (skin smoothing, lip tint,
  blush). Eye shadow, eyeliner, lashes, brows and all other face-shape changes
  are intentionally unsupported. The masks come from landmarks, not a
  generative face parser.
- Jawline/double-chin refinement is a geometric remap of one selected lower
  face; it is not a generative reconstruction. It needs a reasonably frontal
  face and dense landmarks. It does not support profiles, extreme poses, heavy
  occlusion or multiple target faces in one request. The face planner may
  return unsupported when it cannot confidently identify the person.
- Heavy cast shadows may remain visible after shadow lifting and may reveal
  noise. The service does not relight or synthesize missing detail.
- Makeup requires a reasonably visible face and the MediaPipe landmark model.
  Faces in profile, extreme poses, heavy occlusions and very small faces may
  be refused or may produce weak masks. With multiple faces, request-wide
  makeup applies to the detected faces. Jawline/double-chin refinement targets
  exactly one face using the planner's face index; no other person is modified.
- Instagram export always outputs a 1080×1350 PNG cropped to 4:5. A single
  face keeps the tighter portrait framing. In a group photo the crop frames all
  detected faces together with surrounding body context, centered on the group;
  with no detected face it centers on the image. The source dimensions and
  output dimensions are both reported.
- The operation allowlist is the security boundary. Never add arbitrary code
  execution (`call_api`-style tools) to this service.
- Basic-auth credentials are generated per installation. The service is meant
  to sit behind the engine's TLS edge; do not expose guest port 80 directly.
