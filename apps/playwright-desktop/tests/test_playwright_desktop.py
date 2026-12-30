from __future__ import annotations

import asyncio
import base64
import contextlib
import http.server
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agent import AgentResult
from app.browser import BrowserService
from app.browsers import read_selected_engine
from app.config import Settings
from app.llm import extract_python_code
from app.main import create_app
from app.schemas import GotoCommand
from app.socks5 import handshake as socks5_handshake
from app.testlab import TestService

TOKEN = "test-token-" + "x" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "api_token": TOKEN,
        "ai_base_url": "https://api.deepseek.com/v1",
        "ai_api_key": "sk-test",
        "ai_model": "deepseek-flash",
        "data_dir": tmp_path / "data",
        "tests_dir": tmp_path / "tests",
        "browser_headless": True,
        "browser_autostart": False,
        "test_runner_user": "",
        "agent_max_steps": 5,
        "agent_timeout_seconds": 5,
        "vnc_auth_helper": "/bin/true",
        "vnc_auth_disabled_file": tmp_path / "vnc-auth-disabled",
    }
    values.update(overrides)
    return Settings(**values)


async def _wait_terminal(client: httpx.AsyncClient, path: str, statuses: set[str]) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        response = await client.get(path, headers=AUTH)
        response.raise_for_status()
        data = response.json()
        if data["status"] in statuses:
            return data
        await asyncio.sleep(0.2)
    raise AssertionError(f"{path} did not reach {statuses}: {data}")


async def _wait_watcher_status(
    client: httpx.AsyncClient,
    watcher_id: str,
    statuses: set[str],
    timeout: float = 20,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    data: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = await client.get(f"/v1/watchers/{watcher_id}", headers=AUTH)
        response.raise_for_status()
        data = response.json()
        if data["status"] in statuses:
            return data
        await asyncio.sleep(0.2)
    raise AssertionError(f"Watcher {watcher_id} did not reach {statuses}: {data}")


async def _wait_watch_events(
    client: httpx.AsyncClient,
    minimum: int,
    *,
    timeout: float = 20,
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    events: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        response = await client.get("/v1/watch-events?after=0&limit=100", headers=AUTH)
        response.raise_for_status()
        events = response.json()["events"]
        if len(events) >= minimum:
            return events
        await asyncio.sleep(0.2)
    raise AssertionError(f"Expected at least {minimum} watch event(s), got {events}")


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_for_cdp(port: int, *, timeout: float = 20) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/json/version"
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = exc
            await asyncio.sleep(0.2)
    raise AssertionError(f"CDP endpoint {url} did not become ready: {last_error}")


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    html = """<!doctype html>
<html><head><title>PW Test Page</title></head><body>
<h1>Playwright Test Page</h1>
<input id="name" aria-label="Your name" placeholder="name">
<button id="go" onclick="document.getElementById('out').textContent='Hello '+document.getElementById('name').value">Greet</button>
<div id="out">idle</div>
<a href="https://example.com/">Example</a>
</body></html>"""
    watch_price = "$19.99"
    watch_messages = 0

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/watch-state":
            body = json.dumps(
                {"price": type(self).watch_price, "messages": type(self).watch_messages}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/watch":
            messages = "".join(
                f'<li class="message">Message {index}</li>'
                for index in range(1, type(self).watch_messages + 1)
            )
            html = (
                "<!doctype html><html><head><title>Watch Page</title></head><body>"
                f'<div class="price">{type(self).watch_price}</div>'
                f'<ul class="messages">{messages}</ul>'
                "<script>"
                "setInterval(async () => {"
                "  const state = await (await fetch('/watch-state')).json();"
                "  document.querySelector('.price').textContent = state.price;"
                "  const list = document.querySelector('.messages');"
                "  list.innerHTML = '';"
                "  for (let i = 1; i <= state.messages; i += 1) {"
                "    const item = document.createElement('li');"
                "    item.className = 'message';"
                "    item.textContent = 'Message ' + i;"
                "    list.appendChild(item);"
                "  }"
                "}, 100);"
                "</script>"
                "</body></html>"
            )
        else:
            html = self.html
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@pytest.fixture(scope="module")
def site_url() -> str:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


def test_socks5_handshake_accepts_domain_target():
    class Writer:
        def __init__(self) -> None:
            self.data = bytearray()

        def write(self, data: bytes) -> None:
            self.data.extend(data)

        async def drain(self) -> None:
            return None

    async def scenario() -> None:
        reader = asyncio.StreamReader()
        host = "example.com"
        reader.feed_data(b"\x05\x01\x00")
        reader.feed_data(
            b"\x05\x01\x00\x03"
            + bytes([len(host)])
            + host.encode("ascii")
            + (443).to_bytes(2, "big")
        )
        reader.feed_eof()
        writer = Writer()
        target = await socks5_handshake(reader, writer)  # type: ignore[arg-type]
        assert target.host == host
        assert target.port == 443
        assert bytes(writer.data) == b"\x05\x00"

    asyncio.run(scenario())


def test_control_panel_login_settings_and_resizable_layout(tmp_path: Path):
    import uvicorn
    from playwright.async_api import async_playwright

    async def scenario() -> None:
        app_port = _free_tcp_port()
        settings = _settings(tmp_path, vnc_password="Abc123")
        app = create_app(settings)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=app_port,
                log_level="warning",
                access_log=False,
            )
        )
        server_task = asyncio.create_task(server.serve())
        base_url = f"http://127.0.0.1:{app_port}"
        try:
            async with httpx.AsyncClient(
                base_url=base_url, trust_env=False, timeout=10
            ) as client:
                for _ in range(100):
                    try:
                        health = await client.get("/healthz")
                        if health.status_code == 200:
                            break
                    except Exception:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("The test app server did not become ready.")

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    headless=True, args=["--no-sandbox"]
                )
                try:
                    page = await browser.new_page(viewport={"width": 1440, "height": 900})
                    await page.goto(base_url + "/", wait_until="load")
                    await page.wait_for_selector("#loginDialog[open]")
                    assert await page.evaluate(
                        "document.getElementById('loginCancel').hidden"
                    ) is True

                    await page.fill("#loginToken", "wrong-token")
                    await page.click("#loginSubmit")
                    await page.wait_for_function(
                        "document.getElementById('loginError').textContent.length > 0"
                    )
                    assert await page.evaluate(
                        "document.getElementById('loginDialog').open"
                    ) is True

                    await page.fill("#loginToken", TOKEN)
                    await page.click("#loginSubmit")
                    await page.wait_for_function(
                        "document.getElementById('loginDialog').open === false"
                    )
                    await page.wait_for_function(
                        "document.getElementById('desktopFrame').getAttribute('src') && "
                        "document.getElementById('desktopFrame').getAttribute('src').includes('password=Abc123')"
                    )
                    iframe_src = await page.get_attribute("#desktopFrame", "src")
                    assert iframe_src is not None
                    assert "autoconnect=true" in iframe_src
                    assert "password=Abc123" in iframe_src

                    widths = await page.evaluate(
                        """() => {
                            const desktop = document.getElementById('desktopPanel').getBoundingClientRect();
                            const chat = document.getElementById('chatCard').getBoundingClientRect();
                            return {desktop: desktop.width, chat: chat.width};
                        }"""
                    )
                    assert 2.7 <= widths["desktop"] / widths["chat"] <= 3.3, widths

                    await page.click("#openSettings")
                    await page.wait_for_selector("#settingsDialog[open]")
                    settings_text = await page.locator("#settingsDialog").inner_text()
                    assert "Persistent browser" in settings_text
                    assert "Browser connection" in settings_text
                    assert "AI Playwright test" not in settings_text
                    await page.click("#closeSettings")
                    await page.wait_for_function(
                        "document.getElementById('settingsDialog').open === false"
                    )

                    splitter = await page.locator("#splitter").bounding_box()
                    chat_before = await page.locator("#chatCard").bounding_box()
                    assert splitter is not None and chat_before is not None
                    await page.mouse.move(
                        splitter["x"] + splitter["width"] / 2,
                        splitter["y"] + splitter["height"] / 2,
                    )
                    await page.mouse.down()
                    await page.mouse.move(
                        splitter["x"] + splitter["width"] / 2 - 120,
                        splitter["y"] + splitter["height"] / 2,
                        steps=8,
                    )
                    await page.mouse.up()
                    await page.wait_for_timeout(150)
                    chat_after = await page.locator("#chatCard").bounding_box()
                    assert chat_after is not None
                    assert chat_after["width"] > chat_before["width"] + 50

                    await page.reload(wait_until="load")
                    await page.wait_for_function(
                        "document.getElementById('loginDialog').open === false"
                    )
                finally:
                    await browser.close()
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, timeout=20)
            except asyncio.TimeoutError:
                server_task.cancel()
                await asyncio.gather(server_task, return_exceptions=True)

    asyncio.run(scenario())


def test_extract_python_code():
    text = "Sure!\n```python\nfrom playwright.sync_api import Page\n\ndef test_ok(page: Page):\n    assert True\n```\n"
    code = extract_python_code(text)
    assert code.startswith("from playwright.sync_api")
    assert "def test_ok" in code
    assert "```" not in code


def test_control_panel_shows_chat_tabs_and_screenshot_icon():
    html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "app"
        / "static"
        / "index.html"
    ).read_text(encoding="utf-8")
    assert 'id="browserTabs"' in html
    assert 'id="newChat"' in html
    assert 'id="attachFiles"' in html
    assert "tab-shot" in html
    assert "Take screenshot of this tab" in html
    assert "/v1/browser/screenshot?full_page=false&page_id=" in html
    assert 'id="screenshotWrap"' in html
    assert 'id="loginDialog"' in html
    assert 'id="loginToken"' in html
    assert 'id="settingsDialog"' in html
    assert 'id="openSettings"' in html
    assert 'id="splitter"' in html
    assert 'id="desktopFrame"' in html
    assert "data.vnc_password" in html
    assert "password=" in html
    assert 'id="runTest"' not in html
    assert "AI Playwright test" not in html
    assert 'id="downloadScreenshot" class="screenshot-download"' in html
    assert 'aria-label="Download screenshot"' in html
    assert "downloadScreenshot" in html


def test_agent_instructions_expose_the_account_volume():
    from app.agent import API_INSTRUCTIONS, USER_FILES_ROOT

    assert USER_FILES_ROOT == "/mnt/user-volume"
    assert USER_FILES_ROOT in API_INSTRUCTIONS
    assert "upload_file" in API_INSTRUCTIONS
    assert "Connected browser" in API_INSTRUCTIONS
    assert "new-tab option" in API_INSTRUCTIONS
    assert "Do not substitute an HTTP" in API_INSTRUCTIONS
    assert "Every browser-use response must be a real tool call" in API_INSTRUCTIONS


