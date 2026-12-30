from __future__ import annotations

import hmac
from datetime import datetime, timezone
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .ai_settings import ai_settings_status, save_ai_settings
from .agent import AgentService
from .attachments import delete_attachment, load_attachment, load_attachments, store_attachment
from .browser import BrowserService
from .browsers import get_engine
from .config import Settings
from .connection import BrowserConnection, SshTunnelConfig
from .db import AgentTaskRow, Store, TestJobRow, WatcherRow
from .desktop import current_vnc_password, set_vnc_auth, vnc_auth_enabled
from .errors import AppError
from .llm_guide import LLM_GUIDE
from .schemas import (
    AgentAttachmentOut,
    AgentTaskCreate,
    AgentTaskListResponse,
    AgentTaskOut,
    AttachmentListResponse,
    AiSettingsStatus,
    AiSettingsUpdate,
    BrowserCommand,
    BrowserCommandResponse,
    BrowserConnectionStatus,
    BrowserConnectionUpdate,
    BrowserStatus,
    BrowserEngineUpdate,
    COMMAND_NAMES,
    PageContent,
    PagesResponse,
    TestArtifactOut,
    TestAttemptOut,
    TestJobCreate,
    TestJobListResponse,
    TestJobOut,
    VncAuthStatus,
    VncAuthUpdate,
    WatchEventListResponse,
    WatchEventOut,
    WatcherCreate,
    WatcherDeleteResponse,
    WatcherListResponse,
    WatcherObservationOut,
    WatcherOut,
    WatcherTarget,
    WatcherUpdate,
)
from .testlab import TestService
from .watchers import WatcherService

public_router = APIRouter(prefix="/v1")
router = APIRouter(prefix="/v1")
_bearer = HTTPBearer(auto_error=False, description="The deployment API token")


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _store(request: Request) -> Store:
    return request.app.state.store


def _browser(request: Request) -> BrowserService:
    return request.app.state.browser


def _agents(request: Request) -> AgentService:
    return request.app.state.agents


def _tests(request: Request) -> TestService:
    return request.app.state.tests


def _watchers(request: Request) -> WatcherService:
    return request.app.state.watchers


def _browser_status_out(state: dict[str, Any]) -> BrowserStatus:
    return BrowserStatus(
        browser_running=state["browser_running"],
        browser_busy=state["browser_busy"],
        active_page_id=state["active_page_id"],
        pages=state["pages"],
        user_files_root=state.get("user_files_root"),
        commands=COMMAND_NAMES,
        engine=state["engine"],
        engines=state["engines"],
        connection=state.get("connection"),
    )


