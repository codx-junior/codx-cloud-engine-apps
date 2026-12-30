from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentTaskCreate(StrictModel):
    input: str = Field(min_length=1)
    max_steps: int | None = Field(default=None, ge=1, le=500)
    timeout_seconds: float | None = Field(default=None, gt=0, le=7_200)
    page_id: int | None = Field(default=None, ge=0)
    conversation_id: str | None = Field(
        default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    attachment_ids: list[
        Annotated[str, Field(pattern=r"^att_[A-Za-z0-9_-]{8,80}$")]
    ] = Field(default_factory=list, max_length=50)


class AgentAttachmentOut(BaseModel):
    id: str
    name: str
    content_type: str
    size: int
    kind: str
    width: int | None = None
    height: int | None = None
    url: str


class AttachmentListResponse(BaseModel):
    attachments: list[AgentAttachmentOut]


class AgentTaskOut(BaseModel):
    id: str
    status: str
    stage: str | None
    input: str
    response: str | None
    error: str | None
    steps: int | None
    usage: dict[str, Any] | None
    page_id: int | None
    conversation_id: str | None
    attachments: list[AgentAttachmentOut]
    max_steps: int
    timeout_seconds: float
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AgentTaskListResponse(BaseModel):
    tasks: list[AgentTaskOut]


class TestJobCreate(StrictModel):
    name: str | None = Field(default=None, max_length=200)
    url: str = Field(min_length=1, max_length=4_096)
    goal: str = Field(min_length=1, max_length=8_000)
    context: str | None = Field(default=None, max_length=20_000)
    max_attempts: int | None = Field(default=None, ge=1, le=5)
    browser: str = Field(default="chromium", min_length=1, max_length=32)


class TestArtifactOut(BaseModel):
    path: str
    url: str
    content_type: str
    size: int | None


class TestAttemptOut(BaseModel):
    attempt: int
    status: str
    exit_code: int | None
    duration_seconds: float | None
    output: str
    code: str
    artifacts: list[TestArtifactOut]


class TestJobOut(BaseModel):
    id: str
    name: str | None
    url: str
    goal: str
    context: str | None
    browser: str
    max_attempts: int
    status: str
    stage: str | None
    code: str | None
    error: str | None
    attempts: list[TestAttemptOut]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TestJobListResponse(BaseModel):
    tests: list[TestJobOut]


class PageInfo(BaseModel):
    page_id: int
    url: str
    title: str
    active: bool


class LinkInfo(BaseModel):
    text: str
    href: str


class PageContent(BaseModel):
    page_id: int
    url: str
    title: str
    text: str
    text_length: int
    truncated: bool
    links: list[LinkInfo]


class BrowserEngineInfo(BaseModel):
    id: str
    label: str
    available: bool
    supports_agent: bool


class SshTunnelStatus(BaseModel):
    configured: bool
    running: bool
    host: str
    port: int
    username: str
    local_port: int
    local_url: str
    remote_host: str
    remote_port: int
    has_private_key: bool
    host_key_verification: str
    error: str = ""


class ConnectorStatus(BaseModel):
    enabled: bool = True
    running: bool = False
    control_connected: bool = False
    port: int = 9333
    mode: str = "browser"
    proxy_port: int = 9334
    proxy_running: bool = False
    streams: int = 0
    pending: int = 0
    error: str = ""
    activity: str = ""


class BrowserConnectionStatus(BaseModel):
    mode: str
    external: bool
    cdp_url: str = ""
    effective_cdp_url: str = ""
    browser_running: bool = False
    ssh_available: bool = True
    ssh_tunnel: SshTunnelStatus | None = None
    connector: ConnectorStatus | None = None


class BrowserStatus(BaseModel):
    browser_running: bool
    browser_busy: bool
    active_page_id: int | None
    pages: list[PageInfo]
    user_files_root: str | None = None
    commands: list[str]
    engine: str
    engines: list[BrowserEngineInfo]
    connection: BrowserConnectionStatus | None = None


class BrowserEngineUpdate(StrictModel):
    engine: str = Field(min_length=1, max_length=40)


class SshTunnelUpdate(StrictModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=22, ge=1, le=65_535)
    username: str = Field(min_length=1, max_length=128)
    private_key: str | None = None
    known_hosts: str | None = None
    local_port: int = Field(default=9222, ge=1_024, le=65_535)
    remote_host: str = Field(default="127.0.0.1", min_length=1, max_length=255)
    remote_port: int = Field(default=9222, ge=1, le=65_535)


class BrowserConnectionUpdate(StrictModel):
    mode: Literal["managed", "external"]
    cdp_url: str = Field(default="", max_length=4_096)
    ssh_tunnel: SshTunnelUpdate | None = None


class AiSettingsUpdate(StrictModel):
    base_url: str = Field(min_length=1)
    model: str = Field(min_length=1)
    api_key: str | None = None


class AiSettingsStatus(BaseModel):
    base_url: str
    model: str
    api_key_configured: bool
    source: str


class VncAuthUpdate(StrictModel):
    password: str | None = Field(
        default=None,
        min_length=6,
        max_length=8,
        pattern=r"^[A-Za-z0-9]+$",
    )
    disabled: bool = False


class VncAuthStatus(BaseModel):
    vnc_auth_enabled: bool


class PagesResponse(BaseModel):
    browser_running: bool
    active_page_id: int | None
    pages: list[PageInfo]


class BrowserCommandBase(StrictModel):
    page_id: int | None = Field(default=None, ge=0, description="Target tab; defaults to the active tab.")
    timeout_ms: int | None = Field(default=None, ge=100, le=300_000)


class GotoCommand(BrowserCommandBase):
    command: Literal["goto"]
    url: str = Field(min_length=1, max_length=8_192)
    wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] = "domcontentloaded"