def test_browser_use_agent_uses_active_browser_without_auto_navigation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import browser_use
    import app.agent as agent_module

    captured: dict[str, Any] = {}

    class FakeHistory:
        usage = None

        def number_of_steps(self) -> int:
            return 1

        def is_done(self) -> bool:
            return True

        def final_result(self) -> str:
            return "done"

        def errors(self) -> list[str]:
            return []

    class FakeAgent:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)
            self.agent_directory = tmp_path / "fake-agent"

        async def run(self, **_kwargs: Any) -> FakeHistory:
            return FakeHistory()

    class FakeBrowser:
        is_attached = True
        supports_browser_use = True
        session = object()

    monkeypatch.setattr(browser_use, "Agent", FakeAgent)
    monkeypatch.setattr(agent_module, "make_browser_use_llm", lambda _settings: None)
    monkeypatch.setattr(agent_module, "install_browser_use_scheme_guard", lambda: None)
    notes = tmp_path / "notes.txt"
    notes.write_text("secret attachment text", encoding="utf-8")
    image = tmp_path / "photo.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    attachments = [
        {
            "id": "att_notes_12345",
            "name": "notes.txt",
            "content_type": "text/plain",
            "size": notes.stat().st_size,
            "kind": "text",
            "path": str(notes),
        },
        {
            "id": "att_photo_12345",
            "name": "photo.png",
            "content_type": "image/png",
            "size": image.stat().st_size,
            "kind": "image",
            "width": 10,
            "height": 10,
            "path": str(image),
        },
    ]

    async def scenario() -> None:
        result = await agent_module.run_browser_task(
            _settings(tmp_path),
            FakeBrowser(),
            task_id="task-1",
            input_text="Open a new tab to https://example.com/.",
            previous=[],
            max_steps=2,
            timeout_seconds=5,
            attachments=attachments,
        )
        assert result.status == "completed"

    asyncio.run(scenario())
    assert captured["directly_open_url"] is False
    assert captured["flash_mode"] is True
    assert "Connected browser on their own computer" in captured["task"]
    assert "new-tab option" in captured["extend_system_message"]
    assert "secret attachment text" in captured["task"]
    assert "call read_file on every attached image" in captured["task"]
    assert set(captured["available_file_paths"]) == {str(notes), str(image)}


def test_select_visible_page_prefers_focused_tab(tmp_path: Path):
    from app.browser import BrowserService, PersistentBrowser
    from app.browsers import get_engine

    class FakePage:
        def __init__(self, state: dict[str, bool]) -> None:
            self.state = state

        async def evaluate(self, _script: str) -> dict[str, bool]:
            return self.state

    async def scenario() -> None:
        service = BrowserService(_settings(tmp_path))
        browser = PersistentBrowser(
            service.settings,
            service.runtime,
            get_engine("chromium"),
        )
        pages = {
            1: FakePage({"visible": False, "focused": False}),
            2: FakePage({"visible": True, "focused": False}),
            3: FakePage({"visible": True, "focused": True}),
        }
        browser._pages = pages  # type: ignore[assignment]
        browser._page_ids = {id(page): page_id for page_id, page in pages.items()}  # type: ignore[assignment]
        browser._active_page_id = 1
        browser._started = True

        def no_refresh() -> None:
            return None

        synced: list[int] = []

        async def fake_sync() -> None:
            synced.append(int(browser._active_page_id or 0))

        browser._refresh_pages = no_refresh  # type: ignore[method-assign]
        browser._sync_agent_focus = fake_sync  # type: ignore[method-assign]
        selected = await browser.select_visible_page()
        assert selected == 3
        assert browser._active_page_id == 3
        assert synced == [3]

    asyncio.run(scenario())


def _browser_use_output_format() -> type[Any]:
    from browser_use.agent.views import AgentOutput
    from browser_use.tools.service import Tools

    return AgentOutput.type_with_custom_actions_flash_mode(Tools().registry.create_action_model())


def test_browser_use_output_repair_handles_flattened_actions():
    from app.deepseek_llm import repair_agent_output

    output_format = _browser_use_output_format()

    # Already valid output is accepted unchanged.
    valid = {
        "memory": "switch to Upwork",
        "action": [{"switch": {"tab_id": "5298"}}],
    }
    repaired = repair_agent_output(valid, output_format)
    assert repaired.action[0].root.switch.tab_id == "5298"

    # A uniquely-shaped flattened action is wrapped instead of discarded.
    flattened = {"memory": "open the site", "url": "https://example.com/"}
    repaired = repair_agent_output(flattened, output_format)
    assert repaired.action[0].root.navigate.url == "https://example.com/"
    assert repaired.memory == "open the site"

    # A full flattened parameter object is also unambiguous and should not be
    # thrown away just because it has several keys.
    search_page = {
        "memory": "find the heading",
        "pattern": "Example Domain",
        "regex": False,
        "case_sensitive": True,
        "context_chars": 100,
        "css_scope": "h1",
        "max_results": 10,
    }
    repaired = repair_agent_output(search_page, output_format)
    assert repaired.action[0].root.search_page.pattern == "Example Domain"

    # Missing flash-mode labels are filled, while a valid action is preserved.
    missing_memory = {"action": [{"switch": {"tab_id": "5298"}}]}
    repaired = repair_agent_output(missing_memory, output_format)
    assert repaired.memory is None
    assert repaired.action[0].root.switch.tab_id == "5298"

    # tab_id could mean switch or close. When the action name is missing, prefer
    # switching; never close a user's tab by guessing.
    repaired = repair_agent_output({"memory": "tab", "tab_id": "5298"}, output_format)
    assert repaired.action[0].root.switch.tab_id == "5298"

    # Other ambiguous flattened forms get their safe browser-use action.
    repaired = repair_agent_output({"file_name": "notes.txt"}, output_format)
    assert repaired.action[0].root.read_file.file_name == "notes.txt"
    repaired = repair_agent_output({"index": 7}, output_format)
    assert repaired.action[0].root.click.index == 7
    repaired = repair_agent_output({"query": "example"}, output_format)
    assert repaired.action[0].root.search.query == "example"

    # browser-use removes screenshot when vision is disabled; the remaining
    # file_name candidates must still resolve to the read-only action.
    from browser_use.agent.views import AgentOutput
    from browser_use.tools.service import Tools

    no_screenshot = AgentOutput.type_with_custom_actions_flash_mode(
        Tools(exclude_actions=["screenshot"]).registry.create_action_model()
    )
    repaired = repair_agent_output({"file_name": "notes.txt"}, no_screenshot)
    assert repaired.action[0].root.read_file.file_name == "notes.txt"

    # Parameters that do not fit one action are never guessed.
    with pytest.raises(ValueError):
        repair_agent_output({"tab_id": "5298", "url": "https://example.com/"}, output_format)


def test_deepseek_adapter_retries_malformed_tool_call_with_a_correction(
    tmp_path: Path,
):
    from types import SimpleNamespace

    from browser_use.llm.messages import SystemMessage, UserMessage

    from app.deepseek_llm import RepairingChatDeepSeek

    output_format = _browser_use_output_format()
    requests: list[dict[str, Any]] = []

    async def create(**kwargs: Any) -> Any:
        requests.append(kwargs)
        if len(requests) == 1:
            arguments = '{"memory": "switch", "tab_id": "5298", "index": 1}'
        elif len(requests) == 2:
            arguments = '{"memory": "switch", "action": [{"switch": {"tab_id": "5298"}}]}'
        else:
            arguments = '{"memory": "switch", "action": [{"switch": {"tab_id": "5298"}}]}'
        message = SimpleNamespace(
            content=None,
            tool_calls=[
                SimpleNamespace(
                    function=SimpleNamespace(name="AgentOutput", arguments=arguments)
                )
            ],
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=None,
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    model = RepairingChatDeepSeek(model="deepseek-flash", api_key="sk-test")
    model._client = lambda: client  # type: ignore[method-assign]

    result = asyncio.run(
        model.ainvoke(
            [SystemMessage(content="system"), UserMessage(content="switch to Upwork")],
            output_format=output_format,
        )
    )

    assert len(requests) == 2
    assert result.completion.action[0].root.switch.tab_id == "5298"
    correction = requests[1]["messages"][-1]
    assert correction["role"] == "user"
    assert "tab_id" in correction["content"]
    assert '"action"' in correction["content"]


def test_extract_python_code_strips_deepseek_dsml():
    text = (
        "```python\n"
        "from playwright.sync_api import Page\n\n"
        "def test_ok(page: Page):\n"
        "    assert page is not None\n"
        "</｜｜DSML｜｜ parameter>\n"
        "```"
    )
    code = extract_python_code(text)
    assert code.startswith("from playwright.sync_api")
    assert "DSML" not in code
    assert "｜" not in code


def test_database_uses_rollback_journal_for_shared_volumes(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            async with app.state.database.engine.connect() as connection:
                result = await connection.exec_driver_sql("PRAGMA journal_mode")
                assert result.scalar() == "delete"

    asyncio.run(scenario())


def test_legacy_wal_database_is_migrated_without_losing_data(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    database_path = data_dir / "app.sqlite3"
    connection = sqlite3.connect(database_path)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        connection.execute("CREATE TABLE marker (id INTEGER)")
        connection.execute("INSERT INTO marker VALUES (1)")
        connection.commit()
    finally:
        connection.close()

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            async with app.state.database.engine.connect() as connection:
                result = await connection.exec_driver_sql("PRAGMA journal_mode")
                assert result.scalar() == "delete"
                rows = await connection.exec_driver_sql("SELECT count(*) FROM marker")
                assert rows.scalar() == 1

    asyncio.run(scenario())


def test_public_surface_and_auth(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            async with app.state.database.engine.connect() as connection:
                event_schema = (
                    await connection.exec_driver_sql(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name='watcher_events'"
                    )
                ).scalar()
                assert "AUTOINCREMENT" in str(event_schema).upper()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                assert (await client.get("/healthz")).json()["status"] == "ok"
                landing = await client.get("/")
                assert landing.status_code == 200
                assert "Playwright" in landing.text
                assert "Browser chat" in landing.text
                assert "New chat" in landing.text
                assert "Attach files" in landing.text
                assert 'id="browserTabs"' in landing.text
                guide = await client.get("/llms.txt")
                assert guide.status_code == 200
                assert "/v1/browser/commands" in guide.text
                unauthorized = await client.get("/v1/browser")
                assert unauthorized.status_code == 401
                assert unauthorized.json()["error"]["code"] == "unauthorized"
                authorized = await client.get("/v1/browser", headers=AUTH)
                assert authorized.status_code == 200
                assert authorized.json()["browser_running"] is False
                bad = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={"input": "test", "max_steps": 100},
                )
                assert bad.status_code == 422
                assert bad.json()["error"]["code"] == "max_steps_exceeded"
                bad_url = await client.post(
                    "/v1/tests",
                    headers=AUTH,
                    json={"url": "file:///etc/passwd", "goal": "read it"},
                )
                assert bad_url.status_code == 422
                bad_browser = await client.post(
                    "/v1/tests",
                    headers=AUTH,
                    json={"url": "https://example.com/", "goal": "test it", "browser": "netscape"},
                )
                assert bad_browser.status_code == 422

    asyncio.run(scenario())


def test_browser_engine_selection(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                status = await client.get("/v1/browser", headers=AUTH)
                data = status.json()
                available = {engine["id"]: engine["available"] for engine in data["engines"]}
                expected_engine = "chrome" if available.get("chrome") else "chromium"
                assert data["engine"] == expected_engine
                assert {"chromium", "chrome", "msedge", "firefox", "webkit"} <= {
                    engine["id"] for engine in data["engines"]
                }

                invalid = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "netscape"},
                )
                assert invalid.status_code == 422

                external = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "external"},
                )
                assert external.status_code == 409
                assert external.json()["error"]["code"] == "browser_external_unavailable"

                selected = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "chromium"},
                )
                assert selected.status_code == 200, selected.text
                assert selected.json()["engine"] == "chromium"

    asyncio.run(scenario())


