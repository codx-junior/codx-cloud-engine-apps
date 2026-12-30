from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings

# Real Google Chrome, launched as an ordinary profile with remote debugging, is
# the least likely Chromium-family browser to be challenged by Cloudflare and
# similar bot-protection systems.  BrowserService falls back to the Playwright
# Chromium build when Chrome is not installed.
DEFAULT_BROWSER_ENGINE = "chrome"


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


def channel_executable(engine: BrowserEngine) -> str | None:
    """Return the installed executable for a Chrome/Edge channel, if any."""

    if engine.channel not in _CHANNEL_PATHS:
        return None
    executable = shutil.which(engine.channel) or shutil.which(
        "google-chrome-stable" if engine.channel == "chrome" else "microsoft-edge-stable"
    )
    if executable:
        return executable
    for path in _CHANNEL_PATHS[engine.channel]:
        if Path(path).is_file():
            return path
    return None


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
        return channel_executable(engine) is not None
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
        selected = ""
    if selected in SUPPORTED_ENGINES:
        return selected
    if DEFAULT_BROWSER_ENGINE == "chrome":
        # An install that already has a Chromium profile but never selected an
        # engine keeps using that profile so existing logins are not silently
        # abandoned by the new Chrome default.
        chromium_profile = settings.data_dir / SUPPORTED_ENGINES["chromium"].profile_dir
        chrome_profile = settings.data_dir / SUPPORTED_ENGINES["chrome"].profile_dir
        if chromium_profile.exists() and not chrome_profile.exists():
            return "chromium"
    return DEFAULT_BROWSER_ENGINE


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