class ClickCommand(BrowserCommandBase):
    command: Literal["click"]
    selector: str = Field(min_length=1, max_length=4_000)
    button: Literal["left", "right", "middle"] = "left"
    click_count: int = Field(default=1, ge=1, le=3)


class FillCommand(BrowserCommandBase):
    command: Literal["fill"]
    selector: str = Field(min_length=1, max_length=4_000)
    value: str = Field(max_length=100_000)


class TypeCommand(BrowserCommandBase):
    command: Literal["type"]
    selector: str = Field(min_length=1, max_length=4_000)
    text: str = Field(max_length=20_000)
    delay_ms: int = Field(default=0, ge=0, le=1_000)


class PressCommand(BrowserCommandBase):
    command: Literal["press"]
    key: str = Field(min_length=1, max_length=64)
    selector: str | None = Field(default=None, max_length=4_000)


class HoverCommand(BrowserCommandBase):
    command: Literal["hover"]
    selector: str = Field(min_length=1, max_length=4_000)


class SelectOptionCommand(BrowserCommandBase):
    command: Literal["select_option"]
    selector: str = Field(min_length=1, max_length=4_000)
    values: list[str] = Field(min_length=1, max_length=100)


class CheckCommand(BrowserCommandBase):
    command: Literal["check"]
    selector: str = Field(min_length=1, max_length=4_000)


class UncheckCommand(BrowserCommandBase):
    command: Literal["uncheck"]
    selector: str = Field(min_length=1, max_length=4_000)


class WaitForCommand(BrowserCommandBase):
    command: Literal["wait_for"]
    selector: str = Field(min_length=1, max_length=4_000)
    state: Literal["attached", "detached", "visible", "hidden"] = "visible"


class WaitCommand(BrowserCommandBase):
    command: Literal["wait"]
    ms: int = Field(ge=1, le=30_000)


class GoBackCommand(BrowserCommandBase):
    command: Literal["go_back"]
    wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] = "domcontentloaded"


class GoForwardCommand(BrowserCommandBase):
    command: Literal["go_forward"]
    wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] = "domcontentloaded"


class ReloadCommand(BrowserCommandBase):
    command: Literal["reload"]
    wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] = "domcontentloaded"


class NewTabCommand(BrowserCommandBase):
    command: Literal["new_tab"]
    url: str | None = Field(default=None, max_length=8_192)
    wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] = "domcontentloaded"


class CloseTabCommand(BrowserCommandBase):
    command: Literal["close_tab"]


class SwitchTabCommand(BrowserCommandBase):
    command: Literal["switch_tab"]
    page_id: int = Field(ge=0)


class ScreenshotCommand(BrowserCommandBase):
    command: Literal["screenshot"]
    full_page: bool = False


class ReadPageCommand(BrowserCommandBase):
    command: Literal["read_page"]
    max_chars: int | None = Field(default=None, ge=1_000, le=1_000_000)


BrowserCommand = Annotated[
    GotoCommand
    | ClickCommand
    | FillCommand
    | TypeCommand
    | PressCommand
    | HoverCommand
    | SelectOptionCommand
    | CheckCommand
    | UncheckCommand
    | WaitForCommand
    | WaitCommand
    | GoBackCommand
    | GoForwardCommand
    | ReloadCommand
    | NewTabCommand
    | CloseTabCommand
    | SwitchTabCommand
    | ScreenshotCommand
    | ReadPageCommand,
    Field(discriminator="command"),
]


class BrowserCommandResponse(BaseModel):
    command: str
    result: dict[str, Any] = Field(default_factory=dict)
    page: PageInfo | None = None


COMMAND_NAMES = [
    "goto",
    "click",
    "fill",
    "type",
    "press",
    "hover",
    "select_option",
    "check",
    "uncheck",
    "wait_for",
    "wait",
    "go_back",
    "go_forward",
    "reload",
    "new_tab",
    "close_tab",
    "switch_tab",
    "screenshot",
    "read_page",
]


