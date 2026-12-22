from __future__ import annotations

import ast
import asyncio
import contextlib
import logging
import mimetypes
import os
import re
import signal
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .db import Store, TestJobRow
from .errors import AppError
from .llm import complete_text, extract_python_code

logger = logging.getLogger(__name__)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,80}$")

TEST_SYSTEM_PROMPT = """You are a senior QA automation engineer.

Write a complete, self-contained pytest-playwright test file in Python for the given
web task. Return ONLY Python source code: no Markdown fences, no commentary, no usage
notes.

Rules:
- Use `from playwright.sync_api import Page, expect` and one or more `def test_...(page: Page):` functions.
- Use only the built-in `page` fixture from pytest-playwright, Python's standard library, pytest and Playwright.
- Navigate with `page.goto(<the full target URL>)`.
- Use accessible role/text/label locators and auto-waiting `expect(...)` assertions. Avoid brittle CSS/XPath and fixed sleeps.
- Assert observable outcomes; a test that cannot fail is not a test.
- Do not use network APIs, credentials, shell commands, subprocesses, external packages or filesystem access.
- If you want extra evidence, you may write screenshots only below `os.environ["ARTIFACT_DIR"]`; failure screenshots, video and traces are already collected by pytest-playwright.
- Keep the test deterministic. Do not include `if __name__ == "__main__"` or `pytest.main`.
- Never invent a passing result. If a requirement cannot be tested automatically, assert what can be observed and name the limitation in a comment.
"""

TEST_REPAIR_PROMPT = """Fix the failing Playwright test.

Return ONLY the complete corrected Python file, with no Markdown fences or commentary.
Keep the same rules: pytest-playwright, the built-in `page` fixture, accessible locators,
auto-waiting assertions, and no external packages, credentials, shell commands or
filesystem access outside ARTIFACT_DIR.

Task name: {name}
Target URL: {url}
Goal: {goal}
Extra context:
{context}

Previous code:
```python
{code}
```

Runner output (truncated):
```
{output}
```
"""


