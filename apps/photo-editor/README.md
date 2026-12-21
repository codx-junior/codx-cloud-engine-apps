# Photo Editor — Phase 1

An image-editor service for the codx-junior engine. It takes one base photo and
a natural-language request, has an OpenAI-compatible planner produce a small
typed `EditScript`, validates that script, and renders it deterministically.

Phase 1 supports exactly two operations:

| Operation | What it does |
| --- | --- |
| `auto_tune` | Non-generative automatic levels, brightness, contrast, subtle white balance, saturation and sharpening. A bright detected face is protected from further brightening caused only by dark clothing/background. |
| `face_shadow_lift` | Finds the dominant detected face(s), builds a feathered elliptical mask, lifts mid-shadow tones, matches shadow chroma to the face, and protects eyes and lips when landmarks are available. |

Requests for face makeup, dress/body fitting, background replacement,
inpainting and other operations are **deliberately declined**. The AI never
receives raw GIMP/PDB access, shell access, or the ability to generate pixels.

## Runtime

- Python 3.12, Flask, Gunicorn
- OpenCV 4.x (headless), NumPy, Pillow
- Nginx on port 80 with generated HTTP basic-auth credentials
- A systemd unit named `cj-photo-editor`
- Persistent jobs in `/var/lib/cj-photo-editor/jobs`
- Secrets in `/etc/cj-photo-editor/ai.env` (mode 600)

YuNet (`face_detection_yunet_2023mar.onnx`, MIT) is downloaded during install
from the pinned OpenCV Zoo commit and checked against its SHA-256. If that
download is unavailable, the service still starts and falls back to OpenCV's
Haar cascades. The YuNet model is not stored in this repository or in
`install.sh`; the source is:
<https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet>.

## Request flow

1. Validate and normalize the upload (JPEG/PNG/WebP, max 25 MB, max 16 MP).
   EXIF orientation is applied; alpha and the ICC profile are preserved in the
   PNG result.
2. Compute deterministic analysis: luminance percentiles, clipping, color
   saturation, midtone channel means, sharpness, face boxes, and face
   landmarks/shadow ratios.
3. Send a downscaled preview plus that analysis to the configured
   OpenAI-compatible planner. The request must contain an explicitly supported
   intent; the planner cannot add an operation that was not asked for.
4. Normalize the planner's JSON into an allowlisted `EditScript`.
5. Render with OpenCV/Pillow and store a new job containing the original,
   analysis, script, planner metadata and PNG result.

The planner is optional. If the endpoint/key is unavailable or returns invalid
JSON, the service uses a deterministic fallback script and marks that in the
response (`planner.fallback = true`) and UI.

`AI_API_KEY` is only read server-side. The UI and API never return it. A
downscaled JPEG preview is sent to the planner endpoint; full-resolution image
pixels stay on the guest.

## API

All routes except `/healthz` require the generated HTTP basic-auth credentials
shown in the engine's usage output.

### `GET /healthz`

```json
{"ok": true, "service": "cj-photo-editor", "version": "0.1.1"}
```

### `GET /api/v1/info`

Returns supported operations, limits, planner model/config state and a privacy
note.

### `POST /api/v1/edit`

Multipart form:

| Field | Required | Value |
| --- | --- | --- |
| `photo` | yes | JPEG, PNG or WebP image |
| `request` | yes | natural-language edit request, up to 2000 characters |

```bash
curl -u editor:<password> \
  -F "photo=@portrait.jpg" \
  -F "request=Remove the shadows around the face." \
  https://<hostname>/api/v1/edit
```

The response contains:

- `job_id`, `supported`, `summary` / `message`
- `analysis`: measurements and detected faces
- `plan`: the generated `EditScript`
- `planner`: provider, model, whether the image was sent, fallback state and
  token usage when available
- `warnings`: fallback or other non-fatal notes
- `preview.before` / `preview.after`: JPEG data URIs (when rendered)
- `result_url` / `original_url`: authenticated download paths

Unsupported requests return HTTP 200 with `supported: false`, a safe reason and
an empty `ops` array. Malformed uploads/requests are 4xx errors.

### Job routes

- `GET /api/v1/jobs?limit=20`
- `GET /api/v1/jobs/<job_id>`
- `GET /api/v1/jobs/<job_id>/original` — normalized PNG
- `GET /api/v1/jobs/<job_id>/result` — rendered PNG

Each job is a new version; originals are never overwritten. Job data is retained
until the operator removes it.

## Local development

```bash
python3 -m venv /tmp/photo-editor-venv
/tmp/photo-editor-venv/bin/pip install -r src/requirements.txt

export PHOTO_EDITOR_DATA_DIR=/tmp/photo-editor-data
export AI_API_KEY='...'
export AI_BASE_URL='https://api.deepseek.com/v1'
export AI_MODEL='deepseek-flash'
export AI_VISION=1
export PHOTO_EDITOR_YUNET_MODEL=/path/to/face_detection_yunet_2023mar.onnx

cd src
PYTHONPATH=. /tmp/photo-editor-venv/bin/gunicorn \
  --workers 1 --bind 127.0.0.1:8000 --timeout 240 app:app
```

Without `PHOTO_EDITOR_YUNET_MODEL` the service uses the Haar fallback. Without
`AI_API_KEY` it uses the deterministic fallback planner.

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

The app can be deployed as an app source (does not enter the shared catalog):

```text
https://github.com/codx-junior/codx-cloud-engine-apps.git#feat/photo-editor-phase1::apps/photo-editor
```

After the engine creates the server, the generated basic-auth password is in
the server's app usage output. The DeepSeek key is stored only as a deployment
secret and is never written to `install.sh`, Git, logs or the usage file.

## Validation and known limits

- Face shadows are controlled by tone curves and masks, not by relighting or
  inpainting. Heavy cast shadows may still be visible and may reveal noise when
  lifted.
- Face detection is frontal-face oriented. If YuNet is unavailable, the Haar
  fallback is less accurate on busy backgrounds and may miss profile faces.
- Auto tune is a deterministic general-purpose tone/color pass, not an
  editorial style transfer. It is intentionally conservative when a detected
  face is already well exposed.
- The deterministic operation allowlist is the security boundary. Never add
  arbitrary code execution (`call_api`-style tools) to this service.
- Basic auth credentials are generated per installation. The service is meant
  to sit behind the engine's TLS edge; do not expose guest port 80 directly.