def test_managed_browser_launches_as_normal_chrome(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            browser_service = app.state.browser
            await browser_service.start_browser()
            browser = browser_service._browser
            assert browser is not None
            process = browser._managed_process
            assert process is not None
            args = [str(arg) for arg in process.args]
            debug_ports = [
                arg for arg in args if arg.startswith("--remote-debugging-port=")
            ]
            assert len(debug_ports) == 1
            assert debug_ports[0] != "--remote-debugging-port=0"
            assert "--enable-automation" not in args
            assert f"--user-data-dir={browser._profile_dir()}" in args
            page = await browser.agent_page()
            assert await page.evaluate("navigator.webdriver") is False
            assert browser._cdp_url is not None
            await browser_service.stop()
            assert process.poll() is not None

    asyncio.run(scenario())


def test_default_engine_preserves_an_existing_chromium_profile(tmp_path: Path):
    settings = _settings(tmp_path)
    assert read_selected_engine(settings) == "chrome"
    chromium_profile = settings.data_dir / "browser-use-user-data-dir-profile"
    chromium_profile.mkdir(parents=True)
    assert read_selected_engine(settings) == "chromium"
    chrome_profile = settings.data_dir / "browser-use-user-data-dir-profile-chrome"
    chrome_profile.mkdir()
    assert read_selected_engine(settings) == "chrome"
    (settings.data_dir / "browser-engine.txt").write_text("webkit\n", encoding="utf-8")
    assert read_selected_engine(settings) == "webkit"


def test_managed_browser_persists_login_cookies(tmp_path: Path, site_url: str):
    async def scenario() -> None:
        settings = _settings(tmp_path)
        first = BrowserService(settings)
        try:
            await first.start()
            await first.start_browser()
            browser = first._browser
            assert browser is not None
            await first.run_command(
                GotoCommand(command="goto", url=site_url, wait_until="domcontentloaded")
            )
            page = await browser.agent_page()
            await page.context.add_cookies(
                [
                    {
                        "name": "login_probe",
                        "value": "kept",
                        "url": site_url,
                        "expires": 4102444800,
                    }
                ]
            )
        finally:
            await first.stop()

        second = BrowserService(settings)
        try:
            await second.start()
            await second.start_browser()
            browser = second._browser
            assert browser is not None
            await second.run_command(
                GotoCommand(command="goto", url=site_url, wait_until="domcontentloaded")
            )
            page = await browser.agent_page()
            cookies = await page.context.cookies([site_url])
            assert any(
                cookie["name"] == "login_probe" and cookie["value"] == "kept"
                for cookie in cookies
            )
        finally:
            await second.stop()

    asyncio.run(scenario())


def test_browser_connection_configuration_and_redaction(tmp_path: Path):
    fake_key = (
        "-----BEGIN OPENSSH PRIVATE KEY-----\n"
        "not-a-real-key-but-the-app-only-checks-the-block\n"
        "-----END OPENSSH PRIVATE KEY-----\n"
    )
    known_hosts = "my-laptop.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest\n"

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                initial = await client.get("/v1/browser/connection", headers=AUTH)
                assert initial.status_code == 200, initial.text
                assert initial.json()["mode"] == "managed"
                assert initial.json()["external"] is False
                assert initial.json()["ssh_tunnel"] is None

                bad_url = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={"mode": "external", "cdp_url": "file:///etc/passwd"},
                )
                assert bad_url.status_code == 422
                assert bad_url.json()["error"]["code"] == "invalid_cdp_url"

                missing_target = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={"mode": "external", "cdp_url": ""},
                )
                assert missing_target.status_code == 422
                assert missing_target.json()["error"]["code"] == "invalid_browser_connection"

                ssh_without_key = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={
                        "mode": "external",
                        "ssh_tunnel": {
                            "host": "my-laptop.example.com",
                            "username": "me",
                            "local_port": 9222,
                        },
                    },
                )
                assert ssh_without_key.status_code == 422
                assert ssh_without_key.json()["error"]["code"] == "ssh_key_required"

                direct = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={"mode": "external", "cdp_url": "http://10.8.0.5:9222"},
                )
                assert direct.status_code == 200, direct.text
                assert direct.json()["effective_cdp_url"] == "http://10.8.0.5:9222"
                assert direct.json()["ssh_tunnel"] is None
                assert (
                    await client.put(
                        "/v1/browser/connection",
                        headers=AUTH,
                        json={"mode": "managed", "ssh_tunnel": {"host": "x", "username": "u"}},
                    )
                ).status_code == 422

                configured = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={
                        "mode": "external",
                        "cdp_url": "",
                        "ssh_tunnel": {
                            "host": "my-laptop.example.com",
                            "port": 2222,
                            "username": "me",
                            "private_key": fake_key,
                            "known_hosts": known_hosts,
                            "local_port": 9333,
                            "remote_host": "127.0.0.1",
                            "remote_port": 9222,
                        },
                    },
                )
                assert configured.status_code == 200, configured.text
                tunnel = configured.json()["ssh_tunnel"]
                assert configured.json()["mode"] == "external"
                assert configured.json()["effective_cdp_url"] == "http://127.0.0.1:9333"
                assert tunnel["configured"] is True
                assert tunnel["running"] is False
                assert tunnel["has_private_key"] is True
                assert tunnel["host_key_verification"] == "pinned"
                assert "PRIVATE KEY" not in configured.text
                assert "AAAAC3NzaC1lZDI1NTE5" not in configured.text

                key_file = tmp_path / "data" / "browser-tunnel" / "ssh_key"
                saved_config = tmp_path / "data" / "browser-connection.json"
                assert key_file.stat().st_mode & 0o777 == 0o600
                assert "PRIVATE KEY" not in saved_config.read_text(encoding="utf-8")

                # Editing host/port keeps the write-only key when no replacement is sent.
                updated = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={
                        "mode": "external",
                        "ssh_tunnel": {
                            "host": "my-laptop.example.com",
                            "port": 22,
                            "username": "me",
                            "local_port": 9333,
                        },
                    },
                )
                assert updated.status_code == 200, updated.text
                assert updated.json()["ssh_tunnel"]["has_private_key"] is True

                browser = await client.get("/v1/browser", headers=AUTH)
                assert browser.status_code == 200, browser.text
                assert browser.json()["engine"] == "external"
                assert browser.json()["connection"]["external"] is True
                assert "external" in {row["id"] for row in browser.json()["engines"]}

                external_engine = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "external"},
                )
                assert external_engine.status_code == 409
                assert external_engine.json()["error"]["code"] == "browser_already_connected"

                # Selecting a managed browser profile is an explicit exit from
                # the attached connection, and removing it removes its key.
                switched = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "chromium"},
                )
                assert switched.status_code == 200, switched.text
                assert switched.json()["engine"] == "chromium"
                assert switched.json()["connection"]["mode"] == "managed"
                assert switched.json()["connection"]["ssh_tunnel"] is None
                assert not key_file.exists()

    asyncio.run(scenario())