class TestService:
    __test__ = False

    def __init__(self, settings: Settings, store: Store) -> None:
        self.settings = settings
        self.store = store
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker: asyncio.Task[Any] | None = None
        self._current_task_id: str | None = None
        self._current_child: asyncio.Task[Any] | None = None
        self._closing = False

    async def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._worker_loop(), name="test-worker")

    async def close(self) -> None:
        self._closing = True
        if self._current_child is not None and not self._current_child.done():
            self._current_child.cancel()
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None

    async def submit(
        self,
        *,
        name: str | None,
        url: str,
        goal: str,
        context: str | None,
        browser: str,
        max_attempts: int | None,
    ) -> TestJobRow:
        active = await self.store.count_active_test_jobs()
        if active >= self.settings.max_pending_jobs:
            raise AppError("queue_full", "Too many test jobs are queued.", status_code=429)
        row = await self.store.create_test_job(
            name=name,
            url=url,
            goal=goal,
            context=context,
            browser=browser,
            max_attempts=max_attempts or self.settings.test_max_attempts,
            now=time.time(),
        )
        self._queue.put_nowait(row.id)
        return row

    async def _worker_loop(self) -> None:
        while not self._closing:
            job_id = await self._queue.get()
            try:
                row = await self.store.get_test_job(job_id)
                if row is None or row.status != "queued":
                    continue
                child = asyncio.create_task(self._process(job_id), name=f"test-job-{job_id}")
                self._current_task_id = job_id
                self._current_child = child
                try:
                    await child
                except asyncio.CancelledError:
                    if self._closing:
                        raise
                finally:
                    self._current_child = None
                    self._current_task_id = None
            finally:
                self._queue.task_done()

    def _job_dir(self, job_id: str) -> Path:
        if not _SAFE_ID_RE.fullmatch(job_id):
            raise AppError("invalid_job_id", "Invalid test job id.", status_code=400)
        return self.settings.tests_dir / job_id

    def _prepare_job_dir(self, job_id: str) -> Path:
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(job_dir, 0o2770)
        return job_dir

    def _write_test_file(self, job_id: str, code: str) -> Path:
        job_dir = self._prepare_job_dir(job_id)
        target = job_dir / "test_playwright.py"
        target.write_text(code, encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(target, 0o640)
        return target

    def _runner_command(self, job_id: str, attempt: int, browser: str) -> list[str]:
        runner = [self.settings.test_runner_command, job_id, str(attempt), browser]
        if self.settings.test_runner_user:
            return ["sudo", "-n", "-u", self.settings.test_runner_user, "--", *runner]
        return runner

    async def _run_test(self, job_id: str, attempt: int) -> tuple[int | None, str, float, bool]:
        started = time.monotonic()
        row = await self.store.get_test_job(job_id)
        command = self._runner_command(job_id, attempt, row.browser if row is not None else "chromium")
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception as exc:
            return None, f"Could not start the test runner: {exc}", time.monotonic() - started, False

        timed_out = False
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(), timeout=self.settings.test_run_timeout_seconds
            )
        except asyncio.TimeoutError:
            timed_out = True
            await self._kill_process(process)
            stdout, _ = await process.communicate()
        except asyncio.CancelledError:
            await self._kill_process(process)
            raise
        output = (stdout or b"").decode("utf-8", "replace")
        if timed_out:
            output += f"\n\nTest run timed out after {self.settings.test_run_timeout_seconds:g} seconds."
        output = self._truncate_output(output)
        return process.returncode, output, time.monotonic() - started, timed_out

    @staticmethod
    async def _kill_process(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=5)

    def _truncate_output(self, output: str) -> str:
        limit = self.settings.test_output_max_chars
        if len(output) <= limit:
            return output
        head = limit // 5
        return output[:head] + "\n… output truncated …\n" + output[-(limit - head):]

    def _redact(self, text: str) -> str:
        for secret in (
            self.settings.api_token.get_secret_value(),
            self.settings.ai_api_key.get_secret_value(),
        ):
            if secret and len(secret) >= 6:
                text = text.replace(secret, "[redacted]")
        return text

    def _collect_artifacts(self, job_id: str, attempt: int) -> list[dict[str, Any]]:
        job_dir = self._job_dir(job_id)
        attempt_dir = job_dir / f"attempt-{attempt}"
        if not attempt_dir.is_dir():
            return []
        artifacts: list[dict[str, Any]] = []
        for path in sorted(attempt_dir.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(job_dir).as_posix()
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            artifacts.append(
                {
                    "path": rel,
                    "content_type": content_type,
                    "size": path.stat().st_size,
                }
            )
        return artifacts

    async def _generate_code(self, row: TestJobRow) -> str:
        prompt = (
            f"Task name: {row.name or '(untitled)'}\n"
            f"Target URL: {row.url}\n"
            f"Goal: {row.goal}\n"
            f"Extra context:\n{row.context or '(none)'}\n"
        )
        text = await complete_text(self.settings, TEST_SYSTEM_PROMPT, prompt)
        return extract_python_code(text)

    async def _repair_code(self, row: TestJobRow, code: str, output: str) -> str:
        prompt = TEST_REPAIR_PROMPT.format(
            name=row.name or "(untitled)",
            url=row.url,
            goal=row.goal,
            context=row.context or "(none)",
            code=code,
            output=output[-8_000:],
        )
        text = await complete_text(self.settings, TEST_SYSTEM_PROMPT, prompt)
        return extract_python_code(text)

    @staticmethod
    def _validate_code(code: str) -> tuple[bool, str | None]:
        if not code.strip():
            return False, "The model returned no test code."
        if "def test_" not in code:
            return False, "The generated file does not define any pytest test functions."
        try:
            ast.parse(code)
        except SyntaxError as exc:
            line = f"line {exc.lineno}" if exc.lineno else "unknown line"
            return False, f"Generated Python is invalid ({line}): {exc.msg}"
        return True, None

    async def _process(self, job_id: str) -> None:
        row = await self.store.get_test_job(job_id)
        if row is None:
            return
        attempts: list[dict[str, Any]] = []
        started_at = time.time()
        await self.store.update_test_job(
            job_id, status="running", stage="generating_test", started_at=started_at, attempts=attempts
        )
        try:
            previous_code = ""
            previous_output = ""
            for attempt in range(1, row.max_attempts + 1):
                await self.store.update_test_job(
                    job_id,
                    stage="repairing_test" if attempt > 1 else "generating_test",
                )
                attempt_started = time.monotonic()
                code_error: str | None = None
                code = ""
                try:
                    if attempt == 1 or not previous_code:
                        code = await self._generate_code(row)
                    else:
                        code = await self._repair_code(row, previous_code, previous_output)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    code_error = self._redact(f"Model request failed: {exc}")
                if code_error is None:
                    valid, validation_error = self._validate_code(code)
                else:
                    valid, validation_error = False, code_error

                if not valid:
                    duration = time.monotonic() - attempt_started
                    attempts.append(
                        {
                            "attempt": attempt,
                            "status": "generation_failed",
                            "exit_code": None,
                            "duration_seconds": duration,
                            "output": validation_error or "Generated test code was invalid.",
                            "code": code,
                            "artifacts": [],
                        }
                    )
                    await self.store.update_test_job(job_id, attempts=attempts, code=code or row.code)
                    previous_code = code or previous_code
                    previous_output = validation_error or ""
                    continue

                self._write_test_file(job_id, code)
                await self.store.update_test_job(job_id, stage="running_test", code=code)
                exit_code, output, duration, timed_out = await self._run_test(job_id, attempt)
                artifacts = self._collect_artifacts(job_id, attempt)
                attempts.append(
                    {
                        "attempt": attempt,
                        "status": "passed" if exit_code == 0 and not timed_out else "failed",
                        "exit_code": exit_code,
                        "duration_seconds": duration,
                        "output": output,
                        "code": code,
                        "artifacts": artifacts,
                    }
                )
                await self.store.update_test_job(job_id, attempts=attempts, code=code)
                if exit_code == 0 and not timed_out:
                    await self.store.update_test_job(
                        job_id,
                        status="completed",
                        stage="finished",
                        code=code,
                        error=None,
                        attempts=attempts,
                        finished_at=time.time(),
                    )
                    return
                previous_code = code
                previous_output = output

            final_code = attempts[-1].get("code") if attempts else None
            if attempts and all(item.get("status") == "generation_failed" for item in attempts):
                final_error = f"Test code generation failed after {row.max_attempts} attempt(s)."
            else:
                final_error = f"The Playwright test did not pass after {row.max_attempts} attempt(s)."
            await self.store.update_test_job(
                job_id,
                status="failed",
                stage="finished",
                code=final_code or None,
                error=final_error,
                attempts=attempts,
                finished_at=time.time(),
            )
        except asyncio.CancelledError:
            await self.store.update_test_job(
                job_id,
                status="failed",
                stage="finished",
                error="Test job was interrupted by service shutdown.",
                attempts=attempts,
                finished_at=time.time(),
            )
            raise
        except Exception as exc:
            logger.exception("test job %s failed", job_id)
            await self.store.update_test_job(
                job_id,
                status="failed",
                stage="finished",
                error=self._redact(f"Test job failed: {exc}"),
                attempts=attempts,
                finished_at=time.time(),
            )

    def artifact_path(self, job_id: str, relative_path: str) -> Path:
        job_dir = self._job_dir(job_id).resolve()
        candidate = (job_dir / relative_path).resolve()
        try:
            candidate.relative_to(job_dir)
        except ValueError:
            raise AppError("not_found", "Artifact was not found.", status_code=404) from None
        if not candidate.is_file():
            raise AppError("not_found", "Artifact was not found.", status_code=404)
        return candidate
