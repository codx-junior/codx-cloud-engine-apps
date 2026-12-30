from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import urlopen

import psutil

from .browsers import (
    SUPPORTED_ENGINES,
    BrowserEngine,
    channel_executable,
    engine_available,
    engine_info,
    get_engine,
    read_selected_engine,
    write_selected_engine,
)
from .config import Settings, USER_FILES_ROOT
from .connection import (
    BrowserConnection,
    SshTunnel,
    connection_view,
    effective_cdp_url,
    load_browser_connection,
    restore_connection_files,
    save_browser_connection,
    snapshot_connection_files,
    ssh_available,
    validate_connection,
)
from .errors import AppError, conflict, not_found
from .schemas import (
    BrowserCommand,
    CheckCommand,
    ClickCommand,
    CloseTabCommand,
    FillCommand,
    GoBackCommand,
    GoForwardCommand,
    GotoCommand,
    HoverCommand,
    LinkInfo,
    NewTabCommand,
    PageContent,
    PageInfo,
    PressCommand,
    ReadPageCommand,
    ReloadCommand,
    ScreenshotCommand,
    SelectOptionCommand,
    SwitchTabCommand,
    TypeCommand,
    UncheckCommand,
    WaitCommand,
    WaitForCommand,
)

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
os.environ.setdefault("BROWSER_USE_SETUP_LOGGING", "false")

logger = logging.getLogger(__name__)
_SCREENSHOT_ID_RE = re.compile(r"^shot_[A-Za-z0-9_-]{8,80}$")


@dataclass
class BrowserOutcome:
    result: dict[str, Any] = field(default_factory=dict)
    page: PageInfo | None = None
    screenshot: bytes | None = None


class PlaywrightRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.playwright: Any = None
        self.chromium: Any = None
        self.firefox: Any = None
        self.webkit: Any = None
        self.executable_path: str | None = None

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self.playwright = await async_playwright().start()
        self.chromium = self.playwright.chromium
        self.firefox = self.playwright.firefox
        self.webkit = self.playwright.webkit
        self.executable_path = self.settings.browser_executable_path or self.chromium.executable_path
        if not Path(self.executable_path).is_file():
            raise RuntimeError(
                "Chromium executable was not found. Install the Playwright Chromium browser "
                "or set BROWSER_EXECUTABLE_PATH."
            )
        logger.info("Browser executable: %s", self.executable_path)

    async def stop(self) -> None:
        if self.playwright is not None:
            with contextlib.suppress(Exception):
                await self.playwright.stop()
            self.playwright = None
            self.chromium = None
            self.firefox = None
            self.webkit = None
            self.executable_path = None


class AgentBrowserView:
    """One agent's view of the shared persistent browser.

    Browser-use tasks get a dedicated CDP controller focused on their own tab,
    so several chats can work in parallel in the same profile without racing on
    the main controller's current target. Firefox/WebKit tasks use the same
    view to pin their Playwright page.
    """

    def __init__(self, browser: "PersistentBrowser", page: Any, session: Any = None) -> None:
        self._browser = browser
        self._page = page
        self._session = session

    @property
    def supports_browser_use(self) -> bool:
        return self._browser.supports_browser_use

    @property
    def is_attached(self) -> bool:
        return self._browser.is_attached

    @property
    def session(self) -> Any:
        if self._session is not None:
            return self._session
        return self._browser.session

    async def agent_page(self) -> Any:
        return self._page