async def require_auth(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> None:
    token = credentials.credentials if credentials and credentials.scheme.lower() == "bearer" else None
    if not token and x_api_key:
        token = x_api_key.strip()
    if not token:
        raise AppError(
            "unauthorized",
            "Send Authorization: Bearer <API token> (or X-API-Key).",
            status_code=401,
        )
    if not hmac.compare_digest(token, _settings(request).api_token.get_secret_value()):
        raise AppError("unauthorized", "The API token is not valid.", status_code=401)


router.dependencies.append(Depends(require_auth))


def _dt(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, timezone.utc) if value is not None else None


def _agent_out(row: AgentTaskRow) -> AgentTaskOut:
    return AgentTaskOut(
        id=row.id,
        status=row.status,
        stage=row.stage,
        input=row.input_text,
        response=row.response,
        error=row.error,
        steps=row.steps,
        usage=row.usage,
        page_id=row.page_id,
        conversation_id=row.conversation_id,
        attachments=[_attachment_out(item) for item in (row.attachments or [])],
        max_steps=row.max_steps,
        timeout_seconds=row.timeout_seconds,
        created_at=_dt(row.created_at),  # type: ignore[arg-type]
        started_at=_dt(row.started_at),
        finished_at=_dt(row.finished_at),
    )


def _attachment_out(metadata: dict[str, Any]) -> AgentAttachmentOut:
    return AgentAttachmentOut(
        id=str(metadata["id"]),
        name=str(metadata.get("name") or "file"),
        content_type=str(metadata.get("content_type") or "application/octet-stream"),
        size=int(metadata.get("size") or 0),
        kind=str(metadata.get("kind") or "file"),
        width=metadata.get("width"),
        height=metadata.get("height"),
        url=f"/v1/attachments/{quote(str(metadata['id']), safe='')}",
    )


def _test_out(row: TestJobRow) -> TestJobOut:
    attempts: list[TestAttemptOut] = []
    for attempt in row.attempts or []:
        artifacts = [
            TestArtifactOut(
                path=str(artifact.get("path", "")),
                url=f"/v1/tests/{row.id}/artifacts/{quote(str(artifact.get('path', '')), safe='/')}",
                content_type=str(artifact.get("content_type", "application/octet-stream")),
                size=artifact.get("size"),
            )
            for artifact in attempt.get("artifacts", [])
        ]
        attempts.append(
            TestAttemptOut(
                attempt=int(attempt.get("attempt", 0)),
                status=str(attempt.get("status", "failed")),
                exit_code=attempt.get("exit_code"),
                duration_seconds=attempt.get("duration_seconds"),
                output=str(attempt.get("output") or ""),
                code=str(attempt.get("code") or ""),
                artifacts=artifacts,
            )
        )
    return TestJobOut(
        id=row.id,
        name=row.name,
        url=row.url,
        goal=row.goal,
        context=row.context,
        browser=row.browser,
        max_attempts=row.max_attempts,
        status=row.status,
        stage=row.stage,
        code=row.code,
        error=row.error,
        attempts=attempts,
        created_at=_dt(row.created_at),  # type: ignore[arg-type]
        started_at=_dt(row.started_at),
        finished_at=_dt(row.finished_at),
    )


def _watcher_out(row: WatcherRow) -> WatcherOut:
    return WatcherOut(
        id=row.id,
        name=row.name,
        url=row.url,
        url_pattern=row.url_pattern,
        extractor=row.extractor,
        operator=row.operator,
        interval_seconds=row.interval_seconds,
        refresh_seconds=row.refresh_seconds,
        cooldown_seconds=row.cooldown_seconds,
        enabled=bool(row.enabled),
        status=row.status,
        status_detail=row.status_detail,
        last_error=row.last_error,
        last_value=row.last_value,
        has_baseline=bool(row.has_baseline),
        last_page_url=row.last_page_url,
        last_page_title=row.last_page_title,
        last_checked_at=_dt(row.last_checked_at),
        last_loaded_at=_dt(row.last_loaded_at),
        last_event_at=_dt(row.last_event_at),
        revision=row.revision,
        created_at=_dt(row.created_at),  # type: ignore[arg-type]
        updated_at=_dt(row.updated_at),  # type: ignore[arg-type]
    )


def _watch_event_out(event: dict[str, Any]) -> WatchEventOut:
    return WatchEventOut(
        id=event["id"],
        watcher_id=event["watcher_id"],
        operator=event["operator"],
        previous=event["previous"],
        current=event["current"],
        page_url=event["page_url"],
        page_title=event["page_title"],
        observed_at=_dt(event["observed_at"]),  # type: ignore[arg-type]
    )


def _validate_http_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise AppError("invalid_input", f"Invalid URL: {exc}", status_code=422) from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError("invalid_input", "url must be an absolute http(s) URL.", status_code=422)
    if parsed.username or parsed.password:
        raise AppError("invalid_input", "url must not contain credentials.", status_code=422)


def _validate_agent_input(settings: Settings, payload: AgentTaskCreate) -> tuple[str, int, float]:
    input_text = payload.input.strip()
    if not input_text:
        raise AppError("invalid_input", "input must not be blank.", status_code=422)
    if len(input_text) > settings.max_agent_input_chars:
        raise AppError(
            "input_too_long",
            f"input is limited to {settings.max_agent_input_chars} characters.",
            status_code=422,
        )
    if payload.max_steps is not None and payload.max_steps > settings.agent_max_steps:
        raise AppError(
            "max_steps_exceeded",
            f"max_steps is limited to {settings.agent_max_steps} on this deployment.",
            status_code=422,
        )
    if payload.timeout_seconds is not None and payload.timeout_seconds > settings.agent_timeout_seconds:
        raise AppError(
            "timeout_exceeded",
            f"timeout_seconds is limited to {settings.agent_timeout_seconds:g} on this deployment.",
            status_code=422,
        )
    return (
        input_text,
        payload.max_steps or settings.agent_max_steps,
        float(payload.timeout_seconds or settings.agent_timeout_seconds),
    )


def _validate_test_input(
    settings: Settings,
    payload: TestJobCreate,
) -> tuple[str | None, str, str, str | None, int, str]:
    _validate_http_url(payload.url)
    goal = payload.goal.strip()
    if not goal:
        raise AppError("invalid_input", "goal must not be blank.", status_code=422)
    if len(goal) > settings.max_test_goal_chars:
        raise AppError("goal_too_long", "goal is too long.", status_code=422)
    context = payload.context.strip() if payload.context else None
    if context and len(context) > settings.max_test_context_chars:
        raise AppError("context_too_long", "context is too long.", status_code=422)
    name = payload.name.strip() if payload.name else None
    attempts = payload.max_attempts or settings.test_max_attempts
    if attempts > settings.test_max_attempts:
        raise AppError(
            "max_attempts_exceeded",
            f"max_attempts is limited to {settings.test_max_attempts} on this deployment.",
            status_code=422,
        )
    browser = payload.browser.strip().lower() or "chromium"
    try:
        get_engine(browser)
    except ValueError as exc:
        raise AppError("invalid_input", str(exc), status_code=422) from None
    return name or None, payload.url.strip(), goal, context or None, attempts, browser


@public_router.get(
    "/llm-guide",
    response_class=Response,
    responses={200: {"content": {"text/markdown": {}}}},
    summary="Instructions for LLM clients",
)
async def llm_guide() -> Response:
    return Response(
        content=LLM_GUIDE,
        media_type="text/markdown",
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/desktop")
async def desktop_info(settings: Annotated[Settings, Depends(_settings)]) -> dict[str, Any]:
    return {
        "desktop_url": "/vnc/vnc.html?autoconnect=true&resize=scale",
        "api_docs_url": "/docs",
        "llm_guide_url": "/llms.txt",
        "vnc_auth_enabled": vnc_auth_enabled(settings),
        "vnc_password": current_vnc_password(settings),
        "vnc_password_management": "PUT /v1/desktop/vnc with password or disabled=true.",
    }


@router.put("/desktop/vnc", response_model=VncAuthStatus)
async def update_desktop_vnc(
    payload: VncAuthUpdate,
    settings: Annotated[Settings, Depends(_settings)],
) -> VncAuthStatus:
    enabled = await set_vnc_auth(
        settings,
        password=payload.password,
        disabled=payload.disabled,
    )
    return VncAuthStatus(vnc_auth_enabled=enabled)


@router.get("/browser", response_model=BrowserStatus)
async def browser_status(browser: Annotated[BrowserService, Depends(_browser)]) -> BrowserStatus:
    return _browser_status_out(await browser.status())


@router.get("/browser/connection", response_model=BrowserConnectionStatus)
async def browser_connection_status(
    browser: Annotated[BrowserService, Depends(_browser)],
) -> BrowserConnectionStatus:
    return BrowserConnectionStatus(**browser.connection_status())


@router.put("/browser/connection", response_model=BrowserConnectionStatus)
async def browser_connection_update(
    payload: BrowserConnectionUpdate,
    store: Annotated[Store, Depends(_store)],
    browser: Annotated[BrowserService, Depends(_browser)],
) -> BrowserConnectionStatus:
    if await store.count_active_agent_tasks() > 0:
        raise AppError(
            "task_busy",
            "Agent tasks are queued or running. Change the browser connection after they finish.",
            status_code=409,
        )
    ssh = None
    if payload.ssh_tunnel is not None:
        ssh = SshTunnelConfig(
            host=payload.ssh_tunnel.host,
            username=payload.ssh_tunnel.username,
            port=payload.ssh_tunnel.port,
            local_port=payload.ssh_tunnel.local_port,
            remote_host=payload.ssh_tunnel.remote_host,
            remote_port=payload.ssh_tunnel.remote_port,
        )
    view = await browser.update_connection(
        BrowserConnection(mode=payload.mode, cdp_url=payload.cdp_url, ssh=ssh),
        private_key=payload.ssh_tunnel.private_key if payload.ssh_tunnel else None,
        known_hosts=payload.ssh_tunnel.known_hosts if payload.ssh_tunnel else None,
    )
    return BrowserConnectionStatus(**view)


@router.get("/ai", response_model=AiSettingsStatus)
async def get_ai_settings(
    settings: Annotated[Settings, Depends(_settings)],
) -> AiSettingsStatus:
    return AiSettingsStatus(**ai_settings_status(settings))


@router.put("/ai", response_model=AiSettingsStatus)
async def update_ai_settings(
    payload: AiSettingsUpdate,
    settings: Annotated[Settings, Depends(_settings)],
) -> AiSettingsStatus:
    return AiSettingsStatus(
        **save_ai_settings(
            settings,
            base_url=payload.base_url,
            model=payload.model,
            api_key=payload.api_key,
        )
    )


@router.post("/browser/start", response_model=BrowserStatus)
async def browser_start(browser: Annotated[BrowserService, Depends(_browser)]) -> BrowserStatus:
    await browser.start_browser()
    return _browser_status_out(await browser.status())


@router.put("/browser/engine", response_model=BrowserStatus)
async def browser_engine_update(
    payload: BrowserEngineUpdate,
    store: Annotated[Store, Depends(_store)],
    browser: Annotated[BrowserService, Depends(_browser)],
) -> BrowserStatus:
    if await store.count_active_agent_tasks() > 0:
        raise AppError(
            "task_busy",
            "Agent tasks are queued or running. Switch browsers after they finish.",
            status_code=409,
        )
    await browser.change_engine(payload.engine)
    return _browser_status_out(await browser.status())


@router.get("/browser/pages", response_model=PagesResponse)
async def browser_pages(
    browser: Annotated[BrowserService, Depends(_browser)],
) -> PagesResponse:
    active, pages = await browser.pages()
    return PagesResponse(browser_running=True, active_page_id=active, pages=pages)


@router.get("/browser/pages/{page_id}", response_model=PageContent)
async def browser_page(
    page_id: Annotated[int, Path(ge=0)],
    browser: Annotated[BrowserService, Depends(_browser)],
    max_chars: Annotated[int | None, Query(ge=1_000, le=1_000_000)] = None,
) -> PageContent:
    return await browser.page_content(page_id, max_chars)


@router.get(
    "/browser/screenshot",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def browser_screenshot(
    browser: Annotated[BrowserService, Depends(_browser)],
    full_page: Annotated[bool, Query()] = False,
    page_id: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    image, page = await browser.screenshot(page_id, full_page)
    return Response(
        content=image,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'inline; filename="screenshot.png"',
            "X-Page-Id": str(page.page_id),
        },
    )


@router.get("/browser/screenshots/{screenshot_id}")
async def browser_saved_screenshot(
    screenshot_id: str,
    browser: Annotated[BrowserService, Depends(_browser)],
) -> FileResponse:
    return FileResponse(browser.screenshot_path(screenshot_id), media_type="image/png")


@router.post("/browser/commands", response_model=BrowserCommandResponse)
async def browser_command(
    command: BrowserCommand,
    browser: Annotated[BrowserService, Depends(_browser)],
) -> BrowserCommandResponse:
    outcome = await browser.run_command(command)
    return BrowserCommandResponse(command=command.command, result=outcome.result, page=outcome.page)


@router.post("/watchers/preview", response_model=WatcherObservationOut)
async def preview_watcher(
    payload: WatcherTarget,
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherObservationOut:
    return WatcherObservationOut(**await watchers.preview(payload))


@router.post(
    "/watchers",
    response_model=WatcherOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_watcher(
    payload: WatcherCreate,
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherOut:
    return _watcher_out(await watchers.create(payload))


@router.get("/watchers", response_model=WatcherListResponse)
async def list_watchers(
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherListResponse:
    return WatcherListResponse(watchers=[_watcher_out(row) for row in await watchers.list()])


@router.get("/watchers/{watcher_id}", response_model=WatcherOut)
async def get_watcher(
    watcher_id: str,
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherOut:
    return _watcher_out(await watchers.get(watcher_id))


@router.patch("/watchers/{watcher_id}", response_model=WatcherOut)
async def update_watcher(
    watcher_id: str,
    payload: WatcherUpdate,
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherOut:
    return _watcher_out(await watchers.update(watcher_id, payload))


@router.delete("/watchers/{watcher_id}", response_model=WatcherDeleteResponse)
async def delete_watcher(
    watcher_id: str,
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherDeleteResponse:
    deleted = await watchers.delete(watcher_id)
    return WatcherDeleteResponse(id=watcher_id, deleted=deleted)


@router.post("/watchers/{watcher_id}/test", response_model=WatcherObservationOut)
async def test_watcher(
    watcher_id: str,
    watchers: Annotated[WatcherService, Depends(_watchers)],
) -> WatcherObservationOut:
    row = await watchers.require(watcher_id)
    target = WatcherTarget(
        url=row.url,
        url_pattern=row.url_pattern,
        extractor=row.extractor,
    )
    return WatcherObservationOut(**await watchers.preview(target))


@router.get("/watch-events", response_model=WatchEventListResponse)
async def list_watch_events(
    watchers: Annotated[WatcherService, Depends(_watchers)],
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    watcher_id: Annotated[str | None, Query()] = None,
) -> WatchEventListResponse:
    events, next_after, has_more = await watchers.events(
        after=after,
        limit=limit,
        watcher_id=watcher_id,
    )
    return WatchEventListResponse(
        events=[_watch_event_out(event) for event in events],
        next_after=next_after,
        has_more=has_more,
    )


@router.post(
    "/attachments",
    response_model=AttachmentListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachments(
    files: Annotated[list[UploadFile], File(...)],
    settings: Annotated[Settings, Depends(_settings)],
) -> AttachmentListResponse:
    if not files:
        raise AppError("no_files", "At least one file is required.", status_code=422)
    if len(files) > settings.attachment_max_count:
        raise AppError(
            "too_many_attachments",
            f"At most {settings.attachment_max_count} files can be uploaded at once.",
            status_code=422,
        )

    stored: list[dict[str, Any]] = []
    total = 0
    try:
        for upload in files:
            try:
                filename = upload.filename or "file"
                data = await upload.read(settings.attachment_max_bytes + 1)
            finally:
                await upload.close()
            if len(data) > settings.attachment_max_bytes:
                raise AppError(
                    "attachment_too_large",
                    f"Each attachment is limited to {settings.attachment_max_bytes // (1024 * 1024)} MB.",
                    status_code=413,
                )
            total += len(data)
            if total > settings.attachment_max_total_bytes:
                raise AppError(
                    "attachments_too_large",
                    f"One message can carry at most {settings.attachment_max_total_bytes // (1024 * 1024)} MB of files.",
                    status_code=413,
                )
            stored.append(
                store_attachment(
                    settings,
                    filename=filename,
                    content_type=upload.content_type,
                    data=data,
                )
            )
    except Exception:
        for metadata in stored:
            delete_attachment(settings, str(metadata["id"]))
        raise
    return AttachmentListResponse(
        attachments=[_attachment_out(metadata) for metadata in stored]
    )


@router.get("/attachments/{attachment_id}")
async def get_attachment(
    attachment_id: str,
    settings: Annotated[Settings, Depends(_settings)],
) -> FileResponse:
    metadata = load_attachment(settings, attachment_id)
    return FileResponse(
        metadata["path"],
        media_type=str(metadata.get("content_type") or "application/octet-stream"),
        filename=str(metadata.get("name") or "file"),
        content_disposition_type="inline" if metadata.get("kind") == "image" else "attachment",
    )


@router.post("/agent/tasks", response_model=AgentTaskOut, status_code=status.HTTP_202_ACCEPTED)
async def create_agent_task(
    payload: AgentTaskCreate,
    settings: Annotated[Settings, Depends(_settings)],
    agents: Annotated[AgentService, Depends(_agents)],
) -> AgentTaskOut:
    input_text, max_steps, timeout_seconds = _validate_agent_input(settings, payload)
    attachments = load_attachments(settings, payload.attachment_ids)
    row = await agents.submit(
        input_text,
        max_steps,
        timeout_seconds,
        page_id=payload.page_id,
        conversation_id=payload.conversation_id,
        attachments=attachments,
    )
    return _agent_out(row)


@router.get("/agent/tasks", response_model=AgentTaskListResponse)
async def list_agent_tasks(
    store: Annotated[Store, Depends(_store)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    conversation_id: Annotated[
        str | None,
        Query(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
    ] = None,
) -> AgentTaskListResponse:
    rows = await store.list_agent_tasks(limit, conversation_id=conversation_id)
    return AgentTaskListResponse(tasks=[_agent_out(row) for row in rows])


@router.get("/agent/tasks/{task_id}", response_model=AgentTaskOut)
async def get_agent_task(
    task_id: str,
    store: Annotated[Store, Depends(_store)],
) -> AgentTaskOut:
    row = await store.get_agent_task(task_id)
    if row is None:
        raise AppError("not_found", "Agent task was not found.", status_code=404)
    return _agent_out(row)


@router.post("/agent/tasks/{task_id}/cancel", response_model=AgentTaskOut)
async def cancel_agent_task(
    task_id: str,
    agents: Annotated[AgentService, Depends(_agents)],
) -> AgentTaskOut:
    row = await agents.cancel(task_id)
    return _agent_out(row)


@router.post("/tests", response_model=TestJobOut, status_code=status.HTTP_202_ACCEPTED)
async def create_test_job(
    payload: TestJobCreate,
    settings: Annotated[Settings, Depends(_settings)],
    tests: Annotated[TestService, Depends(_tests)],
) -> TestJobOut:
    name, url, goal, context, max_attempts, browser = _validate_test_input(settings, payload)
    row = await tests.submit(
        name=name,
        url=url,
        goal=goal,
        context=context,
        max_attempts=max_attempts,
        browser=browser,
    )
    return _test_out(row)


@router.get("/tests", response_model=TestJobListResponse)
async def list_test_jobs(
    store: Annotated[Store, Depends(_store)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> TestJobListResponse:
    rows = await store.list_test_jobs(limit)
    return TestJobListResponse(tests=[_test_out(row) for row in rows])


@router.get("/tests/{job_id}", response_model=TestJobOut)
async def get_test_job(
    job_id: str,
    store: Annotated[Store, Depends(_store)],
) -> TestJobOut:
    row = await store.get_test_job(job_id)
    if row is None:
        raise AppError("not_found", "Test job was not found.", status_code=404)
    return _test_out(row)


@router.get("/tests/{job_id}/artifacts/{artifact_path:path}")
async def test_artifact(
    job_id: str,
    artifact_path: str,
    store: Annotated[Store, Depends(_store)],
    tests: Annotated[TestService, Depends(_tests)],
) -> FileResponse:
    if await store.get_test_job(job_id) is None:
        raise AppError("not_found", "Test job was not found.", status_code=404)
    path = tests.artifact_path(job_id, artifact_path)
    return FileResponse(path)
