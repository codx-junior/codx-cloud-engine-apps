from __future__ import annotations

import asyncio
import contextlib
import grp
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.exc import OperationalError

from .ai_settings import apply_saved_ai_settings
from .agent import AgentService
from .api import public_router, router
from .browser import BrowserService
from .config import Settings
from .connect_routes import router as connect_router
from .connector import ConnectorService
from .db import Database, Store
from .errors import AppError
from .llm_guide import LLM_GUIDE
from .testlab import TestService
from .watchers import WatcherService

logger = logging.getLogger(__name__)

APP_VERSION = "0.12.0"
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _database_url(settings: Settings) -> str:
    return f"sqlite+aiosqlite:///{settings.data_dir / 'app.sqlite3'}"


def _ensure_session_dirs(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.tests_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(settings.data_dir, 0o700)
    with contextlib.suppress(OSError):
        os.chmod(settings.tests_dir, 0o2770)
    try:
        runs_gid = grp.getgrnam("cj-playwright-runs").gr_gid
        os.chown(settings.tests_dir, -1, runs_gid)
    except (KeyError, OSError):
        pass


def _quarantine_database(settings: Settings) -> None:
    """Move an unreadable SQLite database (and its legacy WAL files) aside.

    An older release created the database in WAL mode on a session volume
    mounted over 9p. SQLite cannot use WAL shared memory there, so the service
    failed with "disk I/O error". The database is kept next to the new one for
    inspection; startup continues with a fresh database.
    """
    base = settings.data_dir / "app.sqlite3"
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for suffix in ("", "-wal", "-shm"):
        path = Path(f"{base}{suffix}")
        if path.exists():
            path.replace(Path(f"{base}.broken-{stamp}{suffix}"))


async def _open_database(settings: Settings) -> Database:
    database = Database(_database_url(settings))
    try:
        await database.start()
        return database
    except OperationalError as error:
        if "disk i/o error" not in str(error).lower() or not (settings.data_dir / "app.sqlite3").exists():
            await database.stop()
            raise
        await database.stop()
        logger.warning(
            "The database could not be opened on its storage mount; moved the old files "
            "aside and creating a fresh database",
            exc_info=True,
        )
        _quarantine_database(settings)
    database = Database(_database_url(settings))
    await database.start()
    return database


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    _ensure_session_dirs(settings)

    database = await _open_database(settings)
    store = Store(database)
    browser = BrowserService(settings)
    connector = ConnectorService(settings, browser)
    browser.attach_connector(connector)
    agents = AgentService(settings, store, browser)
    tests = TestService(settings, store)
    watchers = WatcherService(settings, store, browser)

    app.state.database = database
    app.state.store = store
    app.state.browser = browser
    app.state.connector = connector
    app.state.agents = agents
    app.state.tests = tests
    app.state.watchers = watchers

    autostart_task: asyncio.Task[Any] | None = None
    await database.start()
    try:
        await store.mark_interrupted(time.time())
        await browser.start()
        await agents.start()
        await tests.start()
        await watchers.start()

        async def _autostart_browser() -> None:
            try:
                await browser.start_browser()
                logger.info("BROWSER_AUTOSTART started the persistent browser")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning(
                    "BROWSER_AUTOSTART could not start the persistent browser; "
                    "it can still be started from the control panel or API.",
                    exc_info=True,
                )

        if settings.browser_autostart:
            autostart_task = asyncio.create_task(_autostart_browser(), name="browser-autostart")
        yield
    finally:
        if autostart_task is not None:
            autostart_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await autostart_task
        await connector.close()
        await watchers.close()
        await agents.close()
        await tests.close()
        await browser.stop()
        await database.stop()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()  # type: ignore[call-arg]
    apply_saved_ai_settings(settings)
    app = FastAPI(
        title="Playwright Desktop",
        version=APP_VERSION,
        description=(
            "A persistent Debian KDE desktop with Playwright, a visible persistent browser "
            "(or the user's own browser attached over CDP/VPN/SSH or the outbound "
            "connector), natural-language agent tasks and AI-generated Playwright tests."
        ),
        lifespan=lifespan,
    )
    app.state.settings = settings

    @app.exception_handler(AppError)
    async def _app_error(_request: Request, exc: AppError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details or {}}},
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "The request body or query string is invalid.",
                    "details": {"errors": jsonable_encoder(exc.errors())},
                }
            },
        )

    @app.exception_handler(Exception)
    async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error while handling %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal_error",
                    "message": "The service failed to handle the request.",
                    "details": {},
                }
            },
        )

    app.include_router(public_router)
    app.include_router(router)
    app.include_router(connect_router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": APP_VERSION}

    @app.get("/llms.txt", include_in_schema=False, response_class=Response)
    async def llms_txt() -> Response:
        return Response(
            content=LLM_GUIDE,
            media_type="text/markdown",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/", include_in_schema=False, response_class=FileResponse)
    async def landing() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    return app
