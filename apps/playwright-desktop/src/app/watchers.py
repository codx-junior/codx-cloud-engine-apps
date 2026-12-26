from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from .browser import BrowserService
from .config import Settings
from .db import Store, WatcherRow
from .errors import AppError, not_found
from .schemas import WatcherCreate, WatcherTarget, WatcherUpdate

logger = logging.getLogger(__name__)

TICK_SECONDS = 1.0
PRUNE_INTERVAL_SECONDS = 3_600.0
MAX_VALUE_BYTES = 64_000
MAX_ERROR_CHARS = 1_000
MAX_TITLE_CHARS = 500

_CSS_SCRIPT = r"""
async () => {
  const cfg = __CFG__;
  let nodes;
  try {
    nodes = Array.from(document.querySelectorAll(cfg.selector));
  } catch (error) {
    return { available: false, error: "Invalid CSS selector: " + String((error && error.message) || error).slice(0, 500) };
  }
  if (cfg.as === "count") return { available: true, value: nodes.length };
  if (cfg.as === "exists") return { available: true, value: nodes.length > 0 };
  const read = (node) => {
    if (cfg.as === "text") return (node.textContent || "").replace(/\s+/g, " ").trim();
    if (cfg.as === "html") return node.innerHTML;
    if (cfg.as === "value") return node.value === undefined ? null : node.value;
    if (cfg.as === "attribute") return node.getAttribute(cfg.attribute);
    return null;
  };
  if (cfg.all) return { available: true, value: nodes.map(read) };
  if (!nodes.length) return { available: false };
  return { available: true, value: read(nodes[0]) };
}
""".strip()

_EXPRESSION_PREFIX = (
    "async () => {\n"
    "  try {\n"
    "    const fn = (\n"
)
_EXPRESSION_SUFFIX = (
    "\n    );\n"
    "    if (typeof fn !== \"function\") {\n"
    "      return { available: false, error: \"The extractor expression must be a function, for example () => document.title.\" };\n"
    "    }\n"
    "    const value = await fn();\n"
    "    if (value === undefined) return { available: false };\n"
    "    return { available: true, value };\n"
    "  } catch (error) {\n"
    "    return { available: false, error: String((error && error.message) || error).slice(0, 500) };\n"
    "  }\n"
    "}"
)


def extractor_config(extractor: Any) -> dict[str, Any]:
    """Store extractor settings with their public field names."""

    if hasattr(extractor, "model_dump"):
        return extractor.model_dump(by_alias=True, exclude_none=True)
    return dict(extractor)


def build_extractor_script(extractor: dict[str, Any]) -> str:
    if extractor.get("type") == "expression":
        return _EXPRESSION_PREFIX + str(extractor.get("expression") or "") + _EXPRESSION_SUFFIX
    config = {
        "selector": extractor.get("selector"),
        "as": extractor.get("as") or extractor.get("as_"),
        "attribute": extractor.get("attribute"),
        "all": bool(extractor.get("all")),
    }
    return _CSS_SCRIPT.replace("__CFG__", json.dumps(config, ensure_ascii=False))


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme.lower(), parsed.hostname.lower(), port


def _display_origin(url: str) -> str:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return host or "an unexpected address"


def url_allowed(start_url: str, url_pattern: str | None, page_url: str) -> bool:
    if not page_url:
        return False
    if _origin(page_url) is None:
        return False
    if url_pattern:
        try:
            return re.search(url_pattern, page_url) is not None
        except re.error:
            return False
    origin = _origin(page_url)
    wanted = _origin(start_url)
    return bool(origin and wanted and origin == wanted)


def _truthy(value: Any) -> bool:
    return bool(value)


def _same_value(left: Any, right: Any) -> bool:
    # JSON booleans are not numbers, even though Python's True == 1.
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    return left == right