class PersistentBrowser:
    """One visible, persistent Chromium profile shared by the desktop, API and agent."""

    def __init__(
        self,
        settings: Settings,
        runtime: PlaywrightRuntime,
        engine: BrowserEngine,
        *,
        cdp_url: str | None = None,
        proxy_url: str = "",
    ) -> None:
        self.settings = settings
        self.runtime = runtime
        self.engine = engine
        self._external_url = cdp_url
        # The SOCKS5 URL this profile was launched with.  BrowserService uses
        # it to detect when a proxy connector has connected or gone away.
        self.proxy_url = proxy_url
        self._session: Any = None
        self._pw_browser: Any = None
        self._context: Any = None
        self._cdp_url: str | None = None
        self._started = False
        self._managed_process: subprocess.Popen[bytes] | None = None
        self._pages: dict[int, Any] = {}
        self._page_ids: dict[int, int] = {}
        self._next_page_id = 0
        self._active_page_id: int | None = None

    @property
    def session(self) -> Any:
        if self._session is None:
            raise RuntimeError("The browser session is not started.")
        return self._session

    @property
    def supports_browser_use(self) -> bool:
        return bool(self._external_url) or self.engine.use_browser_use

    @property
    def is_attached(self) -> bool:
        return bool(self._external_url)

    @property
    def supports_dedicated_agent_sessions(self) -> bool:
        return bool(self._cdp_url)

    @property
    def alive(self) -> bool:
        if not self._started:
            return False
        if self._managed_process is not None and self._managed_process.poll() is not None:
            return False
        try:
            if self._external_url:
                return bool(self._pw_browser and self._pw_browser.is_connected())
            if self._context is not None:
                browser = self._context.browser
                return bool(browser and browser.is_connected())
            if self._pw_browser is None:
                return False
            return bool(self._pw_browser.is_connected()) and bool(self._session and self._session.is_cdp_connected)
        except Exception:
            return False

    def _managed_executable(self) -> str:
        """Find the browser binary used for the direct (non-Playwright) launch."""

        override = self.settings.browser_executable_path
        if override:
            if Path(override).is_file():
                return override
            found = shutil.which(override)
            if found:
                return found
            raise RuntimeError(
                f"BROWSER_EXECUTABLE_PATH points to {override!r}, which is not executable."
            )
        if self.engine.channel:
            executable = channel_executable(self.engine)
            if executable:
                return executable
            raise RuntimeError(
                f"{self.engine.label} was selected but its executable was not found. "
                "Install it or choose another browser engine."
            )
        return str(self.runtime.executable_path)

    def _managed_launch_command(self, executable: str, profile_dir: Path, port: int) -> list[str]:
        """Build a normal-looking Chrome command line with a loopback debug port.

        This is deliberately close to how a person starts Chrome by hand: a
        regular profile, no Playwright automation switches and no
        ``--enable-automation`` flag.  ``browser-use`` and Playwright attach to
        the running browser over CDP afterwards.
        """

        command = [
            executable,
            # Use a real non-zero port.  Chrome 159 sets navigator.webdriver when
            # the debug port is 0 (the value ChromeDriver uses), even without
            # --enable-automation; a normal debug port keeps webdriver false.
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--password-store=basic",
            "--disable-dev-shm-usage",
            "--window-position=0,0",
            "--window-size=1580,840",
        ]
        if self.proxy_url:
            command.extend(
                [
                    f"--proxy-server={self.proxy_url}",
                    # Send even loopback targets through the connector, so every
                    # browser request uses the customer's network and no local
                    # service is reachable by accident.
                    "--proxy-bypass-list=<-loopback>",
                    # The reverse proxy bridge carries TCP; avoid QUIC/UDP
                    # attempts that would otherwise bypass or fail through it.
                    "--disable-quic",
                ]
            )
        if self.settings.browser_headless:
            command.append("--headless=new")
        if self.settings.browser_no_sandbox:
            command.extend(["--no-sandbox", "--disable-setuid-sandbox"])
        command.append("about:blank")
        return command

    @staticmethod
    def _free_local_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def _profile_dir(self) -> Path:
        data_dir: Path = self.settings.data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        profile_dir = data_dir / self.engine.profile_dir
        profile_dir.mkdir(parents=True, exist_ok=True)
        return profile_dir

    async def start(self) -> None:
        if self.alive:
            return
        if self._started:
            await self.close()
        if self._external_url:
            await self._start_external()
            return

        data_dir: Path = self.settings.data_dir
        profile_dir = self._profile_dir()
        downloads_dir = data_dir / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)

        if not self.engine.use_browser_use:
            browser_type = getattr(self.runtime, self.engine.family)
            try:
                context = await asyncio.wait_for(
                    browser_type.launch_persistent_context(
                        user_data_dir=profile_dir,
                        headless=self.settings.browser_headless,
                        downloads_path=downloads_dir,
                        accept_downloads=True,
                        no_viewport=True,
                        proxy={"server": self.proxy_url} if self.proxy_url else None,
                    ),
                    timeout=self.settings.browser_start_timeout_seconds,
                )
            except Exception:
                raise
            self._context = context
            self._started = True
            self._refresh_pages()
            logger.info(
                "Started %s persistent browser (%s pages)",
                self.engine.label,
                len(self._pages),
            )
            return

        await self._start_managed(profile_dir)

    async def _start_managed(self, profile_dir: Path) -> None:
        """Launch Chrome directly and attach over CDP.

        Playwright's own launcher adds automation switches and a debug pipe that
        some bot-protection systems flag.  Launching the installed Chrome binary
        ourselves, exactly as the reverse connector does on the user's computer,
        keeps the visible desktop browser closer to a normal profile.  The app
        still controls it through browser-use and Playwright over CDP.
        """

        executable = self._managed_executable()
        await asyncio.to_thread(self._end_profile_processes, profile_dir)
        log_path = self.settings.data_dir / "browser-launch.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        port = self._free_local_port()
        command = self._managed_launch_command(executable, profile_dir, port)
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=log,
                start_new_session=True,
            )
        self._managed_process = process
        try:
            cdp_url = await self._wait_for_managed_cdp(
                process, f"http://127.0.0.1:{port}", log_path
            )
            await self._attach_cdp(cdp_url, keep_alive=True)
        except Exception:
            self._managed_process = None
            await asyncio.to_thread(self._terminate_process, process)
            raise
        self._started = True
        self._refresh_pages()
        logger.info(
            "Started %s directly with a normal profile and remote debugging (%s pages)",
            self.engine.label,
            len(self._pages),
        )

    async def _wait_for_managed_cdp(
        self, process: subprocess.Popen[bytes], url: str, log_path: Path
    ) -> str:
        deadline = asyncio.get_running_loop().time() + self.settings.browser_start_timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"{self.engine.label} exited before opening its debug port. "
                    f"See {log_path}."
                )
            if self._cdp_http_ready(url):
                return url
            await asyncio.sleep(0.2)
        raise RuntimeError(
            f"{self.engine.label} did not expose its debug port within "
            f"{self.settings.browser_start_timeout_seconds:g} seconds. See {log_path}."
        )

    @staticmethod
    def _cdp_http_ready(url: str) -> bool:
        try:
            with urlopen(f"{url}/json/version", timeout=0.5) as response:
                return response.status == 200
        except Exception:
            return False

    async def _attach_cdp(self, url: str, *, keep_alive: bool) -> None:
        """Attach browser-use and Playwright to an already-running browser."""

        from browser_use import BrowserProfile, BrowserSession

        downloads_dir = self.settings.data_dir / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        session: Any = None
        pw_browser: Any = None
        try:
            pw_browser = await asyncio.wait_for(
                self.runtime.chromium.connect_over_cdp(url, timeout=30_000),
                timeout=self.settings.browser_start_timeout_seconds,
            )
            profile = BrowserProfile(
                cdp_url=url,
                keep_alive=keep_alive,
                downloads_path=str(downloads_dir),
                highlight_elements=False,
                enable_default_extensions=False,
                block_ip_addresses=False,
            )
            session = BrowserSession(browser_profile=profile)
            await asyncio.wait_for(
                session.start(),
                timeout=self.settings.browser_start_timeout_seconds,
            )
        except Exception:
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.stop()
            if pw_browser is not None:
                with contextlib.suppress(Exception):
                    await pw_browser.close()
            raise
        self._pw_browser = pw_browser
        self._session = session
        self._cdp_url = url

    async def _start_external(self) -> None:
        """Attach to a browser we do not own (the user's own Chrome over a tunnel).

        The app drives the existing tabs and profile through CDP. It must never
        shut that browser down when the connection is closed.
        """

        url = str(self._external_url or "")
        await self._attach_cdp(url, keep_alive=False)
        self._started = True
        self._refresh_pages()
        logger.info(
            "Attached to external %s browser at %s (%s pages)",
            self.engine.label,
            url,
            len(self._pages),
        )

    async def close(self) -> None:
        self._started = False
        session, self._session = self._session, None
        pw_browser, self._pw_browser = self._pw_browser, None
        context, self._context = self._context, None
        managed_process, self._managed_process = self._managed_process, None
        attached = bool(self._cdp_url)
        graceful_close = False
        if managed_process is not None:
            # Detach browser-use before Chrome starts going away, otherwise its
            # target watchdogs log errors for every closing tab. Then ask Chrome
            # to close through CDP: SIGTERM alone makes Chrome exit without
            # flushing its cookie database, while Browser.close shuts it down
            # normally so persistent login cookies survive for the next start.
            if session is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(session.stop(), timeout=10.0)
                session = None
            if pw_browser is not None:
                await self._close_browser_gracefully(pw_browser)
                graceful_close = True
        elif session is not None:
            with contextlib.suppress(Exception):
                if attached:
                    await session.stop()
                else:
                    await session.kill()
        if context is not None:
            with contextlib.suppress(Exception):
                await context.close()
        if pw_browser is not None:
            with contextlib.suppress(Exception):
                await pw_browser.close()
        if managed_process is not None:
            if graceful_close:
                await asyncio.to_thread(self._wait_for_exit, managed_process, 10.0)
            await asyncio.to_thread(self._terminate_process, managed_process)
        self._pages.clear()
        self._page_ids.clear()
        self._active_page_id = None
        self._cdp_url = None

    @staticmethod
    async def _close_browser_gracefully(browser: Any) -> None:
        try:
            cdp = await asyncio.wait_for(browser.new_browser_cdp_session(), timeout=5.0)
            await asyncio.wait_for(cdp.send("Browser.close"), timeout=5.0)
        except Exception:
            logger.debug("could not close the managed browser gracefully", exc_info=True)

    @staticmethod
    def _wait_for_exit(process: subprocess.Popen[bytes], timeout: float) -> bool:
        try:
            process.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    @staticmethod
    def _terminate_process(process: subprocess.Popen[bytes], timeout: float = 10.0) -> None:
        """Stop a browser process and its process group without touching other apps."""

        if process.poll() is not None:
            return
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            else:
                process.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            with contextlib.suppress(Exception):
                process.terminate()
        try:
            process.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError, OSError):
            with contextlib.suppress(Exception):
                process.kill()
        with contextlib.suppress(Exception):
            process.wait(timeout=2)

    @staticmethod
    def _end_profile_processes(profile_dir: Path) -> None:
        """Stop a browser left over from a previous API process using the same profile."""

        marker = str(profile_dir)
        current = os.getpid()
        stale: list[psutil.Process] = []
        for process in psutil.process_iter(["pid", "cmdline"]):
            try:
                if process.info["pid"] == current:
                    continue
                command = process.info.get("cmdline") or []
                if marker in command or f"--user-data-dir={marker}" in command:
                    stale.append(process)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if not stale:
            return
        for process in stale:
            with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                process.terminate()
        _, alive = psutil.wait_procs(stale, timeout=5)
        for process in alive:
            with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
                process.kill()
        if alive:
            with contextlib.suppress(Exception):
                psutil.wait_procs(alive, timeout=2)
        logger.warning(
            "Terminated %s stale browser process(es) using profile %s",
            len(stale),
            profile_dir,
        )

    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------
    def _refresh_pages(self) -> None:
        live: list[Any] = []
        if self._context is not None:
            contexts = [self._context]
        elif self._pw_browser is not None:
            contexts = list(self._pw_browser.contexts)
        else:
            contexts = []
        for context in contexts:
            for page in context.pages:
                if not page.is_closed():
                    live.append(page)
        live_ids = {id(page) for page in live}
        for page_id, page in list(self._pages.items()):
            if id(page) not in live_ids:
                self._pages.pop(page_id, None)
                self._page_ids.pop(id(page), None)
        for page in live:
            if id(page) not in self._page_ids:
                self._page_ids[id(page)] = self._next_page_id
                self._pages[self._next_page_id] = page
                self._next_page_id += 1
        if self._active_page_id not in self._pages:
            self._active_page_id = max(self._pages) if self._pages else None

    def _page_for(self, page_id: int | None) -> tuple[int, Any]:
        self._refresh_pages()
        if page_id is not None:
            page = self._pages.get(page_id)
            if page is None:
                raise AppError("page_not_found", f"No open page has id {page_id}.", status_code=404)
            return page_id, page
        if self._active_page_id is None:
            raise AppError("no_open_page", "The browser has no open pages.", status_code=409)
        page = self._pages.get(self._active_page_id)
        if page is None:
            raise AppError("no_open_page", "The browser has no open pages.", status_code=409)
        return self._active_page_id, page

    async def _safe_title(self, page: Any) -> str:
        try:
            return await asyncio.wait_for(page.title(), timeout=3.0)
        except Exception:
            return ""

    async def _page_info(self, page_id: int, page: Any) -> PageInfo:
        return PageInfo(
            page_id=page_id,
            url=page.url,
            title=await self._safe_title(page),
            active=page_id == self._active_page_id,
        )

    async def pages(self) -> tuple[int | None, list[PageInfo]]:
        self._refresh_pages()
        infos = [await self._page_info(page_id, page) for page_id, page in list(self._pages.items())]
        return self._active_page_id, infos

    async def active_page(self) -> PageInfo | None:
        _, infos = await self.pages()
        return next((info for info in infos if info.active), infos[-1] if infos else None)

    async def focus_page(self, page_id: int) -> PageInfo:
        self._refresh_pages()
        page = self._pages.get(page_id)
        if page is None:
            raise AppError("page_not_found", f"No open page has id {page_id}.", status_code=404)
        self._active_page_id = page_id
        if self.supports_browser_use:
            await self._sync_agent_focus()
        else:
            with contextlib.suppress(Exception):
                await page.bring_to_front()
        return await self._page_info(page_id, page)

    async def agent_page(self) -> Any:
        self._refresh_pages()
        if self._active_page_id is None:
            raise AppError("no_open_page", "The browser has no open pages.", status_code=409)
        page = self._pages.get(self._active_page_id)
        if page is None:
            raise AppError("no_open_page", "The selected page is no longer open.", status_code=409)
        return page

    async def page_content(self, page_id: int | None = None, max_chars: int | None = None) -> PageContent:
        resolved_id, page = self._page_for(page_id)
        limit = min(max_chars or self.settings.page_text_max_chars, self.settings.page_text_max_chars)
        try:
            data = await asyncio.wait_for(
                page.evaluate(
                    """(maxLinks) => {
                        const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                        const body = document.body;
                        const text = body ? (body.innerText || '') : (document.documentElement ? (document.documentElement.innerText || '') : '');
                        const seen = new Set();
                        const links = [];
                        for (const a of document.querySelectorAll('a[href]')) {
                            if (links.length >= maxLinks) break;
                            const href = a.href;
                            if (!href || seen.has(href) || !/^https?:/i.test(href)) continue;
                            seen.add(href);
                            links.push({
                                href,
                                text: clean(a.innerText || a.textContent || a.getAttribute('aria-label') || '').slice(0, 300),
                            });
                        }
                        return {text, links, title: document.title};
                    }""",
                    self.settings.page_links_max,
                ),
                timeout=self._timeout_ms(None) / 1000,
            )
        except Exception as exc:
            raise self._command_error(exc, "read_page") from None
        full_text = str(data.get("text") or "")
        limit = max(1000, int(limit))
        return PageContent(
            page_id=resolved_id,
            url=page.url,
            title=str(data.get("title") or await self._safe_title(page)),
            text=full_text[:limit],
            text_length=len(full_text),
            truncated=len(full_text) > limit,
            links=[LinkInfo(**link) for link in data.get("links", [])[: self.settings.page_links_max]],
        )

    def page_context(self) -> Any:
        """Return the one persistent browser context that owns the profile."""

        if self._context is not None:
            return self._context
        if self._pw_browser is not None and self._pw_browser.contexts:
            return self._pw_browser.contexts[0]
        raise AppError("browser_not_running", "The browser is not running.", status_code=409)

    async def new_watcher_page(self, url: str, *, timeout_ms: int) -> Any:
        """Open a tab for a page watcher in the persistent logged-in profile."""

        context = self.page_context()
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception:
            with contextlib.suppress(Exception):
                await page.close(run_before_unload=False)
            raise
        return page

    async def take_screenshot(self, page_id: int | None = None, full_page: bool = False) -> tuple[bytes, PageInfo]:
        resolved_id, page = self._page_for(page_id)
        timeout = self._timeout_ms(None)
        if full_page:
            try:
                metrics = await page.evaluate(
                    "() => ({w: document.documentElement ? document.documentElement.scrollWidth : 0, "
                    "h: document.documentElement ? document.documentElement.scrollHeight : 0})"
                )
            except Exception:
                metrics = {}
            if int(metrics.get("w") or 0) > 8_000 or int(metrics.get("h") or 0) > 25_000:
                raise AppError(
                    "screenshot_too_large",
                    "The full page is too large to capture safely; use full_page=false.",
                    status_code=422,
                )
        try:
            image = await page.screenshot(full_page=full_page, type="png", timeout=timeout)
        except Exception as exc:
            raise self._command_error(exc, "screenshot") from None
        if len(image) > 25_000_000:
            raise AppError("screenshot_too_large", "The screenshot exceeds 25 MB.", status_code=413)
        return image, await self._page_info(resolved_id, page)

    async def sync_agent_page(self) -> None:
        if not self.alive:
            return
        self._refresh_pages()
        try:
            url = await asyncio.wait_for(self._session.get_current_page_url(), timeout=3.0)
        except Exception:
            return
        matches = [page_id for page_id, page in self._pages.items() if page.url == url]
        if url and matches:
            self._active_page_id = matches[-1]

    async def select_visible_page(self) -> int | None:
        """Focus the tab a human is most likely looking at.

        Browser-use keeps its own focus target and does not necessarily follow
        the tab the user activated. For unbound agent tasks, use the page that
        reports itself visible/focused in the browser so the agent starts in
        the Connected browser tab (or managed desktop tab) the user sees.
        """

        self._refresh_pages()
        best_id: int | None = None
        best_score = 0
        for page_id, page in list(self._pages.items()):
            try:
                state = await asyncio.wait_for(
                    page.evaluate(
                        "() => ({visible: document.visibilityState === 'visible', "
                        "focused: document.hasFocus()})"
                    ),
                    timeout=1.5,
                )
            except Exception:
                continue
            if not isinstance(state, dict):
                continue
            score = int(bool(state.get("visible"))) + (2 if state.get("focused") else 0)
            if score > best_score:
                best_score = score
                best_id = page_id
        if best_id is None:
            return self._active_page_id
        self._active_page_id = best_id
        if self.supports_browser_use:
            await self._sync_agent_focus()
        else:
            page = self._pages.get(best_id)
            if page is not None:
                with contextlib.suppress(Exception):
                    await page.bring_to_front()
        return best_id

    async def _sync_agent_focus(self) -> None:
        if not self.alive or self._session is None:
            return
        try:
            self._refresh_pages()
            if self._active_page_id is None or self._active_page_id not in self._pages:
                return
            page = self._pages[self._active_page_id]
            target_id = await self._page_target_id(page)
            if target_id:
                await self._session.get_or_create_cdp_session(target_id=target_id, focus=True)
        except Exception:
            logger.debug("could not sync browser-use focus", exc_info=True)

    async def _page_target_id(self, page: Any) -> str:
        cdp = await page.context.new_cdp_session(page)
        try:
            info = await cdp.send("Target.getTargetInfo")
        finally:
            with contextlib.suppress(Exception):
                await cdp.detach()
        return str((info or {}).get("targetInfo", {}).get("targetId") or "")

    async def agent_target(self, page_id: int) -> tuple[Any, str]:
        self._refresh_pages()
        page = self._pages.get(page_id)
        if page is None:
            raise AppError("page_not_found", f"No open page has id {page_id}.", status_code=404)
        if not self.engine.use_browser_use:
            return page, ""
        if not self._cdp_url:
            raise AppError(
                "browser_not_running",
                "The browser has no CDP endpoint for a parallel agent session.",
                status_code=409,
            )
        target_id = await self._page_target_id(page)
        if not target_id:
            raise AppError(
                "target_not_found",
                f"The browser tab {page_id} has no CDP target.",
                status_code=404,
            )
        return page, target_id

    async def new_agent_session(self, target_id: str) -> Any:
        """Attach a second browser-use controller to this browser's own tab.

        The controller connects over the same CDP endpoint and owns its focus
        target, so it shares the persistent profile/cookies while another chat
        is working in a different tab.
        """

        from browser_use import BrowserProfile, BrowserSession

        if not self._cdp_url:
            raise AppError(
                "browser_not_running",
                "The browser has no CDP endpoint for a parallel agent session.",
                status_code=409,
            )
        profile = BrowserProfile(
            cdp_url=self._cdp_url,
            keep_alive=False,
            downloads_path=str(self.settings.data_dir / "downloads"),
            highlight_elements=False,
            enable_default_extensions=False,
            block_ip_addresses=False,
        )
        session = BrowserSession(browser_profile=profile)
        try:
            await asyncio.wait_for(
                session.start(), timeout=self.settings.browser_start_timeout_seconds
            )
            await session.get_or_create_cdp_session(target_id=target_id, focus=True)
        except Exception:
            with contextlib.suppress(Exception):
                await session.stop()
            raise
        return session

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------
    def _timeout_ms(self, requested: int | None) -> int:
        default = self.settings.browser_command_timeout_ms
        maximum = self.settings.max_command_timeout_ms
        return max(100, min(requested or default, maximum))

    @staticmethod
    def _clean_error(exc: BaseException) -> str:
        text = str(exc)
        return text if len(text) <= 1_500 else text[:1_500] + "…"

    def _command_error(self, exc: BaseException, command: str) -> AppError:
        try:
            from playwright.async_api import Error as PlaywrightError
            from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        except Exception:  # pragma: no cover
            return AppError("command_failed", self._clean_error(exc), status_code=422)
        if isinstance(exc, PlaywrightTimeoutError):
            return AppError("command_timeout", f"The {command} command timed out.", status_code=504)
        if isinstance(exc, PlaywrightError):
            return AppError("command_failed", self._clean_error(exc), status_code=422)
        return AppError("command_failed", self._clean_error(exc), status_code=422)

    @staticmethod
    def _validate_navigation_url(url: str) -> None:
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise AppError("url_blocked", f"Invalid URL: {exc}", status_code=403) from None
        if parsed.scheme not in {"http", "https"}:
            raise AppError("url_blocked", "Only http:// and https:// URLs are allowed.", status_code=403)
        if not parsed.hostname:
            raise AppError("url_blocked", "The URL has no hostname.", status_code=403)
        if parsed.username or parsed.password:
            raise AppError("url_blocked", "URLs with embedded credentials are not allowed.", status_code=403)

    async def execute(self, command: BrowserCommand) -> BrowserOutcome:
        if not self.alive:
            raise AppError("browser_not_running", "The browser is not running.", status_code=409)
        try:
            async with asyncio.timeout(max(5.0, self._timeout_ms(getattr(command, "timeout_ms", None)) / 1000 + 15.0)):
                outcome = await self._execute(command)
            await self._sync_agent_focus()
            return outcome
        except AppError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._command_error(exc, command.command) from None

    async def _execute(self, command: BrowserCommand) -> BrowserOutcome:
        timeout = self._timeout_ms(getattr(command, "timeout_ms", None))

        if isinstance(command, WaitCommand):
            await asyncio.sleep(command.ms / 1000)
            return BrowserOutcome(result={"waited_ms": command.ms}, page=await self.active_page())

        if isinstance(command, NewTabCommand):
            if self._context is not None:
                context = self._context
            elif self._pw_browser is not None:
                context = self._pw_browser.contexts[0]
            else:
                raise AppError("browser_not_running", "The browser is not running.", status_code=409)
            if command.url:
                self._validate_navigation_url(command.url)
            page = await context.new_page()
            self._refresh_pages()
            page_id = self._page_ids.get(id(page))
            if page_id is None:
                self._refresh_pages()
                page_id = self._page_ids.get(id(page))
            if page_id is None:
                raise AppError("page_not_found", "The new tab could not be registered.", status_code=500)
            self._active_page_id = page_id
            if command.url:
                await page.goto(command.url, wait_until=command.wait_until, timeout=timeout)
            return BrowserOutcome(result={"created": True, "url": page.url}, page=await self._page_info(page_id, page))

        if isinstance(command, SwitchTabCommand):
            self._refresh_pages()
            page = self._pages.get(command.page_id)
            if page is None:
                raise AppError("page_not_found", f"No open page has id {command.page_id}.", status_code=404)
            self._active_page_id = command.page_id
            return BrowserOutcome(page=await self._page_info(command.page_id, page))

        if isinstance(command, CloseTabCommand):
            page_id, page = self._page_for(command.page_id)
            await page.close(run_before_unload=False)
            self._refresh_pages()
            return BrowserOutcome(result={"closed_page_id": page_id}, page=await self.active_page())

        if isinstance(command, ScreenshotCommand):
            image, page_info = await self.take_screenshot(command.page_id, command.full_page)
            return BrowserOutcome(
                result={"full_page": command.full_page, "content_type": "image/png"},
                page=page_info,
                screenshot=image,
            )

        if isinstance(command, ReadPageCommand):
            content = await self.page_content(command.page_id, command.max_chars)
            _, infos = await self.pages()
            current = next((info for info in infos if info.page_id == content.page_id), None)
            return BrowserOutcome(result=content.model_dump(mode="json"), page=current)

        page_id, page = self._page_for(command.page_id)

        if isinstance(command, GotoCommand):
            self._validate_navigation_url(command.url)
            await page.goto(command.url, wait_until=command.wait_until, timeout=timeout)
        elif isinstance(command, GoBackCommand):
            await page.go_back(wait_until=command.wait_until, timeout=timeout)
        elif isinstance(command, GoForwardCommand):
            await page.go_forward(wait_until=command.wait_until, timeout=timeout)
        elif isinstance(command, ReloadCommand):
            await page.reload(wait_until=command.wait_until, timeout=timeout)
        elif isinstance(command, ClickCommand):
            await page.locator(command.selector).click(
                button=command.button, click_count=command.click_count, timeout=timeout
            )
        elif isinstance(command, FillCommand):
            await page.locator(command.selector).fill(command.value, timeout=timeout)
        elif isinstance(command, TypeCommand):
            await page.locator(command.selector).press_sequentially(
                command.text, delay=command.delay_ms, timeout=timeout
            )
        elif isinstance(command, PressCommand):
            if command.selector:
                await page.locator(command.selector).press(command.key, timeout=timeout)
            else:
                await page.keyboard.press(command.key)
        elif isinstance(command, HoverCommand):
            await page.locator(command.selector).hover(timeout=timeout)
        elif isinstance(command, SelectOptionCommand):
            await page.locator(command.selector).select_option(command.values, timeout=timeout)
        elif isinstance(command, CheckCommand):
            await page.locator(command.selector).check(timeout=timeout)
        elif isinstance(command, UncheckCommand):
            await page.locator(command.selector).uncheck(timeout=timeout)
        elif isinstance(command, WaitForCommand):
            await page.locator(command.selector).wait_for(state=command.state, timeout=timeout)
        else:  # pragma: no cover
            raise AppError("unknown_command", f"Unsupported command {command.command!r}.", status_code=400)

        self._refresh_pages()
        current_page = self._pages.get(page_id, page)
        return BrowserOutcome(result={"url": current_page.url}, page=await self._page_info(page_id, current_page))