def test_browser_cdp_url_environment_default(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(
            _settings(tmp_path, browser_cdp_url="http://10.8.0.5:9222")
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                connection = await client.get("/v1/browser/connection", headers=AUTH)
                assert connection.status_code == 200, connection.text
                assert connection.json()["mode"] == "external"
                assert connection.json()["cdp_url"] == "http://10.8.0.5:9222"
                assert connection.json()["effective_cdp_url"] == "http://10.8.0.5:9222"

    asyncio.run(scenario())


def test_connector_guide_and_scripts(tmp_path: Path):
    guide_password = "guide-password-123"
    connector_token = "connector-token-" + "z" * 24

    async def scenario() -> None:
        settings = _settings(
            tmp_path,
            connect_token=connector_token,
            connect_password=guide_password,
            vnc_password="Abc123",
        )
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                anonymous = await client.get("/connect")
                assert anonymous.status_code == 401
                assert "Basic realm=" in anonymous.headers["www-authenticate"]

                wrong = await client.get(
                    "/connect",
                    headers={
                        "Authorization": "Basic "
                        + base64.b64encode(b"connect:wrong-password").decode()
                    },
                )
                assert wrong.status_code == 401

                authorized = await client.get(
                    "/connect",
                    headers={
                        "Authorization": "Basic "
                        + base64.b64encode(f"connect:{guide_password}".encode()).decode()
                    },
                )
                assert authorized.status_code == 200, authorized.text
                page = authorized.text
                assert TOKEN in page
                assert connector_token in page
                assert "Abc123" in page
                assert "/scripts/connect.sh" in page
                assert "/scripts/connect.ps1" in page
                assert guide_password in page
                assert "Use this computer as the network proxy" in page
                assert "mode=proxy" in page
                assert "SOCKS5" in page

                shell = await client.get("/scripts/connect.sh")
                assert shell.status_code == 200
                assert "__APP_URL__" not in shell.text
                assert "__MODE__" not in shell.text
                assert "http://test" in shell.text
                assert "/scripts/connect.py" in shell.text
                assert "MODE=browser" in shell.text

                proxy_shell = await client.get("/scripts/connect.sh?mode=proxy")
                assert proxy_shell.status_code == 200
                assert "MODE=proxy" in proxy_shell.text
                assert '--mode "$MODE"' in proxy_shell.text
                invalid_shell = await client.get("/scripts/connect.sh?mode=netscape")
                assert invalid_shell.status_code == 400

                powershell = await client.get("/scripts/connect.ps1")
                assert powershell.status_code == 200
                assert "__APP_URL__" not in powershell.text
                assert "__MODE__" not in powershell.text
                assert "$AppUrl = 'http://test'" in powershell.text
                assert '$Mode = "browser"' in powershell.text

                proxy_powershell = await client.get("/scripts/connect.ps1?mode=proxy")
                assert proxy_powershell.status_code == 200
                assert '$Mode = "proxy"' in proxy_powershell.text
                assert "--mode $Mode" in proxy_powershell.text

                python_client = await client.get("/scripts/connect.py")
                assert python_client.status_code == 200
                assert "class WebSocket" in python_client.text
                assert "/v1/connect/control" in python_client.text

    asyncio.run(scenario())


def test_reverse_connector_attaches_local_browser(tmp_path: Path, site_url: str):
    import uvicorn

    connector_token = "connector-token-" + "q" * 24

    async def scenario() -> None:
        app_port = _free_tcp_port()
        bridge_port = _free_tcp_port()
        chrome_port = _free_tcp_port()
        settings = _settings(
            tmp_path,
            connect_token=connector_token,
            connect_password="guide-password-123",
            connect_port=bridge_port,
            browser_headless=True,
        )
        app = create_app(settings)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=app_port,
                log_level="warning",
                access_log=False,
            )
        )
        server_task = asyncio.create_task(server.serve())
        chrome: subprocess.Popen[bytes] | None = None
        connector: subprocess.Popen[bytes] | None = None
        log_path = tmp_path / "connector.log"
        base_url = f"http://127.0.0.1:{app_port}"
        try:
            async with httpx.AsyncClient(
                base_url=base_url, trust_env=False, timeout=10
            ) as client:
                for _ in range(100):
                    try:
                        health = await client.get("/healthz")
                        if health.status_code == 200:
                            break
                    except Exception:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("The test app server did not become ready.")

                executable = app.state.browser.runtime.executable_path
                chrome = subprocess.Popen(
                    [
                        str(executable),
                        "--headless=new",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--no-first-run",
                        "--no-default-browser-check",
                        f"--remote-debugging-port={chrome_port}",
                        f"--user-data-dir={tmp_path / 'connector-profile'}",
                        "about:blank",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                await _wait_for_cdp(chrome_port)

                script = (
                    Path(__file__).resolve().parents[1]
                    / "src"
                    / "app"
                    / "static"
                    / "scripts"
                    / "connect.py"
                )
                env = os.environ.copy()
                env["PW_CONNECT_TOKEN"] = connector_token
                env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
                with log_path.open("wb") as log:
                    connector = subprocess.Popen(
                        [
                            sys.executable,
                            str(script),
                            "--app-url",
                            base_url,
                            "--browser-port",
                            str(chrome_port),
                            "--no-browser",
                        ],
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )

                deadline = time.monotonic() + 40
                status: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    response = await client.get("/v1/browser", headers=AUTH)
                    assert response.status_code == 200, response.text
                    status = response.json()
                    connection = status.get("connection") or {}
                    if (
                        status.get("browser_running") is True
                        and connection.get("mode") == "external"
                        and connection.get("cdp_url")
                        == f"http://127.0.0.1:{bridge_port}"
                    ):
                        break
                    if connector.poll() is not None:
                        break
                    await asyncio.sleep(0.2)
                else:
                    status = {}
                if not (
                    status.get("browser_running") is True
                    and (status.get("connection") or {}).get("mode") == "external"
                ):
                    output = log_path.read_text(encoding="utf-8", errors="replace")
                    raise AssertionError(
                        "The connector did not attach the local browser.\n"
                        f"status={status!r}\nconnector output:\n{output[-4000:]}"
                    )
                connector_status = (status.get("connection") or {}).get("connector") or {}
                assert connector_status.get("control_connected") is True
                assert connector_status.get("port") == bridge_port

                goto = await client.post(
                    "/v1/browser/commands",
                    headers=AUTH,
                    json={"command": "goto", "url": site_url, "wait_until": "load"},
                )
                assert goto.status_code == 200, goto.text
                assert goto.json()["page"]["title"] == "PW Test Page"

                content = await client.post(
                    "/v1/browser/commands",
                    headers=AUTH,
                    json={"command": "read_page"},
                )
                assert content.status_code == 200, content.text
                assert "Playwright Test Page" in content.json()["result"]["text"]
        finally:
            for child in (connector, chrome):
                if child is None or child.poll() is not None:
                    continue
                try:
                    os.killpg(os.getpgid(child.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(child.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait(timeout=5)
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, timeout=20)
            except asyncio.TimeoutError:
                server_task.cancel()
                await asyncio.gather(server_task, return_exceptions=True)

    asyncio.run(scenario())


def test_proxy_connector_retries_while_browser_is_starting(tmp_path: Path):
    from app.connector import ConnectorService
    from app.errors import conflict

    class FakeBrowser:
        def __init__(self) -> None:
            self.active_agent_tasks: set[str] = set()
            self.calls = 0
            self.urls: list[str] = []

        async def activate_proxy(self, url: str) -> dict[str, Any]:
            self.calls += 1
            self.urls.append(url)
            if self.calls < 3:
                raise conflict("task_busy", "The browser is in use.")
            return {}

    class FakeControl:
        def __init__(self) -> None:
            self.messages: list[str] = []

        async def send_text(self, text: str) -> None:
            self.messages.append(text)

    async def scenario() -> None:
        settings = _settings(tmp_path)
        browser = FakeBrowser()
        service = ConnectorService(settings, browser)
        control = FakeControl()
        service._control = control  # type: ignore[assignment]
        await service._activate_proxy_connector()
        assert browser.calls == 3
        assert browser.urls[-1] == f"socks5://127.0.0.1:{settings.connect_proxy_port}"
        assert service._error == ""
        assert any("SOCKS5" in message for message in control.messages)

    asyncio.run(scenario())


def test_reverse_connector_proxy_mode_routes_traffic(tmp_path: Path, site_url: str):
    import uvicorn

    connector_token = "connector-token-" + "r" * 24

    async def scenario() -> None:
        app_port = _free_tcp_port()
        bridge_port = _free_tcp_port()
        proxy_port = _free_tcp_port()
        settings = _settings(
            tmp_path,
            connect_token=connector_token,
            connect_password="guide-password-123",
            connect_port=bridge_port,
            connect_proxy_port=proxy_port,
            browser_headless=True,
        )
        app = create_app(settings)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=app_port,
                log_level="warning",
                access_log=False,
            )
        )
        server_task = asyncio.create_task(server.serve())
        connector: subprocess.Popen[bytes] | None = None
        log_path = tmp_path / "proxy-connector.log"
        base_url = f"http://127.0.0.1:{app_port}"
        try:
            async with httpx.AsyncClient(
                base_url=base_url, trust_env=False, timeout=10
            ) as client:
                for _ in range(100):
                    try:
                        health = await client.get("/healthz")
                        if health.status_code == 200:
                            break
                    except Exception:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("The test app server did not become ready.")

                # Begin in external-browser mode, like a deployment that was
                # using its computer's browser before switching it to a proxy.
                external = await client.put(
                    "/v1/browser/connection",
                    headers=AUTH,
                    json={"mode": "external", "cdp_url": "http://127.0.0.1:9"},
                )
                assert external.status_code == 200, external.text

                script = (
                    Path(__file__).resolve().parents[1]
                    / "src"
                    / "app"
                    / "static"
                    / "scripts"
                    / "connect.py"
                )
                env = os.environ.copy()
                env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
                with log_path.open("wb") as log:
                    connector = subprocess.Popen(
                        [
                            sys.executable,
                            str(script),
                            "--app-url",
                            base_url,
                            "--token",
                            connector_token,
                            "--mode",
                            "proxy",
                        ],
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )

                deadline = time.monotonic() + 60
                status: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    response = await client.get("/v1/browser", headers=AUTH)
                    assert response.status_code == 200, response.text
                    status = response.json()
                    connection = status.get("connection") or {}
                    connector_status = connection.get("connector") or {}
                    if (
                        status.get("browser_running") is True
                        and connection.get("mode") == "managed"
                        and connector_status.get("control_connected") is True
                        and connector_status.get("mode") == "proxy"
                        and connector_status.get("proxy_running") is True
                    ):
                        break
                    if connector.poll() is not None:
                        break
                    await asyncio.sleep(0.2)
                else:
                    status = {}
                if not (status.get("browser_running") is True):
                    output = log_path.read_text(encoding="utf-8", errors="replace")
                    raise AssertionError(
                        "The proxy connector did not start the managed browser.\n"
                        f"status={status!r}\nconnector output:\n{output[-4000:]}"
                    )
                connector_status = (status.get("connection") or {}).get("connector") or {}
                assert connector_status.get("proxy_port") == proxy_port
                browser = app.state.browser._browser
                assert browser is not None
                launch_args = [str(arg) for arg in browser._managed_process.args]
                assert f"--proxy-server=socks5://127.0.0.1:{proxy_port}" in launch_args
                assert "--proxy-bypass-list=<-loopback>" in launch_args
                assert "--disable-quic" in launch_args

                goto = await client.post(
                    "/v1/browser/commands",
                    headers=AUTH,
                    json={"command": "goto", "url": site_url, "wait_until": "load"},
                )
                assert goto.status_code == 200, goto.text
                assert goto.json()["page"]["title"] == "PW Test Page"

                parsed = urlsplit(site_url)
                target_host = parsed.hostname or "127.0.0.1"
                target_port = parsed.port or 80
                reader, writer = await asyncio.open_connection("127.0.0.1", proxy_port)
                try:
                    writer.write(b"\x05\x01\x00")
                    await writer.drain()
                    assert await reader.readexactly(2) == b"\x05\x00"
                    host_bytes = target_host.encode("ascii")
                    writer.write(
                        b"\x05\x01\x00\x03"
                        + bytes([len(host_bytes)])
                        + host_bytes
                        + target_port.to_bytes(2, "big")
                    )
                    await writer.drain()
                    reply = await asyncio.wait_for(reader.readexactly(10), timeout=10)
                    assert reply[0:2] == b"\x05\x00", reply
                    writer.write(
                        b"GET / HTTP/1.1\r\nHost: "
                        + host_bytes
                        + b"\r\nConnection: close\r\n\r\n"
                    )
                    await writer.drain()
                    chunks: list[bytes] = []
                    while True:
                        chunk = await asyncio.wait_for(reader.read(65_536), timeout=10)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    assert b"Playwright Test Page" in b"".join(chunks)
                finally:
                    writer.close()
                    with contextlib.suppress(Exception):
                        await writer.wait_closed()
        finally:
            if connector is not None and connector.poll() is None:
                try:
                    os.killpg(os.getpgid(connector.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    connector.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(connector.pid), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    connector.wait(timeout=5)
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, timeout=30)
            except asyncio.TimeoutError:
                server_task.cancel()
                await asyncio.gather(server_task, return_exceptions=True)

    asyncio.run(scenario())


def test_public_url_is_used_in_connector_scripts(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(
            _settings(tmp_path, public_url="https://connect.example.com/app/")
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                shell = await client.get("/scripts/connect.sh")
                assert shell.status_code == 200
                assert "APP_URL=https://connect.example.com/app" in shell.text
                powershell = await client.get("/scripts/connect.ps1")
                assert powershell.status_code == 200
                assert "$AppUrl = 'https://connect.example.com/app'" in powershell.text

    asyncio.run(scenario())


def test_runtime_ai_settings_persist_and_keep_the_key_write_only(tmp_path: Path):
    async def scenario() -> None:
        settings = _settings(
            tmp_path,
            ai_base_url="https://api.deepseek.com/v1",
            ai_api_key="sk-environment-secret",
            ai_model="deepseek-flash",
        )
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                initial = await client.get("/v1/ai", headers=AUTH)
                assert initial.status_code == 200, initial.text
                assert initial.json() == {
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-flash",
                    "api_key_configured": True,
                    "source": "environment",
                }
                assert "sk-environment-secret" not in initial.text

                invalid_url = await client.put(
                    "/v1/ai",
                    headers=AUTH,
                    json={
                        "base_url": "file:///etc/passwd",
                        "model": "deepseek-flash",
                    },
                )
                assert invalid_url.status_code == 422
                assert invalid_url.json()["error"]["code"] == "invalid_ai_settings"

                updated = await client.put(
                    "/v1/ai",
                    headers=AUTH,
                    json={
                        "base_url": "https://gateway.example.com/v1/",
                        "model": "codx-junior-chat",
                        "api_key": "sk-saved-secret",
                    },
                )
                assert updated.status_code == 200, updated.text
                assert updated.json() == {
                    "base_url": "https://gateway.example.com/v1",
                    "model": "codx-junior-chat",
                    "api_key_configured": True,
                    "source": "saved",
                }
                assert "sk-saved-secret" not in updated.text
                assert settings.ai_base_url == "https://gateway.example.com/v1"
                assert settings.ai_model == "codx-junior-chat"
                assert settings.ai_api_key.get_secret_value() == "sk-saved-secret"

                saved_file = tmp_path / "data" / "ai-settings.json"
                assert saved_file.stat().st_mode & 0o777 == 0o600
                assert "sk-saved-secret" in saved_file.read_text(encoding="utf-8")

                keep_key = await client.put(
                    "/v1/ai",
                    headers=AUTH,
                    json={
                        "base_url": "https://gateway.example.com/v1",
                        "model": "deepseek-new",
                    },
                )
                assert keep_key.status_code == 200, keep_key.text
                assert settings.ai_api_key.get_secret_value() == "sk-saved-secret"
                assert settings.ai_model == "deepseek-new"

        # A new instance with the same data directory applies the saved override.
        restarted_settings = _settings(
            tmp_path,
            ai_base_url="https://api.deepseek.com/v1",
            ai_api_key="sk-environment-secret",
            ai_model="deepseek-flash",
        )
        restarted = create_app(restarted_settings)
        assert restarted.state.settings.ai_base_url == "https://gateway.example.com/v1"
        assert restarted.state.settings.ai_model == "deepseek-new"
        assert restarted.state.settings.ai_api_key.get_secret_value() == "sk-saved-secret"

    asyncio.run(scenario())


def test_control_panel_exposes_ai_settings():
    html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "app"
        / "static"
        / "index.html"
    ).read_text(encoding="utf-8")
    assert "AI settings" in html
    assert 'id="aiBaseUrl"' in html
    assert 'id="aiModel"' in html
    assert 'id="aiApiKey"' in html
    assert 'id="saveAi"' in html
    assert 'id="toggleAiKey"' in html


def test_control_panel_does_not_submit_external_as_an_engine():
    html = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "app"
        / "static"
        / "index.html"
    ).read_text(encoding="utf-8")
    assert 'select.value === "external"' in html
    assert 'applyBrowserEngine").disabled = select.disabled || select.value === "external"' in html


def test_ssh_tunnel_command_uses_pinned_host_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.connection as connection

    fake_key = "-----BEGIN OPENSSH PRIVATE KEY-----\nfake\n-----END OPENSSH PRIVATE KEY-----\n"
    settings = _settings(tmp_path)
    ssh = connection.SshTunnelConfig(
        host="my-laptop.example.com",
        username="me",
        port=2222,
        local_port=9333,
        remote_host="127.0.0.1",
        remote_port=9222,
    )
    connection.save_browser_connection(
        settings,
        connection.BrowserConnection(mode="external", ssh=ssh),
        private_key=fake_key,
    )
    original_which = shutil.which
    monkeypatch.setattr(
        connection.shutil,
        "which",
        lambda name: "/usr/bin/ssh" if name == "ssh" else original_which(name),
    )

    command = connection.ssh_tunnel_command(settings, ssh)
    assert command[0] == "/usr/bin/ssh"
    assert "BatchMode=yes" in command
    assert "ExitOnForwardFailure=yes" in command
    assert "StrictHostKeyChecking=accept-new" in command
    assert "127.0.0.1:9333:127.0.0.1:9222" in command
    assert "-p" in command and command[command.index("-p") + 1] == "2222"
    assert command[-1] == "me@my-laptop.example.com"
    assert fake_key not in " ".join(command)

    known_hosts = "my-laptop.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest\n"
    connection.save_browser_connection(
        settings,
        connection.BrowserConnection(mode="external", ssh=ssh),
        known_hosts=known_hosts,
    )
    pinned = connection.ssh_tunnel_command(settings, ssh)
    assert "StrictHostKeyChecking=yes" in pinned
    assert f"UserKnownHostsFile={tmp_path / 'data' / 'browser-tunnel' / 'known_hosts'}" in pinned

    connection.save_browser_connection(
        settings,
        connection.BrowserConnection(mode="external", ssh=ssh),
        known_hosts="",
    )
    assert "StrictHostKeyChecking=accept-new" in connection.ssh_tunnel_command(settings, ssh)


def test_ssh_tunnel_process_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.connection as connection

    local_port = _free_tcp_port()
    stub = tmp_path / "fake-ssh"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import socket, sys, time\n"
        "args = sys.argv[1:]\n"
        "target = args[args.index('-L') + 1]\n"
        "port = int(target.split(':')[1])\n"
        "server = socket.socket()\n"
        "server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "server.bind(('127.0.0.1', port))\n"
        "server.listen()\n"
        "while True:\n"
        "    try:\n"
        "        client, _ = server.accept()\n"
        "        client.close()\n"
        "    except Exception:\n"
        "        time.sleep(0.05)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    original_which = shutil.which
    monkeypatch.setattr(
        connection.shutil,
        "which",
        lambda name: str(stub) if name == "ssh" else original_which(name),
    )

    fake_key = "-----BEGIN OPENSSH PRIVATE KEY-----\nfake\n-----END OPENSSH PRIVATE KEY-----\n"
    settings = _settings(tmp_path)
    ssh = connection.SshTunnelConfig(
        host="my-laptop.example.com",
        username="me",
        local_port=local_port,
    )
    connection.save_browser_connection(
        settings,
        connection.BrowserConnection(mode="external", ssh=ssh),
        private_key=fake_key,
    )

    async def scenario() -> None:
        tunnel = connection.SshTunnel(settings, ssh)
        try:
            await tunnel.start(timeout_seconds=5)
            assert tunnel.alive
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", local_port),
                timeout=2,
            )
            reader.feed_eof()
            writer.close()
            await writer.wait_closed()
            await tunnel.stop()
            assert not tunnel.alive
        finally:
            await tunnel.stop()

    asyncio.run(scenario())


def test_external_browser_attaches_over_cdp_and_survives_disconnect(
    tmp_path: Path, site_url: str
):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        process: subprocess.Popen[bytes] | None = None
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                executable = app.state.browser.runtime.executable_path
                port = _free_tcp_port()
                try:
                    process = subprocess.Popen(
                        [
                            str(executable),
                            "--headless=new",
                            "--no-sandbox",
                            "--disable-dev-shm-usage",
                            "--no-first-run",
                            "--no-default-browser-check",
                            f"--remote-debugging-port={port}",
                            f"--user-data-dir={tmp_path / 'external-profile'}",
                            "about:blank",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    version = await _wait_for_cdp(port)
                    assert version["Browser"].startswith("Chrome/") or "Chrome" in version["Browser"]

                    configured = await client.put(
                        "/v1/browser/connection",
                        headers=AUTH,
                        json={"mode": "external", "cdp_url": f"http://127.0.0.1:{port}"},
                    )
                    assert configured.status_code == 200, configured.text

                    started = await client.post("/v1/browser/start", headers=AUTH)
                    assert started.status_code == 200, started.text
                    assert started.json()["browser_running"] is True
                    assert started.json()["engine"] == "external"
                    assert started.json()["connection"]["external"] is True

                    goto = await client.post(
                        "/v1/browser/commands",
                        headers=AUTH,
                        json={"command": "goto", "url": site_url, "wait_until": "load"},
                    )
                    assert goto.status_code == 200, goto.text
                    assert goto.json()["page"]["title"] == "PW Test Page"

                    switched = await client.put(
                        "/v1/browser/engine",
                        headers=AUTH,
                        json={"engine": "chromium"},
                    )
                    assert switched.status_code == 200, switched.text
                    assert switched.json()["engine"] == "chromium"
                    assert switched.json()["connection"]["mode"] == "managed"
                    assert process.poll() is None

                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/json/list", timeout=2
                    ) as response:
                        targets = json.loads(response.read().decode("utf-8"))
                    assert any(target.get("title") == "PW Test Page" for target in targets)
                finally:
                    if process is not None and process.poll() is None:
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            try:
                                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                            process.wait(timeout=5)

    asyncio.run(scenario())


def test_test_runner_browser_args():
    from app.browsers import test_runner_args

    assert test_runner_args("chromium") == ["--browser=chromium"]
    assert test_runner_args("chrome") == ["--browser=chromium", "--browser-channel=chrome"]
    assert test_runner_args("msedge") == ["--browser=chromium", "--browser-channel=msedge"]
    assert test_runner_args("firefox") == ["--browser=firefox"]
    assert test_runner_args("webkit") == ["--browser=webkit"]


def test_playwright_agent_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.playwright_agent as playwright_agent

    class FakePage:
        async def evaluate(self, _script: str, _arg: dict[str, Any]) -> dict[str, Any]:
            return {
                "url": "https://example.com/",
                "title": "Example",
                "text": "Example Domain",
                "elements": [],
            }

    class FakeBrowser:
        async def agent_page(self) -> FakePage:
            return FakePage()

    async def fake_completion(settings: Settings, messages: list[dict[str, Any]], **kwargs: Any):
        return '{"action":"done","answer":"Example Domain"}', {
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "total_tokens": 14,
        }

    monkeypatch.setattr(playwright_agent, "chat_completion", fake_completion)

    async def scenario() -> None:
        result = await playwright_agent.run_playwright_task(
            _settings(tmp_path),
            FakeBrowser(),
            task_prompt="Return the title.",
            max_steps=3,
            timeout_seconds=5,
        )
        assert result["status"] == "completed", result
        assert result["response"] == "Example Domain"
        assert result["steps"] == 1
        assert result["usage"]["total_tokens"] == 14

    asyncio.run(scenario())


def test_desktop_info_returns_vnc_password_to_authenticated_ui(tmp_path: Path):
    async def scenario() -> None:
        settings = _settings(tmp_path, vnc_password="Abc123")
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                anonymous = await client.get("/v1/desktop")
                assert anonymous.status_code == 401
                info = await client.get("/v1/desktop", headers=AUTH)
                assert info.status_code == 200
                data = info.json()
                assert data["vnc_auth_enabled"] is True
                assert data["vnc_password"] == "Abc123"
                assert data["desktop_url"].startswith("/vnc/vnc.html")
                settings.vnc_auth_disabled_file.write_text("")
                disabled = await client.get("/v1/desktop", headers=AUTH)
                assert disabled.json()["vnc_auth_enabled"] is False
                assert disabled.json()["vnc_password"] == ""

    asyncio.run(scenario())


def test_vnc_password_management(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.api as api_module

    calls: list[tuple[str | None, bool]] = []

    async def fake_set_vnc_auth(settings: Settings, *, password=None, disabled=False):
        calls.append((password, disabled))
        if disabled:
            settings.vnc_auth_disabled_file.write_text("")
        else:
            settings.vnc_auth_disabled_file.unlink(missing_ok=True)
        return not disabled

    monkeypatch.setattr(api_module, "set_vnc_auth", fake_set_vnc_auth)

    async def scenario() -> None:
        settings = _settings(tmp_path)
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                initial = await client.get("/v1/desktop", headers=AUTH)
                assert initial.status_code == 200
                assert initial.json()["vnc_auth_enabled"] is True

                settings.vnc_auth_disabled_file.write_text("")
                disabled = await client.get("/v1/desktop", headers=AUTH)
                assert disabled.json()["vnc_auth_enabled"] is False
                settings.vnc_auth_disabled_file.unlink()

                short = await client.put("/v1/desktop/vnc", headers=AUTH, json={"password": "short"})
                assert short.status_code == 422

                updated = await client.put(
                    "/v1/desktop/vnc",
                    headers=AUTH,
                    json={"password": "Abc12345"},
                )
                assert updated.status_code == 200, updated.text
                assert updated.json()["vnc_auth_enabled"] is True
                assert calls[-1] == ("Abc12345", False)

                disabled_update = await client.put(
                    "/v1/desktop/vnc",
                    headers=AUTH,
                    json={"disabled": True},
                )
                assert disabled_update.status_code == 200, disabled_update.text
                assert disabled_update.json()["vnc_auth_enabled"] is False
                assert calls[-1] == (None, True)
                after_disable = await client.get("/v1/desktop", headers=AUTH)
                assert after_disable.json()["vnc_auth_enabled"] is False

    asyncio.run(scenario())


def test_vnc_auth_helper_input_validation(tmp_path: Path):
    from app.desktop import set_vnc_auth
    from app.errors import AppError

    settings = _settings(tmp_path)

    async def scenario() -> None:
        for kwargs in (
            {"password": None, "disabled": False},
            {"password": "abc", "disabled": False},
            {"password": "Abc12345", "disabled": True},
        ):
            with pytest.raises(AppError):
                await set_vnc_auth(settings, **kwargs)

    asyncio.run(scenario())


def test_browser_commands_and_screenshot(tmp_path: Path, site_url: str):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                started = await client.post("/v1/browser/start", headers=AUTH)
                assert started.status_code == 200, started.text
                assert started.json()["browser_running"] is True
                assert started.json()["user_files_root"] == "/mnt/user-volume"

                async def command(payload: dict[str, Any]) -> dict[str, Any]:
                    response = await client.post("/v1/browser/commands", headers=AUTH, json=payload)
                    assert response.status_code == 200, response.text
                    return response.json()

                goto = await command({"command": "goto", "url": site_url, "wait_until": "load"})
                assert goto["page"]["title"] == "PW Test Page"
                await command({"command": "fill", "selector": "#name", "value": "Ada"})
                await command({"command": "click", "selector": "#go"})
                content = await command({"command": "read_page"})
                assert "Hello Ada" in content["result"]["text"]
                assert content["result"]["links"][0]["href"] == "https://example.com/"

                screenshot = await command({"command": "screenshot"})
                assert screenshot["result"]["content_type"] == "image/png"
                saved = await client.get(screenshot["result"]["screenshot_url"], headers=AUTH)
                assert saved.status_code == 200
                assert saved.content.startswith(b"\x89PNG\r\n\x1a\n")

                shot = await client.get("/v1/browser/screenshot", headers=AUTH)
                assert shot.status_code == 200
                assert shot.headers["content-type"] == "image/png"
                assert shot.content.startswith(b"\x89PNG\r\n\x1a\n")

    asyncio.run(scenario())


def test_test_job_generation_and_artifact(tmp_path: Path, site_url: str, monkeypatch: pytest.MonkeyPatch):
    code = (
        "from playwright.sync_api import Page, expect\n\n"
        "def test_page(page: Page):\n"
        f"    page.goto({site_url!r})\n"
        "    expect(page).to_have_title('PW Test Page')\n"
    )

    async def fake_complete_text(settings: Settings, system_prompt: str, user_prompt: str, *, max_tokens=None) -> str:
        return "```python\n" + code + "```"

    async def fake_run(self: TestService, job_id: str, attempt: int) -> tuple[int, str, float, bool]:
        attempt_dir = self.settings.tests_dir / job_id / f"attempt-{attempt}"
        attempt_dir.mkdir(parents=True, exist_ok=True)
        (attempt_dir / "failure.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return 0, "1 passed", 0.1, False

    import app.testlab as testlab

    monkeypatch.setattr(testlab, "complete_text", fake_complete_text)
    monkeypatch.setattr(TestService, "_run_test", fake_run)

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                created = await client.post(
                    "/v1/tests",
                    headers=AUTH,
                    json={
                        "name": "Title",
                        "url": site_url,
                        "goal": "Verify the title.",
                        "browser": "firefox",
                    },
                )
                assert created.status_code == 202, created.text
                job = await _wait_terminal(client, f"/v1/tests/{created.json()['id']}", {"completed", "failed"})
                assert job["status"] == "completed", job
                assert job["code"] == code
                assert job["browser"] == "firefox"
                attempt = job["attempts"][0]
                assert attempt["status"] == "passed"
                assert attempt["artifacts"][0]["path"] == "attempt-1/failure.png"
                artifact = await client.get(attempt["artifacts"][0]["url"], headers=AUTH)
                assert artifact.status_code == 200
                assert artifact.content.endswith(b"fake")

    asyncio.run(scenario())


def test_test_job_repairs_failure(tmp_path: Path, site_url: str, monkeypatch: pytest.MonkeyPatch):
    original_code = (
        "from playwright.sync_api import Page\n\n"
        "def test_page(page: Page):\n"
        f"    page.goto({site_url!r})\n"
        "    assert False\n"
    )
    repaired_code = (
        "from playwright.sync_api import Page\n\n"
        "def test_page(page: Page):\n"
        f"    page.goto({site_url!r})\n"
        "    assert True\n"
    )
    calls: dict[str, int] = {"generated": 0, "repaired": 0}

    async def fake_complete_text(settings: Settings, system_prompt: str, user_prompt: str, *, max_tokens=None) -> str:
        if "Previous code:" in user_prompt:
            calls["repaired"] += 1
            return repaired_code
        calls["generated"] += 1
        return "```python\n" + original_code + "```"

    async def fake_run(self: TestService, job_id: str, attempt: int) -> tuple[int, str, float, bool]:
        if attempt == 1:
            return 1, "AssertionError: assert False", 0.1, False
        return 0, "1 passed", 0.1, False

    import app.testlab as testlab

    monkeypatch.setattr(testlab, "complete_text", fake_complete_text)
    monkeypatch.setattr(TestService, "_run_test", fake_run)

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                created = await client.post(
                    "/v1/tests",
                    headers=AUTH,
                    json={"url": site_url, "goal": "Verify the page.", "max_attempts": 2},
                )
                assert created.status_code == 202, created.text
                job = await _wait_terminal(client, f"/v1/tests/{created.json()['id']}", {"completed", "failed"})
                assert job["status"] == "completed", job
                assert [attempt["status"] for attempt in job["attempts"]] == ["failed", "passed"]
                assert job["code"] == repaired_code
                assert calls["generated"] == 1
                assert calls["repaired"] == 1

    asyncio.run(scenario())


def test_agent_task_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async def fake_run(
        settings: Settings,
        browser: Any,
        *,
        task_id: str,
        input_text: str,
        previous: list[tuple[str, str]],
        max_steps: int,
        timeout_seconds: float,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AgentResult:
        return AgentResult(
            status="completed",
            response="Agent reply",
            steps=1,
            usage={"total_tokens": 12},
        )

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str, page_id: int | None = None):
        yield None

    import app.agent as agent_module

    monkeypatch.setattr(agent_module, "run_browser_task", fake_run)
    monkeypatch.setattr(BrowserService, "agent_lease", fake_lease)

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                created = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={"input": "Check the title."},
                )
                assert created.status_code == 202, created.text
                task = await _wait_terminal(client, f"/v1/agent/tasks/{created.json()['id']}", {"completed", "failed"})
                assert task["status"] == "completed", task
                assert task["response"] == "Agent reply"
                assert task["steps"] == 1

    asyncio.run(scenario())


def test_attachment_upload_resizes_images_below_500kb(tmp_path: Path):
    async def scenario() -> None:
        import io

        from PIL import Image

        image = Image.frombytes("RGB", (1200, 1200), os.urandom(1200 * 1200 * 3))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        data = buffer.getvalue()
        assert len(data) > 500 * 1024

        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                uploaded = await client.post(
                    "/v1/attachments",
                    headers=AUTH,
                    files=[("files", ("large.png", data, "image/png"))],
                )
                assert uploaded.status_code == 201, uploaded.text
                attachment = uploaded.json()["attachments"][0]
                assert attachment["kind"] == "image"
                assert attachment["size"] <= 500 * 1024
                assert attachment["width"] <= 1200
                assert attachment["height"] <= 1200
                assert attachment["content_type"] in {"image/jpeg", "image/png"}
                download = await client.get(attachment["url"], headers=AUTH)
                assert download.status_code == 200
                assert len(download.content) <= 500 * 1024
                assert download.headers["content-type"].startswith("image/")
                unauthorized = await client.get(attachment["url"])
                assert unauthorized.status_code == 401

    asyncio.run(scenario())


def test_chat_conversations_keep_context_and_new_chat_resets_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls: list[dict[str, Any]] = []

    async def fake_run(
        settings: Settings,
        browser: Any,
        *,
        task_id: str,
        input_text: str,
        previous: list[tuple[str, str]],
        max_steps: int,
        timeout_seconds: float,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AgentResult:
        calls.append(
            {
                "input": input_text,
                "previous": previous,
                "attachments": attachments or [],
            }
        )
        return AgentResult(
            status="completed",
            response="Reply to " + input_text,
            steps=1,
        )

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str, page_id: int | None = None):
        yield None

    import app.agent as agent_module

    monkeypatch.setattr(agent_module, "run_browser_task", fake_run)
    monkeypatch.setattr(BrowserService, "agent_lease", fake_lease)

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                uploaded = await client.post(
                    "/v1/attachments",
                    headers=AUTH,
                    files=[("files", ("notes.txt", b"attachment notes", "text/plain"))],
                )
                assert uploaded.status_code == 201, uploaded.text
                attachment = uploaded.json()["attachments"][0]
                assert attachment["kind"] == "text"

                first = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={
                        "input": "First request",
                        "conversation_id": "chat_test_one_123",
                        "attachment_ids": [attachment["id"]],
                    },
                )
                assert first.status_code == 202, first.text
                assert first.json()["conversation_id"] == "chat_test_one_123"
                assert first.json()["attachments"][0]["id"] == attachment["id"]
                await _wait_terminal(
                    client, f"/v1/agent/tasks/{first.json()['id']}", {"completed", "failed"}
                )

                second = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={
                        "input": "Follow-up in the same chat",
                        "conversation_id": "chat_test_one_123",
                    },
                )
                assert second.status_code == 202, second.text
                await _wait_terminal(
                    client, f"/v1/agent/tasks/{second.json()['id']}", {"completed", "failed"}
                )

                third = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={
                        "input": "First request in a clean chat",
                        "conversation_id": "chat_test_two_456",
                    },
                )
                assert third.status_code == 202, third.text
                await _wait_terminal(
                    client, f"/v1/agent/tasks/{third.json()['id']}", {"completed", "failed"}
                )

                assert calls[0]["previous"] == []
                assert len(calls[0]["attachments"]) == 1
                assert "First request" in calls[1]["previous"][0][0]
                assert "notes.txt" in calls[1]["previous"][0][0]
                assert calls[2]["previous"] == []

                first_chat = await client.get(
                    "/v1/agent/tasks?conversation_id=chat_test_one_123",
                    headers=AUTH,
                )
                assert first_chat.status_code == 200
                assert {task["input"] for task in first_chat.json()["tasks"]} == {
                    "First request",
                    "Follow-up in the same chat",
                }
                second_chat = await client.get(
                    "/v1/agent/tasks?conversation_id=chat_test_two_456",
                    headers=AUTH,
                )
                assert second_chat.status_code == 200
                assert [task["input"] for task in second_chat.json()["tasks"]] == [
                    "First request in a clean chat"
                ]

    asyncio.run(scenario())


def test_agent_task_page_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lease_pages: list[int | None] = []

    async def fake_run(
        settings: Settings,
        browser: Any,
        *,
        task_id: str,
        input_text: str,
        previous: list[tuple[str, str]],
        max_steps: int,
        timeout_seconds: float,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AgentResult:
        return AgentResult(status="completed", response="Agent reply", steps=1)

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str, page_id: int | None = None):
        lease_pages.append(page_id)
        yield None

    import app.agent as agent_module

    monkeypatch.setattr(agent_module, "run_browser_task", fake_run)
    monkeypatch.setattr(BrowserService, "agent_lease", fake_lease)

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                created = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={"input": "Use the selected tab.", "page_id": 7},
                )
                assert created.status_code == 202, created.text
                assert created.json()["page_id"] == 7
                task = await _wait_terminal(client, f"/v1/agent/tasks/{created.json()['id']}", {"completed", "failed"})
                assert task["status"] == "completed", task
                assert task["page_id"] == 7
                assert lease_pages == [7]

    asyncio.run(scenario())


