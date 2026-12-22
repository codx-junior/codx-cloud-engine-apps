from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings

DEFAULT_BROWSER_ENGINE = "chromium"


@dataclass(frozen=True)
class BrowserEngine:
    id: str
    label: str
    family: str
    channel: str | None = None
    use_browser_use: bool = True
    profile_dir: str = ""


SUPPORTED_ENGINES: dict[str, BrowserEngine] = {
    "chromium": BrowserEngine(
        id="chromium",
        label="Chromium",
        family="chromium",
        profile_dir="browser-use-user-data-dir-profile",
    ),
    "chrome": BrowserEngine(
        id="chrome",
        label="Google Chrome",
        family="chromium",
        channel="chrome",
        profile_dir="browser-use-user-data-dir-profile-chrome",
    ),
    "msedge": BrowserEngine(
        id="msedge",
        label="Microsoft Edge",
        family="chromium",
        channel="msedge",
        profile_dir="browser-use-user-data-dir-profile-msedge",
    ),
    "firefox": BrowserEngine(
        id="firefox",
        label="Firefox",
        family="firefox",
        use_browser_use=False,
        profile_dir="firefox-user-data-dir-profile",
    ),
    "webkit": BrowserEngine(
        id="webkit",
        label="WebKit",
        family="webkit",
        use_browser_use=False,
        profile_dir="webkit-user-data-dir-profile",
    ),
}

_CHANNEL_PATHS = {
    "chrome": (
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/opt/google/chrome/google-chrome",
    ),
    "msedge": (
        "/usr/bin/microsoft-edge",
        "/usr/bin/microsoft-edge-stable",
        "/opt/microsoft/msedge/msedge",
    ),
}


def get_engine(engine_id: str) -> BrowserEngine:
    engine = SUPPORTED_ENGINES.get(engine_id)
    if engine is None:
        raise ValueError(f"Unsupported browser engine: {engine_id}")
    return engine


def engine_available(engine: BrowserEngine, runtime: Any) -> bool:
    if engine.id == "chromium":
        try:
            return Path(runtime.chromium.executable_path).is_file()
        except Exception:
            return False
    if engine.family in {"firefox", "webkit"}:
        try:
            return Path(getattr(runtime, engine.family).executable_path).is_file()
        except Exception:
            return False
    if engine.channel in {"chrome", "msedge"}:
        executable = shutil.which(engine.channel) or shutil.which(
            "google-chrome-stable" if engine.channel == "chrome" else "microsoft-edge-stable"
        )
        if executable:
            return True
        return any(Path(path).is_file() for path in _CHANNEL_PATHS[engine.channel])
    return False


def engine_info(engine: BrowserEngine, runtime: Any) -> dict[str, Any]:
    return {
        "id": engine.id,
        "label": engine.label,
        "available": engine_available(engine, runtime),
        "supports_agent": True,
    }


def read_selected_engine(settings: Settings) -> str:
    path = settings.data_dir / "browser-engine.txt"
    try:
        selected = path.read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_BROWSER_ENGINE
    return selected if selected in SUPPORTED_ENGINES else DEFAULT_BROWSER_ENGINE


def write_selected_engine(settings: Settings, engine_id: str) -> None:
    if engine_id not in SUPPORTED_ENGINES:
        raise ValueError(f"Unsupported browser engine: {engine_id}")
    path = settings.data_dir / "browser-engine.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(engine_id + "\n", encoding="utf-8")
    temporary.replace(path)


def test_runner_args(engine_id: str) -> list[str]:
    engine = get_engine(engine_id)
    if engine.channel in {"chrome", "msedge"}:
        return ["--browser=chromium", f"--browser-channel={engine.channel}"]
    return [f"--browser={engine.family}"]
