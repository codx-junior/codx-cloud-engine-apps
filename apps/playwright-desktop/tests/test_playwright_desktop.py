from __future__ import annotations

import asyncio
import http.server
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agent import AgentResult
from app.browser import BrowserService
from app.config import Settings
from app.llm import extract_python_code
from app.main import create_app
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


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    html = """<!doctype html>
<html><head><title>PW Test Page</title></head><body>
<h1>Playwright Test Page</h1>
<input id="name" aria-label="Your name" placeholder="name">
<button id="go" onclick="document.getElementById('out').textContent='Hello '+document.getElementById('name').value">Greet</button>
<div id="out">idle</div>
<a href="https://example.com/">Example</a>
</body></html>"""

    def do_GET(self) -> None:  # noqa: N802
        body = self.html.encode()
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


def test_extract_python_code():
    text = "Sure!\n```python\nfrom playwright.sync_api import Page\n\ndef test_ok(page: Page):\n    assert True\n```\n"
    code = extract_python_code(text)
    assert code.startswith("from playwright.sync_api")
    assert "def test_ok" in code
    assert "```" not in code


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


def test_public_surface_and_auth(tmp_path: Path):
    async def scenario() -> None:
        app = create_app(_settings(tmp_path))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                assert (await client.get("/healthz")).json()["status"] == "ok"
                landing = await client.get("/")
                assert landing.status_code == 200
                assert "Playwright" in landing.text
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
                assert data["engine"] == "chromium"
                assert {"chromium", "chrome", "msedge", "firefox", "webkit"} <= {
                    engine["id"] for engine in data["engines"]
                }

                invalid = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "netscape"},
                )
                assert invalid.status_code == 422

                selected = await client.put(
                    "/v1/browser/engine",
                    headers=AUTH,
                    json={"engine": "chromium"},
                )
                assert selected.status_code == 200, selected.text
                assert selected.json()["engine"] == "chromium"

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
    ) -> AgentResult:
        return AgentResult(
            status="completed",
            response="Agent reply",
            steps=1,
            usage={"total_tokens": 12},
        )

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str):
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


def test_agent_task_page_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    focus_calls: list[int] = []

    class FakeBrowser:
        async def focus_page(self, page_id: int) -> None:
            focus_calls.append(page_id)

    async def fake_run(
        settings: Settings,
        browser: Any,
        *,
        task_id: str,
        input_text: str,
        previous: list[tuple[str, str]],
        max_steps: int,
        timeout_seconds: float,
    ) -> AgentResult:
        return AgentResult(status="completed", response="Agent reply", steps=1)

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str):
        yield FakeBrowser()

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
                assert focus_calls == [7]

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
    ) -> AgentResult:
        await asyncio.sleep(60)
        return AgentResult(status="completed", response="too late")

    @asynccontextmanager
    async def fake_lease(self: BrowserService, task_id: str):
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