def _watcher_url(value: str) -> str:
    text = value.strip()
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise ValueError(f"Invalid URL: {exc}") from None
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Watcher URLs must use http:// or https://")
    if not parsed.hostname:
        raise ValueError("The watcher URL has no hostname")
    if parsed.username or parsed.password:
        raise ValueError("Watcher URLs with embedded credentials are not allowed")
    return text


def _watcher_pattern(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        re.compile(text)
    except re.error as exc:
        raise ValueError(f"url_pattern is not a valid regular expression: {exc}") from None
    return text


class CssExtractor(StrictModel):
    type: Literal["css"]
    selector: str = Field(min_length=1, max_length=2_000)
    as_: Literal["text", "html", "value", "attribute", "count", "exists"] = Field(
        default="text", alias="as"
    )
    attribute: str | None = Field(default=None, min_length=1, max_length=200)
    all: bool = False

    @model_validator(mode="after")
    def _attribute_required(self) -> "CssExtractor":
        if self.as_ == "attribute" and not self.attribute:
            raise ValueError("attribute is required when as is 'attribute'")
        return self


class ExpressionExtractor(StrictModel):
    type: Literal["expression"]
    expression: str = Field(min_length=1, max_length=8_000)

    @field_validator("expression")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("expression must not be blank")
        return value


WatcherExtractor = Annotated[
    CssExtractor | ExpressionExtractor,
    Field(discriminator="type"),
]
WatcherOperator = Literal[
    "changed",
    "increased",
    "decreased",
    "became_true",
    "became_false",
]


class WatcherTarget(StrictModel):
    url: str = Field(min_length=1, max_length=8_192)
    url_pattern: str | None = Field(default=None, max_length=512)
    extractor: WatcherExtractor

    @field_validator("url")
    @classmethod
    def _url_allowed(cls, value: str) -> str:
        return _watcher_url(value)

    @field_validator("url_pattern")
    @classmethod
    def _valid_pattern(cls, value: str | None) -> str | None:
        return _watcher_pattern(value)


class WatcherCreate(WatcherTarget):
    name: str = Field(min_length=1, max_length=120)
    operator: WatcherOperator = "changed"
    interval_seconds: float = Field(default=30, ge=1, le=3_600)
    refresh_seconds: float | None = Field(default=None, ge=5, le=86_400)
    cooldown_seconds: float = Field(default=0, ge=0, le=604_800)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        text = " ".join(value.split())
        if not text:
            raise ValueError("name must not be blank")
        return text


class WatcherUpdate(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    url: str | None = Field(default=None, min_length=1, max_length=8_192)
    url_pattern: str | None = Field(default=None, max_length=512)
    extractor: WatcherExtractor | None = None
    operator: WatcherOperator | None = None
    interval_seconds: float | None = Field(default=None, ge=1, le=3_600)
    refresh_seconds: float | None = Field(default=None, ge=5, le=86_400)
    cooldown_seconds: float | None = Field(default=None, ge=0, le=604_800)
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = " ".join(value.split())
        if not text:
            raise ValueError("name must not be blank")
        return text

    @field_validator("url")
    @classmethod
    def _url_allowed(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _watcher_url(value)

    @field_validator("url_pattern")
    @classmethod
    def _valid_pattern(cls, value: str | None) -> str | None:
        return _watcher_pattern(value)

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "WatcherUpdate":
        for field in (
            "name",
            "url",
            "extractor",
            "operator",
            "interval_seconds",
            "cooldown_seconds",
            "enabled",
        ):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class WatcherOut(BaseModel):
    id: str
    name: str
    url: str
    url_pattern: str | None
    extractor: WatcherExtractor
    operator: WatcherOperator
    interval_seconds: float
    refresh_seconds: float | None
    cooldown_seconds: float
    enabled: bool
    status: str
    status_detail: str | None
    last_error: str | None
    last_value: Any
    has_baseline: bool
    last_page_url: str | None
    last_page_title: str | None
    last_checked_at: datetime | None
    last_loaded_at: datetime | None
    last_event_at: datetime | None
    revision: int
    created_at: datetime
    updated_at: datetime


class WatcherListResponse(BaseModel):
    watchers: list[WatcherOut]


class WatcherDeleteResponse(BaseModel):
    id: str
    deleted: bool


class WatcherObservationOut(BaseModel):
    page_url: str
    page_title: str
    available: bool
    value: Any
    error: str | None


class WatchEventOut(BaseModel):
    id: int
    watcher_id: str
    operator: WatcherOperator
    previous: Any
    current: Any
    page_url: str
    page_title: str
    observed_at: datetime


class WatchEventListResponse(BaseModel):
    events: list[WatchEventOut]
    next_after: int
    has_more: bool