class BrowserService:
    """Serialises access to the one persistent browser shared by commands and agent tasks."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.runtime = PlaywrightRuntime(settings)
        self._browser: PersistentBrowser | None = None
        self._engine = get_engine(read_selected_engine(settings))
        self._connection = load_browser_connection(settings)
        self._tunnel: SshTunnel | None = None
        self._tunnel_key: tuple[Any, ...] | None = None
        self._connector: Any = None
        # Runtime-only SOCKS5 URL provided by a connected proxy-mode reverse
        # connector. It is not persisted, so an app restart falls back to a
        # direct browser launch.
        self._proxy_url: str = ""
        self._lock = asyncio.Lock()
        self.active_agent_tasks: set[str] = set()
        self._page_locks: dict[int, asyncio.Lock] = {}
        self._watcher_pages: dict[str, Any] = {}
        self._running = False

    @property
    def active_agent_task_id(self) -> str | None:
        """The first active agent task id, for status details and old callers."""

        return next(iter(self.active_agent_tasks), None)

    @property
    def busy(self) -> bool:
        return bool(self.active_agent_tasks) or self._lock.locked()

    @property
    def engine(self) -> BrowserEngine:
        return self._engine

    @property
    def connection(self) -> BrowserConnection:
        return self._connection

    def attach_connector(self, connector: Any) -> None:
        self._connector = connector

    def _connection_view(self, *, browser_running: bool) -> dict[str, Any]:
        view = connection_view(
            self.settings,
            self._connection,
            tunnel=self._tunnel,
            browser_running=browser_running,
        )
        if self._connector is not None:
            with contextlib.suppress(Exception):
                view["connector"] = self._connector.status()
        return view

    def engine_list(self) -> list[dict[str, Any]]:
        rows = [engine_info(engine, self.runtime) for engine in SUPPORTED_ENGINES.values()]
        if self._connection.mode == "external":
            rows.append(
                {
                    "id": "external",
                    "label": "Connected browser",
                    "available": True,
                    "supports_agent": True,
                }
            )
        return rows

    async def start(self) -> None:
        await self.runtime.start()
        if not engine_available(self._engine, self.runtime):
            fallback = get_engine("chromium")
            if engine_available(fallback, self.runtime):
                self._engine = fallback
                with contextlib.suppress(OSError):
                    write_selected_engine(self.settings, fallback.id)
        self._running = True

    async def stop(self) -> None:
        self._running = False
        async with self._lock:
            await self._close_browser_locked()
        await self.runtime.stop()

    async def _close_browser_locked(self) -> None:
        browser, self._browser = self._browser, None
        self._watcher_pages.clear()
        if browser is not None:
            with contextlib.suppress(Exception):
                await browser.close()
        await self._stop_tunnel_locked()

    async def _stop_tunnel_locked(self) -> None:
        tunnel, self._tunnel = self._tunnel, None
        self._tunnel_key = None
        if tunnel is not None:
            with contextlib.suppress(Exception):
                await tunnel.stop()

    def _tunnel_config_key(self) -> tuple[Any, ...] | None:
        ssh = self._connection.ssh
        if self._connection.mode != "external" or ssh is None:
            return None
        return (
            ssh.host,
            ssh.username,
            ssh.port,
            ssh.local_port,
            ssh.remote_host,
            ssh.remote_port,
        )

    async def _ensure_tunnel_locked(self) -> str:
        """Start the configured SSH forward when needed and return the CDP URL."""

        connection = self._connection
        if connection.mode != "external":
            return ""
        if connection.ssh is None:
            return connection.cdp_url
        key = self._tunnel_config_key()
        if self._tunnel is not None and self._tunnel_key != key:
            await self._stop_tunnel_locked()
        if self._tunnel is None:
            self._tunnel = SshTunnel(self.settings, connection.ssh)
            self._tunnel_key = key
        if not self._tunnel.alive:
            await self._tunnel.start()
        return effective_cdp_url(connection)

    async def _ensure_browser_locked(self) -> PersistentBrowser:
        external = self._connection.mode == "external"
        desired_proxy = "" if external else self._proxy_url
        browser = self._browser
        if browser is not None and browser.alive:
            launched_proxy = getattr(browser, "proxy_url", "")
            if launched_proxy == desired_proxy or self.active_agent_tasks:
                return browser
            # The proxy connector connected or disconnected while the browser
            # was idle. Restart only when no other agent task is using it.
        if browser is not None:
            await self._close_browser_locked()
        cdp_url = None
        if external:
            cdp_url = await self._ensure_tunnel_locked()
            if not cdp_url:
                raise AppError(
                    "browser_connection_invalid",
                    "The external browser has no reachable CDP endpoint.",
                    status_code=409,
                )
        browser = PersistentBrowser(
            self.settings,
            self.runtime,
            self._engine,
            cdp_url=cdp_url,
            proxy_url=desired_proxy,
        )
        try:
            await browser.start()
        except Exception:
            with contextlib.suppress(Exception):
                await browser.close()
            raise
        self._browser = browser
        return browser

    def _require_no_agents(self) -> None:
        if self.active_agent_tasks or self._lock.locked():
            raise conflict(
                "task_busy",
                "The browser is running an agent task or another operation. Stop the tasks or retry shortly.",
                details={"agent_task_ids": sorted(self.active_agent_tasks)},
            )

    async def start_browser(self) -> None:
        if self.active_agent_tasks or self._lock.locked():
            raise conflict("task_busy", "The browser is already in use. Retry shortly.")
        await self._lock.acquire()
        try:
            try:
                await self._ensure_browser_locked()
            except AppError:
                raise
            except Exception as exc:
                raise AppError(
                    "browser_start_failed",
                    f"The browser could not be started: {self._safe_error(exc)}",
                    status_code=502,
                ) from None
        finally:
            self._lock.release()

    @asynccontextmanager
    async def agent_lease(self, task_id: str, page_id: int | None = None):
        if page_id is None:
            # Legacy tasks without a tab run one at a time, but use a fresh
            # browser-use controller for the visible tab so it rediscovers tabs
            # the user opened after the shared controller attached.
            await self._lock.acquire()
            session: Any = None
            try:
                try:
                    browser = await self._ensure_browser_locked()
                except AppError:
                    raise
                except Exception as exc:
                    raise AppError(
                        "browser_start_failed",
                        f"The browser could not be started: {self._safe_error(exc)}",
                        status_code=502,
                    ) from None
                self.active_agent_tasks.add(task_id)
                selected_id: int | None = None
                with contextlib.suppress(Exception):
                    selected_id = await browser.select_visible_page()
                if (
                    browser.supports_browser_use
                    and getattr(browser, "supports_dedicated_agent_sessions", False)
                    and selected_id is not None
                ):
                    try:
                        page, target_id = await browser.agent_target(selected_id)
                    except AppError:
                        raise
                    except Exception as exc:
                        raise AppError(
                            "command_failed", self._safe_error(exc), status_code=422
                        ) from None
                    session = await browser.new_agent_session(target_id)
                    yield AgentBrowserView(browser, page, session)
                else:
                    yield browser
            finally:
                if session is not None:
                    with contextlib.suppress(Exception):
                        await session.stop()
                self.active_agent_tasks.discard(task_id)
                self._lock.release()
            return

        # A task bound to a tab gets its own browser-use controller focused on
        # that tab. Other chats can run in different tabs at the same time in
        # the same persistent browser/profile.
        page_lock = self._page_locks.setdefault(page_id, asyncio.Lock())
        async with page_lock:
            async with self._lock:
                try:
                    browser = await self._ensure_browser_locked()
                except AppError:
                    raise
                except Exception as exc:
                    raise AppError(
                        "browser_start_failed",
                        f"The browser could not be started: {self._safe_error(exc)}",
                        status_code=502,
                    ) from None
                try:
                    page, target_id = await browser.agent_target(page_id)
                except AppError:
                    raise
                except Exception as exc:
                    raise AppError(
                        "command_failed", self._safe_error(exc), status_code=422
                    ) from None
                self.active_agent_tasks.add(task_id)

            session: Any = None
            try:
                if browser.supports_browser_use:
                    session = await browser.new_agent_session(target_id)
                yield AgentBrowserView(browser, page, session)
            finally:
                if session is not None:
                    with contextlib.suppress(Exception):
                        await session.stop()
                self.active_agent_tasks.discard(task_id)

    async def status(self) -> dict[str, Any]:
        browser = self._browser
        running = bool(browser is not None and browser.alive)
        busy = self.busy
        engine = {
            "engine": "external" if self._connection.mode == "external" else self._engine.id,
            "engines": self.engine_list(),
            "connection": self._connection_view(browser_running=running),
        }
        if not running or browser is None:
            return {
                "browser_running": running,
                "browser_busy": busy,
                "active_page_id": None,
                "pages": [],
                "user_files_root": USER_FILES_ROOT,
                **engine,
            }
        if busy:
            active = None
            pages: list[PageInfo] = []
            try:
                active, pages = await browser.pages()
            except Exception:
                pass
            return {
                "browser_running": True,
                "browser_busy": True,
                "active_page_id": active,
                "pages": pages,
                "user_files_root": USER_FILES_ROOT,
                **engine,
            }
        await self._lock.acquire()
        try:
            active, pages = await browser.pages()
            return {
                "browser_running": True,
                "browser_busy": False,
                "active_page_id": active,
                "pages": pages,
                "user_files_root": USER_FILES_ROOT,
                **engine,
            }
        finally:
            self._lock.release()

    def connection_status(self) -> dict[str, Any]:
        browser = self._browser
        return self._connection_view(
            browser_running=bool(browser is not None and browser.alive)
        )

    async def update_connection(
        self,
        connection: BrowserConnection,
        *,
        private_key: str | None = None,
        known_hosts: str | None = None,
    ) -> dict[str, Any]:
        """Replace the browser connection, keeping old working settings on failure."""

        validated = validate_connection(connection)
        if validated.ssh is not None and not ssh_available():
            raise AppError(
                "ssh_unavailable",
                "The OpenSSH client is not installed on the Playwright Desktop server.",
                status_code=409,
            )
        if self.active_agent_tasks or self._lock.locked():
            raise conflict(
                "task_busy",
                "The browser is in use. Change the browser connection after the current task finishes.",
            )

        await self._lock.acquire()
        previous = self._connection
        snapshot = snapshot_connection_files(self.settings)
        was_running = bool(self._browser is not None and self._browser.alive)
        had_browser = self._browser is not None
        try:
            if had_browser:
                await self._close_browser_locked()
            else:
                await self._stop_tunnel_locked()
            try:
                self._connection = save_browser_connection(
                    self.settings,
                    validated,
                    private_key=private_key,
                    known_hosts=known_hosts,
                )
                if was_running:
                    await self._ensure_browser_locked()
            except Exception as exc:
                await self._close_browser_locked()
                restore_connection_files(self.settings, snapshot)
                self._connection = previous
                if was_running:
                    with contextlib.suppress(Exception):
                        await self._ensure_browser_locked()
                if isinstance(exc, AppError):
                    raise
                raise AppError(
                    "browser_connection_failed",
                    f"The browser connection could not be applied: {self._safe_error(exc)}",
                    status_code=502,
                ) from None
            return self.connection_status()
        finally:
            self._lock.release()

    async def activate_connector(self, cdp_url: str) -> dict[str, Any]:
        """Switch the browser to the local CDP bridge opened by a connector."""

        connection = BrowserConnection(mode="external", cdp_url=cdp_url)
        if self._connection != connection:
            await self.update_connection(connection)
        if self._browser is None or not self._browser.alive:
            await self.start_browser()
        return self.connection_status()

    async def activate_proxy(self, proxy_url: str) -> dict[str, Any]:
        """Route the managed cloud browser through a connector SOCKS5 bridge."""

        proxy_url = (proxy_url or "").strip()
        if not proxy_url:
            raise AppError(
                "invalid_proxy",
                "The proxy connector did not provide a SOCKS5 endpoint.",
                status_code=409,
            )
        if self.active_agent_tasks or self._lock.locked():
            raise conflict(
                "task_busy",
                "The browser is in use. Finish the current task or wait for it to become idle, then rerun the proxy connector.",
            )
        if self._connection.mode != "managed":
            await self.update_connection(BrowserConnection(mode="managed"))
        await self._set_proxy_and_restart(proxy_url)
        return self.connection_status()

    async def _set_proxy_and_restart(self, proxy_url: str) -> None:
        if self._connection.mode != "managed":
            raise AppError(
                "browser_connection_invalid",
                "A managed cloud browser is required to use the proxy connector.",
                status_code=409,
            )
        if self.active_agent_tasks or self._lock.locked():
            raise conflict(
                "task_busy",
                "The browser is in use. Finish the current task or wait for it to become idle, then rerun the proxy connector.",
            )
        if (
            self._proxy_url == proxy_url
            and self._browser is not None
            and self._browser.alive
            and getattr(self._browser, "proxy_url", "") == proxy_url
        ):
            return
        await self._lock.acquire()
        try:
            if self.active_agent_tasks:
                raise conflict(
                    "task_busy",
                    "The browser is in use. Finish the current task or wait for it to become idle, then rerun the proxy connector.",
                )
            previous = self._proxy_url
            self._proxy_url = proxy_url
            try:
                await self._close_browser_locked()
                await self._ensure_browser_locked()
            except Exception:
                self._proxy_url = previous
                with contextlib.suppress(Exception):
                    await self._close_browser_locked()
                    await self._ensure_browser_locked()
                raise
        finally:
            self._lock.release()

    async def clear_proxy(self) -> None:
        """Stop using a connector proxy; the browser restarts on its next use."""

        if not self._proxy_url and (
            self._browser is None or not getattr(self._browser, "proxy_url", "")
        ):
            return
        self._proxy_url = ""
        browser = self._browser
        if browser is None or not browser.alive or not getattr(browser, "proxy_url", ""):
            return
        if self.active_agent_tasks or self._lock.locked():
            # The next browser access notices the proxy mismatch and restarts
            # the browser without it.
            return
        await self._lock.acquire()
        try:
            if self.active_agent_tasks:
                return
            browser = self._browser
            if browser is not None and browser.alive and getattr(browser, "proxy_url", ""):
                await self._close_browser_locked()
        finally:
            self._lock.release()

    async def change_engine(self, engine_id: str) -> None:
        requested = str(engine_id or "").strip().lower()
        if requested == "external":
            if self._connection.mode == "external":
                raise conflict(
                    "browser_already_connected",
                    "The connected browser is already active. Choose a managed browser engine "
                    "to switch back, or use the Connection guide to reconnect your computer.",
                )
            raise conflict(
                "browser_external_unavailable",
                "No connected browser is active. Use the Connection guide to connect your "
                "computer, or choose a managed browser engine.",
            )
        try:
            new_engine = get_engine(engine_id)
        except ValueError as exc:
            raise AppError("invalid_browser", str(exc), status_code=422) from None
        if not engine_available(new_engine, self.runtime):
            raise AppError(
                "browser_unavailable",
                f"{new_engine.label} is not installed on this deployment.",
                status_code=409,
            )
        if self.active_agent_tasks or self._lock.locked():
            raise conflict("task_busy", "The browser is in use. Switch browsers after the current task finishes.")

        if self._connection.mode == "external":
            # Picking a local browser profile is also the way out of the
            # attached (external) connection when the caller only knows the
            # browser-engine route, such as the portal's profile selector.
            await self._lock.acquire()
            previous_engine = self._engine
            previous_connection = self._connection
            snapshot = snapshot_connection_files(self.settings)
            was_running = bool(self._browser is not None and self._browser.alive)
            had_browser = self._browser is not None
            try:
                if had_browser:
                    await self._close_browser_locked()
                else:
                    await self._stop_tunnel_locked()
                self._connection = save_browser_connection(
                    self.settings,
                    BrowserConnection(
                        mode="managed",
                        cdp_url=previous_connection.cdp_url if previous_connection.ssh is None else "",
                    ),
                )
                self._engine = new_engine
                write_selected_engine(self.settings, engine_id)
                if was_running:
                    try:
                        await self._ensure_browser_locked()
                    except Exception as exc:
                        await self._close_browser_locked()
                        restore_connection_files(self.settings, snapshot)
                        self._connection = previous_connection
                        self._engine = previous_engine
                        write_selected_engine(self.settings, previous_engine.id)
                        with contextlib.suppress(Exception):
                            await self._ensure_browser_locked()
                        if isinstance(exc, AppError):
                            raise
                        raise AppError(
                            "browser_start_failed",
                            f"{new_engine.label} could not be started: {self._safe_error(exc)}",
                            status_code=502,
                        ) from None
            finally:
                self._lock.release()
            return

        await self._lock.acquire()
        previous = self._engine
        was_running = self._browser is not None and self._browser.alive
        try:
            if self._browser is not None:
                await self._close_browser_locked()
            self._engine = new_engine
            write_selected_engine(self.settings, engine_id)
            if was_running:
                try:
                    await self._ensure_browser_locked()
                except Exception as exc:
                    self._engine = previous
                    write_selected_engine(self.settings, previous.id)
                    with contextlib.suppress(Exception):
                        await self._ensure_browser_locked()
                    raise AppError(
                        "browser_start_failed",
                        f"{new_engine.label} could not be started: {self._safe_error(exc)}",
                        status_code=502,
                    ) from None
        finally:
            self._lock.release()

    # ------------------------------------------------------------------
    # Page watchers
    # ------------------------------------------------------------------
    async def _watcher_browser_locked(self) -> PersistentBrowser:
        try:
            return await self._ensure_browser_locked()
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "browser_start_failed",
                f"The browser could not be started: {self._safe_error(exc)}",
                status_code=502,
            ) from None

    async def _watcher_page_locked(
        self,
        browser: PersistentBrowser,
        key: str,
        start_url: str,
    ) -> tuple[Any, bool]:
        page = self._watcher_pages.get(key)
        if page is not None:
            try:
                if not page.is_closed():
                    return page, False
            except Exception:
                pass
            self._watcher_pages.pop(key, None)
        try:
            page = await browser.new_watcher_page(
                start_url, timeout_ms=self._watcher_timeout_ms()
            )
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "watcher_page_failed",
                f"The watched page could not be opened: {self._safe_error(exc)}",
                status_code=502,
            ) from None
        self._watcher_pages[key] = page
        return page, True

    def _watcher_timeout_ms(self) -> int:
        return max(
            1_000,
            min(self.settings.browser_command_timeout_ms, self.settings.max_command_timeout_ms),
        )

    async def watcher_page_status(self, key: str, start_url: str) -> dict[str, Any]:
        await self._lock.acquire()
        try:
            browser = await self._watcher_browser_locked()
            page, created = await self._watcher_page_locked(browser, key, start_url)
            return {
                "page_url": page.url,
                "page_title": await browser._safe_title(page),
                "created": created,
            }
        finally:
            self._lock.release()

    async def watcher_page_eval(
        self,
        key: str,
        start_url: str,
        script: str,
        *,
        reload: bool = False,
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        await self._lock.acquire()
        try:
            browser = await self._watcher_browser_locked()
            page, created = await self._watcher_page_locked(browser, key, start_url)
            try:
                if reload:
                    await page.reload(
                        wait_until="domcontentloaded",
                        timeout=self._watcher_timeout_ms(),
                    )
                result = await asyncio.wait_for(
                    page.evaluate(script),
                    timeout=max(0.5, timeout_seconds),
                )
            except AppError:
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise AppError(
                    "watcher_check_failed",
                    f"The watched page could not be evaluated: {self._safe_error(exc)}",
                    status_code=502,
                ) from None
            return {
                "page_url": page.url,
                "page_title": await browser._safe_title(page),
                "created": created,
                "reloaded": bool(reload),
                "result": result,
            }
        finally:
            self._lock.release()

    async def close_watcher_page(self, key: str) -> None:
        await self._lock.acquire()
        try:
            page = self._watcher_pages.pop(key, None)
            if page is not None:
                with contextlib.suppress(Exception):
                    await page.close(run_before_unload=False)
        finally:
            self._lock.release()

    async def _locked_browser(self, *, require_running: bool = False) -> PersistentBrowser:
        await self._lock.acquire()
        try:
            if require_running:
                browser = self._browser
                if browser is None or not browser.alive:
                    raise AppError(
                        "browser_not_running",
                        "The browser is not running. Use POST /v1/browser/start or a browser command to start it.",
                        status_code=409,
                    )
                return browser
            try:
                return await self._ensure_browser_locked()
            except AppError:
                raise
            except Exception as exc:
                raise AppError(
                    "browser_start_failed",
                    f"The browser could not be started: {self._safe_error(exc)}",
                    status_code=502,
                ) from None
        except Exception:
            self._lock.release()
            raise

    async def _release(self) -> None:
        self._lock.release()

    async def run_command(self, command: BrowserCommand) -> BrowserOutcome:
        await self._lock.acquire()
        try:
            browser = await self._ensure_browser_locked()
            outcome = await browser.execute(command)
            if outcome.screenshot is not None:
                screenshot_id = "shot_" + secrets.token_urlsafe(12)
                folder = self.settings.data_dir / "browser-screenshots"
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"{screenshot_id}.png"
                await asyncio.to_thread(path.write_bytes, outcome.screenshot)
                outcome.result["screenshot_id"] = screenshot_id
                outcome.result["screenshot_url"] = f"/v1/browser/screenshots/{screenshot_id}"
            return outcome
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "browser_start_failed" if not self._browser else "command_failed",
                self._safe_error(exc),
                status_code=502 if not self._browser else 422,
            ) from None
        finally:
            self._lock.release()

    async def pages(self) -> tuple[int | None, list[PageInfo]]:
        browser = await self._locked_browser(require_running=True)
        try:
            return await browser.pages()
        finally:
            await self._release()

    async def page_content(self, page_id: int | None, max_chars: int | None) -> PageContent:
        browser = await self._locked_browser(require_running=True)
        try:
            return await browser.page_content(page_id, max_chars)
        finally:
            await self._release()

    async def screenshot(self, page_id: int | None, full_page: bool) -> tuple[bytes, PageInfo]:
        browser = await self._locked_browser(require_running=True)
        try:
            return await browser.take_screenshot(page_id, full_page)
        finally:
            await self._release()

    def screenshot_path(self, screenshot_id: str) -> Path:
        if not _SCREENSHOT_ID_RE.fullmatch(screenshot_id):
            raise not_found("Screenshot")
        path = self.settings.data_dir / "browser-screenshots" / f"{screenshot_id}.png"
        if not path.is_file():
            raise not_found("Screenshot")
        return path

    def _safe_error(self, exc: BaseException) -> str:
        text = str(exc) or type(exc).__name__
        for secret in (
            self.settings.api_token.get_secret_value(),
            self.settings.ai_api_key.get_secret_value(),
        ):
            if secret and len(secret) >= 6:
                text = text.replace(secret, "[redacted]")
        return text if len(text) <= 2_000 else text[:2_000] + "…"