def test_agent_tasks_on_different_tabs_run_concurrently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    started: list[str] = []
    both_started: asyncio.Event | None = None

    async def fake_run(
        settings: Settings,
        browser: Any,
        *,
        task_id: str,
        input_text: str,
        previous: list[tuple[str, str]],
        max_steps: int,
        timeout_seconds: float,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AgentResult:
        assert both_started is not None
        started.append(task_id)
        if len(started) >= 2:
            both_started.set()
        try:
            await asyncio.wait_for(both_started.wait(), timeout=3)
        except asyncio.TimeoutError:
            return AgentResult(
                status="failed",
                response=None,
                error="The second tab did not start in parallel.",
                steps=1,
            )
        return AgentResult(status="completed", response="Agent reply", steps=1)

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str, page_id: int | None = None):
        yield None

    import app.agent as agent_module

    monkeypatch.setattr(agent_module, "run_browser_task", fake_run)
    monkeypatch.setattr(BrowserService, "agent_lease", fake_lease)

    async def scenario() -> None:
        nonlocal both_started
        both_started = asyncio.Event()
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                first = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={"input": "Work in tab one.", "page_id": 1},
                )
                second = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={"input": "Work in tab two.", "page_id": 2},
                )
                assert first.status_code == 202, first.text
                assert second.status_code == 202, second.text
                for created in (first, second):
                    task = await _wait_terminal(
                        client,
                        f"/v1/agent/tasks/{created.json()['id']}",
                        {"completed", "failed"},
                    )
                    assert task["status"] == "completed", task
                assert len(started) == 2

    asyncio.run(scenario())


