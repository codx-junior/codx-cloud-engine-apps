#!/usr/bin/env python3
"""Build the self-contained install.sh from install.template.sh + src/.

The engine only ships the referenced install script to the guest, not sibling
files, so this embeds the service source as a deterministic base64 tar.
"""

from __future__ import annotations

import base64
import gzip
import io
import re
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
TEMPLATE = ROOT / "install.template.sh"
OUTPUT = ROOT / "install.sh"
MARKER = "__PAYLOAD__"
MAX_INSTALL_BYTES = 256 * 1024


def deterministic_tar_gz(source: Path) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(source).as_posix()
            if "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            info = archive.gettarinfo(str(path), arcname=relative)
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mtime = 0
            info.mode = 0o755 if (info.mode & 0o111) else 0o644
            with path.open("rb") as handle:
                archive.addfile(info, handle)
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, mtime=0) as gz:
        gz.write(raw.getvalue())
    return compressed.getvalue()


def main() -> None:
    template = TEMPLATE.read_text(encoding="utf-8")
    if MARKER not in template:
        raise SystemExit(f"{MARKER} is missing from {TEMPLATE.name}")
    payload = base64.encodebytes(deterministic_tar_gz(SRC)).decode("ascii")
    if MARKER in payload:
        raise SystemExit("unexpected marker collision in payload")
    rendered = template.replace(MARKER, payload.rstrip("\n"), 1)
    if len(rendered.encode("utf-8")) >= MAX_INSTALL_BYTES:
        raise SystemExit(
            f"install.sh would be {len(rendered.encode('utf-8'))} bytes; "
            f"the engine limit is {MAX_INSTALL_BYTES} bytes"
        )
    OUTPUT.write_text(rendered, encoding="utf-8")

    # Verify that the embedded payload decodes to a tar archive.
    match = re.search(r"<<'PAYLOAD'.*?\n(.*?)\nPAYLOAD", rendered, re.DOTALL)
    if not match:
        raise SystemExit("could not locate embedded payload")
    decoded = base64.b64decode(match.group(1))
    with tarfile.open(fileobj=io.BytesIO(decoded), mode="r:gz") as archive:
        names = archive.getnames()
    if "app.py" not in names or "static/index.html" not in names:
        raise SystemExit("embedded payload is missing expected source files")
    print(
        f"wrote {OUTPUT} ({len(rendered.encode('utf-8'))} bytes, "
        f"{len(names)} embedded files)"
    )


if __name__ == "__main__":
    main()