def _number(value: Any, operator: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(
            f"The {operator} operator needs numeric values; the extractor returned "
            f"{type(value).__name__}. Use Number(...) in a script extractor."
        )
    return float(value)


def operator_triggers(operator: str, previous: Any, current: Any) -> bool:
    if operator == "changed":
        return not _same_value(previous, current)
    if operator == "increased":
        return _number(current, operator) > _number(previous, operator)
    if operator == "decreased":
        return _number(current, operator) < _number(previous, operator)
    if operator == "became_true":
        return not _truthy(previous) and _truthy(current)
    if operator == "became_false":
        return _truthy(previous) and not _truthy(current)
    raise ValueError(f"Unsupported operator {operator!r}.")


def clean_value(value: Any) -> Any:
    """Return a small, strict JSON value or raise ValueError."""

    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"The extractor must return a JSON-serializable value: {exc}") from None
    if len(encoded.encode("utf-8")) > MAX_VALUE_BYTES:
        raise ValueError(
            f"The extractor returned more than {MAX_VALUE_BYTES} bytes of data; return a smaller value."
        )
    return json.loads(encoded)


def parse_probe(raw: Any) -> dict[str, Any]:
    """Interpret the wrapper result returned by the in-page extractor."""

    if not isinstance(raw, dict):
        return {
            "available": False,
            "value": None,
            "error": "The extractor returned an unexpected result.",
        }
    error = raw.get("error")
    if error:
        return {"available": False, "value": None, "error": str(error)}
    if raw.get("available") is not True:
        return {"available": False, "value": None, "error": None}
    try:
        value = clean_value(raw.get("value"))
    except ValueError as exc:
        return {"available": False, "value": None, "error": str(exc)}
    return {"available": True, "value": value, "error": None}