def test_agent_leases_for_different_tabs_use_dedicated_sessions(tmp_path: Path):
    opened: list[str] = []
    closed: list[str] = []

    class FakeSession:
        def __init__(self, target_id: str) -> None:
            self.target_id = target_id

        async def stop(self) -> None:
            closed.append(self.target_id)

    class FakePersistentBrowser:
        alive = True
        supports_browser_use = True

        async def agent_target(self, page_id: int) -> tuple[str, str]:
            return f"page-{page_id}", f"target-{page_id}"

        async def new_agent_session(self, target_id: str) -> FakeSession:
            opened.append(target_id)
            return FakeSession(target_id)

    async def scenario() -> None:
        service = BrowserService(_settings(tmp_path))
        service._browser = FakePersistentBrowser()  # type: ignore[assignment]
        async with service.agent_lease("task-1", page_id=1) as first:
            async with service.agent_lease("task-2", page_id=2) as second:
                assert first.session.target_id == "target-1"
                assert second.session.target_id == "target-2"
                assert first.session is not second.session
                assert service.active_agent_tasks == {"task-1", "task-2"}
        assert opened == ["target-1", "target-2"]
        assert sorted(closed) == ["target-1", "target-2"]
        assert service.active_agent_tasks == set()

    asyncio.run(scenario())


