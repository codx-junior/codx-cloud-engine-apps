from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

USER_FILES_ROOT = "/mnt/user-volume"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Public API.
    api_token: SecretStr = Field(min_length=16)
    public_url: str | None = None
    max_agent_input_chars: int = Field(default=20_000, ge=1, le=200_000)
    max_test_goal_chars: int = Field(default=8_000, ge=1, le=100_000)
    max_test_context_chars: int = Field(default=20_000, ge=0, le=200_000)
    max_pending_jobs: int = Field(default=100, ge=1, le=10_000)

    # Standard OpenAI-compatible provider settings.
    ai_base_url: str
    ai_api_key: SecretStr
    ai_model: str = Field(min_length=1)
    ai_max_tokens: int = Field(default=8192, ge=256, le=131_072)
    agent_llm_timeout_seconds: float = Field(default=120, gt=0, le=1_800)
    agent_llm_max_retries: int = Field(default=2, ge=0, le=10)

    # Paths.
    data_dir: Path = Path("/var/lib/cj-playwright-desktop/data")
    tests_dir: Path = Path("/var/lib/cj-playwright-desktop/tests")
    test_runner_user: str = "cj-playwright-runner"
    test_runner_command: str = "/opt/cj-playwright-desktop/bin/run-test"
    vnc_auth_helper: str = "/opt/cj-playwright-desktop/bin/set-vnc-auth"
    vnc_auth_disabled_file: Path = Path("/etc/cj-playwright-desktop/vnc-auth-disabled")

    # Agent tasks.
    agent_max_concurrent_tasks: int = Field(default=4, ge=1, le=20)
    agent_max_steps: int = Field(default=60, ge=1, le=500)
    agent_timeout_seconds: float = Field(default=600, gt=0, le=7_200)
    agent_max_failures: int = Field(default=3, ge=1, le=20)
    agent_context_tasks: int = Field(default=3, ge=0, le=20)
    agent_context_chars: int = Field(default=1_500, ge=100, le=20_000)
    # browser-use flash mode asks the model for a smaller action JSON. It is
    # more reliable with smaller OpenAI-compatible models such as the platform
    # default and can be disabled with AGENT_FLASH_MODE=false.
    agent_flash_mode: bool = True
    attachment_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1, le=100 * 1024 * 1024)
    attachment_max_total_bytes: int = Field(
        default=50 * 1024 * 1024, ge=1, le=250 * 1024 * 1024
    )
    attachment_max_count: int = Field(default=10, ge=1, le=50)
    attachment_image_max_bytes: int = Field(
        default=500 * 1024, ge=10_000, le=5 * 1024 * 1024
    )
    attachment_text_chars: int = Field(default=12_000, ge=100, le=100_000)

    # Persistent visible browser.
    browser_headless: bool = False
    browser_autostart: bool = False
    browser_executable_path: str | None = None
    browser_no_sandbox: bool = True
    browser_start_timeout_seconds: float = Field(default=60, gt=0, le=300)
    browser_command_timeout_ms: int = Field(default=30_000, ge=100, le=120_000)
    max_command_timeout_ms: int = Field(default=120_000, ge=100, le=300_000)
    # Attach to an already-running browser (for example the user's own Chrome
    # over a VPN or SSH forward) instead of launching one in the cloud. The
    # same setting can be changed at runtime through /v1/browser/connection.
    browser_cdp_url: str | None = None
    # Reverse connector: a client program on the user's computer opens an
    # outbound WebSocket to this app and exposes its local CDP endpoint to the
    # app's loopback bridge port. CONNECT_TOKEN can only open that bridge;
    # CONNECT_PASSWORD gates the protected /connect guide and is not an API key.
    connect_enabled: bool = True
    connect_token: SecretStr | None = None
    connect_password: SecretStr | None = None
    connect_port: int = Field(default=9333, ge=1_024, le=65_535)
    # Reverse SOCKS5 bridge used by the proxy-only connector mode, so the
    # managed browser can exit through the user's computer.
    connect_proxy_port: int = Field(default=9334, ge=1_024, le=65_535)
    connect_max_streams: int = Field(default=64, ge=1, le=512)
    # Optional current VNC password, supplied by the installer and updated by
    # PUT /v1/desktop/vnc. The protected /connect guide and the authenticated
    # control panel receive it (the panel builds the noVNC iframe URL); it is
    # never returned by an unauthenticated route.
    vnc_password: SecretStr | None = None
    page_text_max_chars: int = Field(default=100_000, ge=1_000, le=1_000_000)
    page_links_max: int = Field(default=200, ge=0, le=2_000)

    # Page watchers.
    max_watchers: int = Field(default=100, ge=1, le=1_000)
    watcher_evaluate_timeout_seconds: float = Field(default=15, ge=0.5, le=120)
    watcher_event_retention_days: int = Field(default=30, ge=1, le=3_650)

    # AI-generated Playwright tests.
    test_max_attempts: int = Field(default=3, ge=1, le=5)
    test_generation_timeout_seconds: float = Field(default=120, gt=0, le=1_800)
    test_llm_max_tokens: int = Field(default=4_096, ge=256, le=65_536)
    test_run_timeout_seconds: float = Field(default=180, gt=0, le=1_800)
    test_output_max_chars: int = Field(default=20_000, ge=1_000, le=200_000)

    @field_validator("api_token", "ai_api_key")
    @classmethod
    def _secret_not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("secret values must not be blank")
        return value

    @field_validator("ai_base_url")
    @classmethod
    def _valid_ai_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("AI_BASE_URL must be an absolute http(s) URL")
        if parsed.username or parsed.password:
            raise ValueError("AI_BASE_URL must not contain credentials")
        return value

    @field_validator("browser_executable_path")
    @classmethod
    def _blank_executable_is_none(cls, value: str | None) -> str | None:
        return value.strip() if value and value.strip() else None

    @field_validator("browser_cdp_url")
    @classmethod
    def _blank_cdp_url_is_none(cls, value: str | None) -> str | None:
        return value.strip() if value and value.strip() else None

    @field_validator("public_url")
    @classmethod
    def _valid_public_url(cls, value: str | None) -> str | None:
        raw = (value or "").strip().rstrip("/")
        if not raw:
            return None
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("PUBLIC_URL must be an absolute http(s) URL")
        if parsed.username or parsed.password:
            raise ValueError("PUBLIC_URL must not contain credentials")
        return raw

    @field_validator("connect_token", "connect_password", "vnc_password", mode="before")
    @classmethod
    def _blank_secret_is_none(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value