class WatcherService:
    """Runs the persistent page watchers and stores their transition events.

    A watcher owns a managed tab in the current persistent browser profile. On
    each due tick the in-page extractor script is evaluated, the result is
    compared with the persisted baseline, and only a real transition creates an
    event. The watcher row, baseline and event are written atomically and only
    when the watcher revision still matches, so an edit or delete during a check
    cannot resurrect old logic.
    """

    def __init__(self, settings: Settings, store: Store, browser: BrowserService) -> None:
        self.settings = settings
        self.store = store
        self.browser = browser
        self._task: asyncio.Task[Any] | None = None
        self._wake = asyncio.Event()
        self._last_prune = 0.0
        self._locks: dict[str, asyncio.Lock] = {}

    async def start(self) -> None:
        if self._task is not None:
            return
        await self.store.reset_enabled_watchers_after_restart(time.time())
        self._task = asyncio.create_task(self._run(), name="page-watcher-runner")

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def wake(self) -> None:
        self._wake.set()

    def _lock_for(self, watcher_id: str) -> asyncio.Lock:
        return self._locks.setdefault(watcher_id, asyncio.Lock())

    async def _run(self) -> None:
        while True:
            try:
                self._wake.clear()
                await self._prune_events(time.time())
                await self._check_due()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=TICK_SECONDS)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Page watcher loop failed; retrying")
                await asyncio.sleep(TICK_SECONDS)

    async def _prune_events(self, now: float) -> None:
        if now - self._last_prune < PRUNE_INTERVAL_SECONDS:
            return
        cutoff = now - self.settings.watcher_event_retention_days * 86_400
        await self.store.prune_watcher_events(cutoff)
        self._last_prune = now

    async def _check_due(self) -> None:
        rows = await self.store.list_watchers(enabled=True)
        now = time.time()
        for row in rows:
            if row.last_checked_at is not None and now - row.last_checked_at < row.interval_seconds:
                continue
            try:
                await self._check(row.id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Page watcher %s failed unexpectedly", row.id)

    async def _check(self, watcher_id: str) -> None:
        async with self._lock_for(watcher_id):
            row = await self.store.get_watcher(watcher_id)
            if row is None or not row.enabled:
                return
            now = time.time()
            if row.last_checked_at is not None and now - row.last_checked_at < row.interval_seconds:
                return
            await self._check_locked(row)

    async def _check_locked(self, row: WatcherRow) -> None:
        try:
            info = await self.browser.watcher_page_status(row.id, row.url)
        except AppError as exc:
            await self._save_error(row, exc.message, time.time())
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._save_error(row, self._safe_error(exc), time.time())
            return

        now = time.time()
        created = bool(info.get("created"))
        page_url = str(info.get("page_url") or row.url)
        page_title = str(info.get("page_title") or "")
        loaded_at = now if created else row.last_loaded_at

        if not url_allowed(row.url, row.url_pattern, page_url):
            await self._save_outside_scope(row, page_url, page_title, now, loaded_at)
            return

        reload_page = bool(
            row.refresh_seconds
            and row.refresh_seconds > 0
            and (loaded_at is None or now - loaded_at >= row.refresh_seconds)
        )
        try:
            evaluated = await self.browser.watcher_page_eval(
                row.id,
                row.url,
                build_extractor_script(row.extractor),
                reload=reload_page,
                timeout_seconds=self.settings.watcher_evaluate_timeout_seconds,
            )
        except AppError as exc:
            await self._save_error(
                row,
                exc.message,
                time.time(),
                page_url=page_url,
                page_title=page_title,
                loaded_at=loaded_at,
            )
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._save_error(
                row,
                self._safe_error(exc),
                time.time(),
                page_url=page_url,
                page_title=page_title,
                loaded_at=loaded_at,
            )
            return

        now = time.time()
        page_url = str(evaluated.get("page_url") or page_url)
        page_title = str(evaluated.get("page_title") or "")
        if evaluated.get("created") or evaluated.get("reloaded"):
            loaded_at = now

        if not url_allowed(row.url, row.url_pattern, page_url):
            await self._save_outside_scope(row, page_url, page_title, now, loaded_at)
            return

        probe = parse_probe(evaluated.get("result"))
        if probe["error"]:
            await self._save_error(
                row,
                self._safe_error(RuntimeError(probe["error"])),
                now,
                page_url=page_url,
                page_title=page_title,
                loaded_at=loaded_at,
            )
            return
        if not probe["available"]:
            await self._save_check(
                row,
                {
                    "status": "waiting",
                    "status_detail": "The extractor returned no value on the last check.",
                    "last_error": None,
                    "has_baseline": False,
                    "last_checked_at": now,
                    "last_page_url": page_url,
                    "last_page_title": self._clip(page_title, MAX_TITLE_CHARS),
                    **({"last_loaded_at": loaded_at} if loaded_at is not None else {}),
                },
            )
            return

        value = probe["value"]
        base_fields: dict[str, Any] = {
            "last_checked_at": now,
            "last_page_url": page_url,
            "last_page_title": self._clip(page_title, MAX_TITLE_CHARS),
            **({"last_loaded_at": loaded_at} if loaded_at is not None else {}),
        }
        if not row.has_baseline:
            await self._save_check(
                row,
                {
                    **base_fields,
                    "status": "watching",
                    "status_detail": None,
                    "last_error": None,
                    "last_value": value,
                    "has_baseline": True,
                },
            )
            return

        # If the managed tab had to be reopened, observation was interrupted.
        # Treat the first value after it reconnects as a fresh baseline rather
        # than reporting a change that may have happened while nobody watched.
        if created or evaluated.get("created"):
            await self._save_check(
                row,
                {
                    **base_fields,
                    "status": "watching",
                    "status_detail": None,
                    "last_error": None,
                    "last_value": value,
                    "has_baseline": True,
                },
            )
            return

        try:
            triggered = operator_triggers(row.operator, row.last_value, value)
        except ValueError as exc:
            await self._save_error(
                row,
                self._safe_error(exc),
                now,
                page_url=page_url,
                page_title=page_title,
                loaded_at=loaded_at,
            )
            return

        fields: dict[str, Any] = {
            **base_fields,
            "status": "watching",
            "status_detail": None,
            "last_error": None,
            "last_value": value,
            "has_baseline": True,
        }
        event: dict[str, Any] | None = None
        cooling = bool(
            row.cooldown_seconds
            and row.last_event_at is not None
            and now - row.last_event_at < row.cooldown_seconds
        )
        if triggered and not cooling:
            event = {
                "operator": row.operator,
                "previous": row.last_value,
                "current": value,
                "page_url": page_url,
                "page_title": self._clip(page_title, MAX_TITLE_CHARS),
                "observed_at": now,
            }
            fields["last_event_at"] = now
        await self._save_check(row, fields, event)

    async def _save_check(
        self,
        row: WatcherRow,
        fields: dict[str, Any],
        event: dict[str, Any] | None = None,
    ) -> None:
        await self.store.save_watcher_check(
            row.id,
            row.revision,
            fields=fields,
            event=event,
        )

    async def _save_error(
        self,
        row: WatcherRow,
        message: str,
        now: float,
        *,
        page_url: str | None = None,
        page_title: str | None = None,
        loaded_at: float | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "status": "error",
            "status_detail": "The last check failed; the watcher retries on its configured interval.",
            "last_error": self._safe_error(RuntimeError(message)),
            "has_baseline": False,
            "last_checked_at": now,
        }
        if page_url:
            fields["last_page_url"] = page_url
        if page_title is not None:
            fields["last_page_title"] = self._clip(page_title, MAX_TITLE_CHARS)
        if loaded_at is not None:
            fields["last_loaded_at"] = loaded_at
        await self.store.save_watcher_check(row.id, row.revision, fields=fields)

    async def _save_outside_scope(
        self,
        row: WatcherRow,
        page_url: str,
        page_title: str,
        now: float,
        loaded_at: float | None,
    ) -> None:
        fields: dict[str, Any] = {
            "status": "needs_attention",
            "status_detail": (
                f"The page is now at {_display_origin(page_url)}, outside this watcher's URL scope. "
                "Open its tab in the browser and finish signing in or return to the target page; "
                "checks resume when the URL is in scope."
            ),
            "last_error": None,
            "has_baseline": False,
            "last_checked_at": now,
            "last_page_url": page_url,
            "last_page_title": self._clip(page_title, MAX_TITLE_CHARS),
        }
        if loaded_at is not None:
            fields["last_loaded_at"] = loaded_at
        await self.store.save_watcher_check(row.id, row.revision, fields=fields)

    # ------------------------------------------------------------------
    # API operations
    # ------------------------------------------------------------------
    async def create(self, payload: WatcherCreate) -> WatcherRow:
        if await self.store.count_watchers() >= self.settings.max_watchers:
            raise AppError(
                "watcher_limit_reached",
                f"This deployment allows at most {self.settings.max_watchers} page watcher(s).",
                status_code=429,
            )
        now = time.time()
        row = await self.store.create_watcher(
            now=now,
            name=payload.name,
            url=payload.url,
            url_pattern=payload.url_pattern,
            extractor=extractor_config(payload.extractor),
            operator=payload.operator,
            interval_seconds=payload.interval_seconds,
            refresh_seconds=payload.refresh_seconds,
            cooldown_seconds=payload.cooldown_seconds,
            enabled=payload.enabled,
            status="pending" if payload.enabled else "paused",
            status_detail="Waiting for the first check." if payload.enabled else "Paused.",
        )
        self.wake()
        return row

    async def update(self, watcher_id: str, payload: WatcherUpdate) -> WatcherRow:
        async with self._lock_for(watcher_id):
            row = await self.require(watcher_id)
            changes = payload.model_dump(exclude_unset=True)
            if not changes:
                raise AppError(
                    "invalid_input",
                    "Send at least one watcher field to update.",
                    status_code=422,
                )
            if "extractor" in changes and changes["extractor"] is not None:
                changes["extractor"] = extractor_config(payload.extractor)
            old_enabled = bool(row.enabled)
            new_enabled = bool(changes.get("enabled", old_enabled))
            reset = any(
                field in changes for field in ("url", "url_pattern", "extractor", "operator")
            ) or ("enabled" in changes and new_enabled != old_enabled)
            extra: dict[str, Any] = {}
            if reset:
                extra = {
                    "status": "pending" if new_enabled else "paused",
                    "status_detail": (
                        "Waiting for the first check after the change." if new_enabled else "Paused."
                    ),
                    "last_error": None,
                    "last_value": None,
                    "has_baseline": False,
                    "last_checked_at": None,
                    "last_loaded_at": None,
                    "last_page_url": None,
                    "last_page_title": None,
                }
            updated = await self.store.update_watcher(
                watcher_id,
                now=time.time(),
                **changes,
                **extra,
            )
            if updated is None:
                raise not_found("Page watcher")
            if reset:
                await self.browser.close_watcher_page(watcher_id)
            self.wake()
            return updated

    async def delete(self, watcher_id: str) -> bool:
        async with self._lock_for(watcher_id):
            await self.require(watcher_id)
            deleted = await self.store.delete_watcher(watcher_id)
            await self.browser.close_watcher_page(watcher_id)
            self.wake()
            return deleted

    async def list(self) -> list[WatcherRow]:
        return await self.store.list_watchers()

    async def get(self, watcher_id: str) -> WatcherRow:
        return await self.require(watcher_id)

    async def require(self, watcher_id: str) -> WatcherRow:
        row = await self.store.get_watcher(watcher_id)
        if row is None:
            raise not_found("Page watcher")
        return row

    async def preview(self, payload: WatcherTarget) -> dict[str, Any]:
        key = "preview_" + secrets.token_urlsafe(10)
        try:
            info = await self.browser.watcher_page_status(key, payload.url)
            page_url = str(info.get("page_url") or payload.url)
            page_title = str(info.get("page_title") or "")
            if not url_allowed(payload.url, payload.url_pattern, page_url):
                raise self._outside_scope(page_url)
            evaluated = await self.browser.watcher_page_eval(
                key,
                payload.url,
                build_extractor_script(extractor_config(payload.extractor)),
                timeout_seconds=self.settings.watcher_evaluate_timeout_seconds,
            )
            page_url = str(evaluated.get("page_url") or page_url)
            page_title = str(evaluated.get("page_title") or "")
            if not url_allowed(payload.url, payload.url_pattern, page_url):
                raise self._outside_scope(page_url)
            probe = parse_probe(evaluated.get("result"))
            return {
                "page_url": page_url,
                "page_title": self._clip(page_title, MAX_TITLE_CHARS),
                "available": probe["available"],
                "value": probe["value"],
                "error": self._safe_error(RuntimeError(probe["error"])) if probe["error"] else None,
            }
        finally:
            await self.browser.close_watcher_page(key)

    async def events(
        self,
        *,
        after: int,
        limit: int,
        watcher_id: str | None,
    ) -> tuple[list[dict[str, Any]], int, bool]:
        if watcher_id:
            await self.require(watcher_id)
        rows = await self.store.list_watcher_events(
            after=after,
            limit=limit + 1,
            watcher_id=watcher_id,
        )
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_after = rows[-1].id if rows else after
        return (
            [
                {
                    "id": row.id,
                    "watcher_id": row.watcher_id,
                    "operator": row.operator,
                    "previous": row.previous,
                    "current": row.current,
                    "page_url": row.page_url,
                    "page_title": row.page_title,
                    "observed_at": row.observed_at,
                }
                for row in rows
            ],
            next_after,
            has_more,
        )

    def _outside_scope(self, page_url: str) -> AppError:
        return AppError(
            "watcher_page_out_of_scope",
            f"The page is at {_display_origin(page_url)}, outside this watcher's URL scope. "
            "Open it in the live browser, sign in or return to the target page, then try again. "
            "Always use a url_pattern when the sign-in flow needs a different origin.",
            status_code=409,
            details={"page_url": page_url},
        )

    def _safe_error(self, exc: BaseException) -> str:
        text = str(exc) or type(exc).__name__
        for secret in (
            self.settings.api_token.get_secret_value(),
            self.settings.ai_api_key.get_secret_value(),
        ):
            if secret and len(secret) >= 6:
                text = text.replace(secret, "[redacted]")
        return text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS] + "…"

    @staticmethod
    def _clip(value: str, limit: int) -> str:
        return value if len(value) <= limit else value[:limit] + "…"