def test_agent_lease_without_page_uses_fresh_visible_tab_session(tmp_path: Path):
    opened: list[str] = []
    closed: list[str] = []

    class FakeSession:
        def __init__(self, target_id: str) -> None:
            self.target_id = target_id

        async def stop(self) -> None:
            closed.append(self.target_id)

    class FakePersistentBrowser:
        alive = True
        supports_browser_use = True
        supports_dedicated_agent_sessions = True
        is_attached = True

        async def select_visible_page(self) -> int:
            return 4

        async def agent_target(self, page_id: int) -> tuple[str, str]:
            return f"page-{page_id}", f"target-{page_id}"

        async def new_agent_session(self, target_id: str) -> FakeSession:
            opened.append(target_id)
            return FakeSession(target_id)

    async def scenario() -> None:
        service = BrowserService(_settings(tmp_path))
        service._browser = FakePersistentBrowser()  # type: ignore[assignment]
        async with service.agent_lease("task-visible") as browser:
            assert browser.session.target_id == "target-4"
            assert service.active_agent_tasks == {"task-visible"}
        assert opened == ["target-4"]
        assert closed == ["target-4"]
        assert service.active_agent_tasks == set()

    asyncio.run(scenario())


def test_agent_task_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async def slow_run(
        settings: Settings,
        browser: Any,
        *,
        task_id: str,
        input_text: str,
        previous: list[tuple[str, str]],
        max_steps: int,
        timeout_seconds: float,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AgentResult:
        await asyncio.sleep(60)
        return AgentResult(status="completed", response="too late")

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str, page_id: int | None = None):
        yield None

    import app.agent as agent_module

    monkeypatch.setattr(agent_module, "run_browser_task", slow_run)
    monkeypatch.setattr(BrowserService, "agent_lease", fake_lease)

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                created = await client.post(
                    "/v1/agent/tasks",
                    headers=AUTH,
                    json={"input": "Wait forever."},
                )
                task_id = created.json()["id"]
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    response = await client.get(f"/v1/agent/tasks/{task_id}", headers=AUTH)
                    if response.json()["status"] == "running":
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("Agent task never started.")
                await asyncio.sleep(0.2)
                cancelled = await client.post(f"/v1/agent/tasks/{task_id}/cancel", headers=AUTH)
                assert cancelled.status_code == 200
                task = await _wait_terminal(client, f"/v1/agent/tasks/{task_id}", {"cancelled", "completed", "failed"})
                assert task["status"] == "cancelled", task

    asyncio.run(scenario())


def test_watcher_logic():
    from app.watchers import build_extractor_script, operator_triggers, parse_probe, url_allowed

    assert url_allowed("https://shop.test/item?id=1", None, "https://shop.test/checkout")
    assert not url_allowed("https://shop.test/item", None, "https://login.shop.test/")
    assert url_allowed(
        "https://shop.test/item",
        r"^https://login\.shop\.test/",
        "https://login.shop.test/start",
    )
    assert not url_allowed(
        "https://shop.test/item",
        r"^https://login\.shop\.test/",
        "https://shop.test/item",
    )

    assert operator_triggers("changed", "$19.99", "$14.99")
    assert not operator_triggers("changed", "$19.99", "$19.99")
    assert operator_triggers("increased", 2, 3)
    assert not operator_triggers("increased", 3, 3)
    assert operator_triggers("decreased", 3.5, 2)
    assert operator_triggers("became_true", False, 1)
    assert not operator_triggers("became_true", True, True)
    assert operator_triggers("became_false", True, False)
    assert not operator_triggers("became_false", False, False)
    assert operator_triggers("changed", True, 1)
    with pytest.raises(ValueError):
        operator_triggers("increased", "2", "3")

    parsed = parse_probe({"available": True, "value": {"price": 14.99}})
    assert parsed["available"] is True
    assert parsed["value"] == {"price": 14.99}
    assert parse_probe({"available": False})["error"] is None
    assert "Invalid CSS selector" in parse_probe(
        {"available": False, "error": "Invalid CSS selector: bad"}
    )["error"]
    assert parse_probe({"available": True, "value": float("nan")})["error"]

    script = build_extractor_script(
        {"type": "css", "selector": ".price", "as": "text", "all": False}
    )
    assert ".price" in script
    expression = build_extractor_script(
        {"type": "expression", "expression": "() => document.querySelector('.price')?.textContent"}
    )
    assert "document.querySelector" in expression


