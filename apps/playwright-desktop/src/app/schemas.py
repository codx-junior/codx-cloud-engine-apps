from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentTaskCreate(StrictModel):
    input: str = Field(min_length=1)
    max_steps: int | None = Field(default=None, ge=1, le=500)
    timeout_seconds: float | None = Field(default=None, gt=0, le=7_200)
    page_id: int | None = Field(default=None, ge=0)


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


class BrowserStatus(BaseModel):
    browser_running: bool
    browser_busy: bool
    active_page_id: int | None
    pages: list[PageInfo]
    commands: list[str]
    engine: str
    engines: list[BrowserEngineInfo]


class BrowserEngineUpdate(StrictModel):
    engine: str = Field(min_length=1, max_length=40)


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