def test_watcher_baseline_is_discarded_after_gaps(tmp_path: Path):
    from app.db import Database, Store
    from app.errors import AppError
    from app.watchers import WatcherService

    class FakeBrowser:
        def __init__(self) -> None:
            self.created = True
            self.value: Any = "$10"
            self.fail = False

        async def watcher_page_status(self, _key: str, url: str) -> dict[str, Any]:
            created = self.created
            self.created = False
            return {"page_url": url, "page_title": "Watch Page", "created": created}

        async def watcher_page_eval(
            self,
            _key: str,
            url: str,
            _script: str,
            *,
            reload: bool = False,
            timeout_seconds: float = 15,
        ) -> dict[str, Any]:
            if self.fail:
                raise AppError("watcher_check_failed", "boom", status_code=502)
            return {
                "page_url": url,
                "page_title": "Watch Page",
                "created": False,
                "reloaded": reload,
                "result": {"available": True, "value": self.value},
            }

        async def close_watcher_page(self, _key: str) -> None:
            return None

    async def scenario() -> None:
        settings = _settings(tmp_path)
        database = Database(f"sqlite+aiosqlite:///{tmp_path / 'watchers.sqlite3'}")
        await database.start()
        store = Store(database)
        fake = FakeBrowser()
        service = WatcherService(settings, store, fake)
        row = await store.create_watcher(
            now=time.time(),
            name="Price",
            url="https://shop.test/item",
            url_pattern=None,
            extractor={"type": "css", "selector": ".price", "as": "text", "all": False},
            operator="changed",
            interval_seconds=3_600,
            refresh_seconds=None,
            cooldown_seconds=0,
            enabled=True,
            status="pending",
            status_detail="Waiting.",
        )
        try:
            async def check() -> Any:
                current = await store.get_watcher(row.id)
                assert current is not None
                await service._check_locked(current)  # noqa: SLF001
                return await store.get_watcher(row.id)

            async def event_count() -> int:
                return len(await store.list_watcher_events(after=0, limit=100))

            first = await check()
            assert first.status == "watching"
            assert first.has_baseline is True
            assert first.last_value == "$10"
            assert await event_count() == 0

            fake.value = "$9"
            changed = await check()
            assert changed.has_baseline is True
            assert await event_count() == 1
            events = await store.list_watcher_events(after=0, limit=100)
            assert events[0].previous == "$10"
            assert events[0].current == "$9"

            fake.fail = True
            failed = await check()
            assert failed.status == "error"
            assert failed.has_baseline is False
            assert "boom" in (failed.last_error or "")
            assert await event_count() == 1

            fake.fail = False
            fake.value = "$8"
            recovered = await check()
            assert recovered.status == "watching"
            assert recovered.has_baseline is True
            assert recovered.last_value == "$8"
            assert await event_count() == 1

            fake.created = True
            fake.value = "$7"
            reopened = await check()
            assert reopened.status == "watching"
            assert reopened.has_baseline is True
            assert reopened.last_value == "$7"
            assert await event_count() == 1

            fake.value = "$6"
            after_reopen = await check()
            assert after_reopen.has_baseline is True
            assert await event_count() == 2
            latest = (await store.list_watcher_events(after=0, limit=100))[-1]
            assert latest.previous == "$7"
            assert latest.current == "$6"

            await store.reset_enabled_watchers_after_restart(time.time())
            restarted = await store.get_watcher(row.id)
            assert restarted is not None
            assert restarted.status == "pending"
            assert restarted.has_baseline is False
            assert restarted.last_value is None
        finally:
            await database.stop()

    asyncio.run(scenario())


def test_watcher_validation_and_crud(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                payload: dict[str, Any] = {
                    "name": "Price watch",
                    "url": "https://example.com/product",
                    "extractor": {"type": "css", "selector": ".price", "as": "text"},
                    "operator": "changed",
                    "interval_seconds": 30,
                    "enabled": False,
                }
                for invalid in (
                    {**payload, "url": "file:///etc/passwd"},
                    {**payload, "url_pattern": "("},
                    {**payload, "operator": "exploded"},
                    {
                        **payload,
                        "extractor": {"type": "css", "selector": ".price", "as": "attribute"},
                    },
                    {**payload, "interval_seconds": 0},
                ):
                    response = await client.post("/v1/watchers", headers=AUTH, json=invalid)
                    assert response.status_code == 422, response.text
                    assert response.json()["error"]["code"] == "validation_error"

                created = await client.post("/v1/watchers", headers=AUTH, json=payload)
                assert created.status_code == 201, created.text
                watcher = created.json()
                watcher_id = watcher["id"]
                assert watcher["status"] == "paused"
                assert watcher["enabled"] is False
                assert watcher["has_baseline"] is False
                assert watcher["revision"] == 1
                assert watcher["extractor"]["as"] == "text"

                listed = await client.get("/v1/watchers", headers=AUTH)
                assert listed.status_code == 200
                assert [row["id"] for row in listed.json()["watchers"]] == [watcher_id]

                renamed = await client.patch(
                    f"/v1/watchers/{watcher_id}",
                    headers=AUTH,
                    json={"name": "Price watch 2", "interval_seconds": 60},
                )
                assert renamed.status_code == 200, renamed.text
                assert renamed.json()["name"] == "Price watch 2"
                assert renamed.json()["revision"] == 2
                assert renamed.json()["status"] == "paused"

                scoped = await client.patch(
                    f"/v1/watchers/{watcher_id}",
                    headers=AUTH,
                    json={"url_pattern": r"^https://example\.com/product"},
                )
                assert scoped.status_code == 200, scoped.text
                assert scoped.json()["revision"] == 3
                assert scoped.json()["url_pattern"] == r"^https://example\.com/product"

                expression = await client.patch(
                    f"/v1/watchers/{watcher_id}",
                    headers=AUTH,
                    json={
                        "extractor": {
                            "type": "expression",
                            "expression": "() => document.title",
                        }
                    },
                )
                assert expression.status_code == 200, expression.text
                assert expression.json()["revision"] == 4
                assert expression.json()["extractor"]["type"] == "expression"
                assert expression.json()["extractor"]["expression"] == "() => document.title"

                null_name = await client.patch(
                    f"/v1/watchers/{watcher_id}",
                    headers=AUTH,
                    json={"name": None},
                )
                assert null_name.status_code == 422

                missing = await client.get("/v1/watchers/wat_missing", headers=AUTH)
                assert missing.status_code == 404
                missing_events = await client.get(
                    "/v1/watch-events?watcher_id=wat_missing",
                    headers=AUTH,
                )
                assert missing_events.status_code == 404

                deleted = await client.delete(f"/v1/watchers/{watcher_id}", headers=AUTH)
                assert deleted.status_code == 200
                assert deleted.json() == {"id": watcher_id, "deleted": True}
                assert (await client.get(f"/v1/watchers/{watcher_id}", headers=AUTH)).status_code == 404

    asyncio.run(scenario())


def test_watchers_detect_page_changes(tmp_path: Path, site_url: str):
    _SiteHandler.watch_price = "$19.99"
    _SiteHandler.watch_messages = 0
    url = site_url + "watch"

    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                target = {
                    "url": url,
                    "extractor": {"type": "css", "selector": ".price", "as": "text"},
                }
                preview = await client.post("/v1/watchers/preview", headers=AUTH, json=target)
                assert preview.status_code == 200, preview.text
                assert preview.json()["available"] is True
                assert preview.json()["value"] == "$19.99"

                price = await client.post(
                    "/v1/watchers",
                    headers=AUTH,
                    json={
                        "name": "Price drop",
                        "url": url,
                        "extractor": {"type": "css", "selector": ".price", "as": "text"},
                        "operator": "changed",
                        "interval_seconds": 1,
                        "enabled": True,
                    },
                )
                assert price.status_code == 201, price.text
                price_id = price.json()["id"]

                messages = await client.post(
                    "/v1/watchers",
                    headers=AUTH,
                    json={
                        "name": "New message",
                        "url": url,
                        "extractor": {"type": "css", "selector": ".message", "as": "count"},
                        "operator": "increased",
                        "interval_seconds": 1,
                        "enabled": True,
                    },
                )
                assert messages.status_code == 201, messages.text
                message_id = messages.json()["id"]

                for watcher_id in (price_id, message_id):
                    ready = await _wait_watcher_status(client, watcher_id, {"watching"})
                    assert ready["has_baseline"] is True

                initial = await client.get("/v1/watch-events?after=0&limit=100", headers=AUTH)
                assert initial.status_code == 200
                assert initial.json()["events"] == []

                tested = await client.post(f"/v1/watchers/{price_id}/test", headers=AUTH)
                assert tested.status_code == 200, tested.text
                assert tested.json()["value"] == "$19.99"

                _SiteHandler.watch_price = "$14.99"
                _SiteHandler.watch_messages = 2
                events = await _wait_watch_events(client, 2)
                by_watcher = {event["watcher_id"]: event for event in events}
                price_event = by_watcher[price_id]
                assert price_event["operator"] == "changed"
                assert price_event["previous"] == "$19.99"
                assert price_event["current"] == "$14.99"
                assert price_event["page_url"] == url
                message_event = by_watcher[message_id]
                assert message_event["operator"] == "increased"
                assert message_event["previous"] == 0
                assert message_event["current"] == 2

                first_page = await client.get("/v1/watch-events?after=0&limit=1", headers=AUTH)
                assert first_page.status_code == 200
                page_data = first_page.json()
                assert len(page_data["events"]) == 1
                assert page_data["has_more"] is True
                first_id = page_data["events"][0]["id"]
                assert page_data["next_after"] == first_id
                second_page = await client.get(
                    f"/v1/watch-events?after={first_id}&limit=100",
                    headers=AUTH,
                )
                assert all(event["id"] > first_id for event in second_page.json()["events"])

                filtered = await client.get(
                    f"/v1/watch-events?after=0&watcher_id={price_id}",
                    headers=AUTH,
                )
                assert {event["watcher_id"] for event in filtered.json()["events"]} == {price_id}

                paused = await client.patch(
                    f"/v1/watchers/{price_id}",
                    headers=AUTH,
                    json={"enabled": False},
                )
                assert paused.status_code == 200, paused.text
                assert paused.json()["enabled"] is False
                assert paused.json()["status"] == "paused"
                assert paused.json()["has_baseline"] is False

    asyncio.run(scenario())
