from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    Index,
    Integer,
    String,
    Text,
    delete,
    event,
    inspect,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(14)}"


class Base(DeclarativeBase):
    pass


class AgentTaskRow(Base):
    __tablename__ = "agent_tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    input_text: Mapped[str] = mapped_column("input", Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    stage: Mapped[str | None] = mapped_column(String(48), nullable=True)
    response: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    page_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attachments: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False)
    timeout_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    finished_at: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (Index("ix_agent_tasks_status", "status"),)


class TestJobRow(Base):
    __tablename__ = "test_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[str | None] = mapped_column(Text, nullable=True)
    browser: Mapped[str] = mapped_column(String(32), nullable=False, default="chromium")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    stage: Mapped[str | None] = mapped_column(String(48), nullable=True)
    code: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    finished_at: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (Index("ix_test_jobs_status", "status"),)


class WatcherRow(Base):
    __tablename__ = "watchers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_pattern: Mapped[str | None] = mapped_column(String(512), nullable=True)
    extractor: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    operator: Mapped[str] = mapped_column(String(32), nullable=False)
    interval_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    refresh_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    cooldown_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    status_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_value: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    has_baseline: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_page_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_page_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_loaded_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_event_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (Index("ix_watchers_enabled", "enabled"),)


class WatcherEventRow(Base):
    __tablename__ = "watcher_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    watcher_id: Mapped[str] = mapped_column(String(64), nullable=False)
    operator: Mapped[str] = mapped_column(String(32), nullable=False)
    previous: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    current: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    page_url: Mapped[str] = mapped_column(Text, nullable=False)
    page_title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    observed_at: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)

    __table_args__ = (
        Index("ix_watcher_events_watcher", "watcher_id"),
        Index("ix_watcher_events_created", "created_at"),
        {"sqlite_autoincrement": True},
    )


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_async_engine(url, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)

        @event.listens_for(self.engine.sync_engine, "connect")
        def _sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA busy_timeout=5000")
            # The data directory can be a 9p volume mapped by the cloud
            # engine. SQLite's WAL mode requires shared-memory mmap support
            # that 9p does not provide, so writes fail with "disk I/O error".
            # The rollback journal works on both a local disk and the mapped
            # session volume; only change the mode when it is not DELETE yet.
            cursor.execute("PRAGMA journal_mode")
            row = cursor.fetchone()
            mode = str(row[0] if row else "").lower()
            if mode != "delete":
                cursor.execute("PRAGMA journal_mode=DELETE")
            cursor.close()

    async def start(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.run_sync(_migrate_schema)

    async def stop(self) -> None:
        await self.engine.dispose()


def _migrate_schema(connection: Any) -> None:
    agent_columns = {column["name"] for column in inspect(connection).get_columns("agent_tasks")}
    if "page_id" not in agent_columns:
        connection.exec_driver_sql("ALTER TABLE agent_tasks ADD COLUMN page_id INTEGER")
    if "conversation_id" not in agent_columns:
        connection.exec_driver_sql("ALTER TABLE agent_tasks ADD COLUMN conversation_id VARCHAR(128)")
    if "attachments" not in agent_columns:
        connection.exec_driver_sql("ALTER TABLE agent_tasks ADD COLUMN attachments JSON")
    test_columns = {column["name"] for column in inspect(connection).get_columns("test_jobs")}
    if "browser" not in test_columns:
        connection.exec_driver_sql(
            "ALTER TABLE test_jobs ADD COLUMN browser VARCHAR(32) NOT NULL DEFAULT 'chromium'"
        )


class Store:
    _AGENT_FIELDS = {
        "status",
        "stage",
        "response",
        "error",
        "steps",
        "usage",
        "started_at",
        "finished_at",
    }
    _TEST_FIELDS = {
        "status",
        "stage",
        "code",
        "error",
        "attempts",
        "started_at",
        "finished_at",
    }

    def __init__(self, database: Database) -> None:
        self.db = database

    async def create_agent_task(
        self,
        *,
        input_text: str,
        page_id: int | None,
        conversation_id: str | None,
        attachments: list[dict[str, Any]] | None,
        max_steps: int,
        timeout_seconds: float,
        now: float,
    ) -> AgentTaskRow:
        row = AgentTaskRow(
            id=new_id("agt"),
            input_text=input_text,
            page_id=page_id,
            conversation_id=conversation_id,
            attachments=attachments,
            max_steps=max_steps,
            timeout_seconds=timeout_seconds,
            created_at=now,
            status="queued",
            stage="queued",
        )
        async with self.db.sessions() as session, session.begin():
            session.add(row)
        return row

    async def get_agent_task(self, task_id: str) -> AgentTaskRow | None:
        async with self.db.sessions() as session:
            return await session.get(AgentTaskRow, task_id)

    async def list_agent_tasks(
        self, limit: int = 50, conversation_id: str | None = None
    ) -> list[AgentTaskRow]:
        async with self.db.sessions() as session:
            query = select(AgentTaskRow)
            if conversation_id is not None:
                query = query.where(AgentTaskRow.conversation_id == conversation_id)
            return list(
                (
                    await session.execute(
                        query.order_by(
                            AgentTaskRow.created_at.desc(), AgentTaskRow.id.desc()
                        ).limit(limit)
                    )
                ).scalars()
            )

    async def update_agent_task(self, task_id: str, **fields: Any) -> AgentTaskRow | None:
        values = {key: value for key, value in fields.items() if key in self._AGENT_FIELDS}
        async with self.db.sessions() as session, session.begin():
            row = await session.get(AgentTaskRow, task_id)
            if row is None:
                return None
            for key, value in values.items():
                setattr(row, key, value)
        return row

    async def finish_agent_task(
        self,
        task_id: str,
        *,
        status: str,
        response: str | None,
        error: str | None,
        steps: int | None,
        usage: dict[str, Any] | None,
        now: float,
    ) -> None:
        await self.update_agent_task(
            task_id,
            status=status,
            stage="finished",
            response=response,
            error=error,
            steps=steps,
            usage=usage,
            finished_at=now,
        )

    async def completed_agent_context(
        self,
        limit: int,
        page_id: int | None = None,
        conversation_id: str | None = None,
    ) -> list[AgentTaskRow]:
        if limit <= 0:
            return []
        async with self.db.sessions() as session:
            query = select(AgentTaskRow).where(
                AgentTaskRow.status == "completed", AgentTaskRow.response.is_not(None)
            )
            if conversation_id is not None:
                query = query.where(AgentTaskRow.conversation_id == conversation_id)
            elif page_id is not None:
                query = query.where(AgentTaskRow.page_id == page_id)
            rows = list(
                (
                    await session.execute(
                        query.order_by(
                            AgentTaskRow.finished_at.desc(), AgentTaskRow.id.desc()
                        ).limit(limit)
                    )
                ).scalars()
            )
        rows.reverse()
        return rows

    async def count_active_agent_tasks(self) -> int:
        async with self.db.sessions() as session:
            ids = (
                await session.execute(
                    select(AgentTaskRow.id).where(AgentTaskRow.status.in_(("queued", "running")))
                )
            ).scalars().all()
            return len(ids)

    async def claim_agent_task(self, task_id: str, now: float) -> bool:
        async with self.db.sessions() as session, session.begin():
            result = await session.execute(
                update(AgentTaskRow)
                .where(AgentTaskRow.id == task_id, AgentTaskRow.status == "queued")
                .values(status="running", stage="starting_browser", started_at=now)
            )
            return result.rowcount == 1

    async def cancel_agent_task_if_queued(self, task_id: str, now: float) -> bool:
        async with self.db.sessions() as session, session.begin():
            result = await session.execute(
                update(AgentTaskRow)
                .where(AgentTaskRow.id == task_id, AgentTaskRow.status == "queued")
                .values(
                    status="cancelled",
                    stage="finished",
                    error="Cancelled before it started.",
                    finished_at=now,
                )
            )
            return result.rowcount == 1

    async def queued_agent_task_ids(self) -> list[str]:
        async with self.db.sessions() as session:
            return list(
                (
                    await session.execute(
                        select(AgentTaskRow.id)
                        .where(AgentTaskRow.status == "queued")
                        .order_by(AgentTaskRow.created_at.asc(), AgentTaskRow.id.asc())
                    )
                ).scalars()
            )

    async def create_test_job(
        self,
        *,
        name: str | None,
        url: str,
        goal: str,
        context: str | None,
        browser: str,
        max_attempts: int,
        now: float,
    ) -> TestJobRow:
        row = TestJobRow(
            id=new_id("tst"),
            name=name,
            url=url,
            goal=goal,
            context=context,
            browser=browser,
            max_attempts=max_attempts,
            status="queued",
            stage="queued",
            attempts=[],
            created_at=now,
        )
        async with self.db.sessions() as session, session.begin():
            session.add(row)
        return row

    async def get_test_job(self, job_id: str) -> TestJobRow | None:
        async with self.db.sessions() as session:
            return await session.get(TestJobRow, job_id)

    async def list_test_jobs(self, limit: int = 50) -> list[TestJobRow]:
        async with self.db.sessions() as session:
            return list(
                (
                    await session.execute(
                        select(TestJobRow)
                        .order_by(TestJobRow.created_at.desc(), TestJobRow.id.desc())
                        .limit(limit)
                    )
                ).scalars()
            )

    async def update_test_job(self, job_id: str, **fields: Any) -> TestJobRow | None:
        values = {key: value for key, value in fields.items() if key in self._TEST_FIELDS}
        async with self.db.sessions() as session, session.begin():
            row = await session.get(TestJobRow, job_id)
            if row is None:
                return None
            for key, value in values.items():
                setattr(row, key, value)
        return row

    async def count_active_test_jobs(self) -> int:
        async with self.db.sessions() as session:
            ids = (
                await session.execute(
                    select(TestJobRow.id).where(TestJobRow.status.in_(("queued", "running")))
                )
            ).scalars().all()
            return len(ids)

    async def queued_test_job_ids(self) -> list[str]:
        async with self.db.sessions() as session:
            return list(
                (
                    await session.execute(
                        select(TestJobRow.id)
                        .where(TestJobRow.status == "queued")
                        .order_by(TestJobRow.created_at.asc(), TestJobRow.id.asc())
                    )
                ).scalars()
            )

    async def mark_interrupted(self, now: float) -> None:
        """Fail unfinished work from a previous process on startup."""

        async with self.db.sessions() as session, session.begin():
            agent_rows = list(
                (
                    await session.execute(
                        select(AgentTaskRow).where(AgentTaskRow.status.in_(("queued", "running")))
                    )
                ).scalars()
            )
            for row in agent_rows:
                row.status = "failed"
                row.stage = "finished"
                row.error = "Interrupted by a service restart; submit a new agent task."
                row.finished_at = now
            test_rows = list(
                (
                    await session.execute(
                        select(TestJobRow).where(TestJobRow.status.in_(("queued", "running")))
                    )
                ).scalars()
            )
            for row in test_rows:
                row.status = "failed"
                row.stage = "finished"
                row.error = "Interrupted by a service restart; submit a new test job."
                row.finished_at = now

    # ------------------------------------------------------------------
    # Page watchers
    # ------------------------------------------------------------------
    _WATCHER_CONFIG_FIELDS = {
        "name",
        "url",
        "url_pattern",
        "extractor",
        "operator",
        "interval_seconds",
        "refresh_seconds",
        "cooldown_seconds",
        "enabled",
    }
    _WATCHER_STATE_FIELDS = {
        "status",
        "status_detail",
        "last_error",
        "last_value",
        "has_baseline",
        "last_page_url",
        "last_page_title",
        "last_checked_at",
        "last_loaded_at",
        "last_event_at",
    }

    async def create_watcher(self, *, now: float, **fields: Any) -> WatcherRow:
        row = WatcherRow(
            id=new_id("wat"),
            name=fields["name"],
            url=fields["url"],
            url_pattern=fields.get("url_pattern"),
            extractor=fields["extractor"],
            operator=fields["operator"],
            interval_seconds=fields["interval_seconds"],
            refresh_seconds=fields.get("refresh_seconds"),
            cooldown_seconds=fields["cooldown_seconds"],
            enabled=fields["enabled"],
            status=fields["status"],
            status_detail=fields.get("status_detail"),
            last_value=None,
            has_baseline=False,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        async with self.db.sessions() as session, session.begin():
            session.add(row)
        return row

    async def get_watcher(self, watcher_id: str) -> WatcherRow | None:
        async with self.db.sessions() as session:
            return await session.get(WatcherRow, watcher_id)

    async def list_watchers(self, *, enabled: bool | None = None) -> list[WatcherRow]:
        query = select(WatcherRow)
        if enabled is not None:
            query = query.where(WatcherRow.enabled.is_(enabled))
        async with self.db.sessions() as session:
            return list(
                (
                    await session.execute(
                        query.order_by(WatcherRow.created_at.asc(), WatcherRow.id.asc())
                    )
                ).scalars()
            )

    async def count_watchers(self) -> int:
        async with self.db.sessions() as session:
            ids = (await session.execute(select(WatcherRow.id))).scalars().all()
            return len(ids)

    async def reset_enabled_watchers_after_restart(self, now: float) -> None:
        """Discard baselines after a service restart so changes during downtime
        are not reported as if they were just observed."""

        async with self.db.sessions() as session, session.begin():
            await session.execute(
                update(WatcherRow)
                .where(WatcherRow.enabled.is_(True))
                .values(
                    status="pending",
                    status_detail="Waiting for the first check after a service restart.",
                    last_error=None,
                    has_baseline=False,
                    last_value=None,
                    last_checked_at=None,
                    last_loaded_at=None,
                    last_page_url=None,
                    last_page_title=None,
                    updated_at=now,
                )
            )

    async def update_watcher(
        self,
        watcher_id: str,
        *,
        now: float,
        **fields: Any,
    ) -> WatcherRow | None:
        values = {
            key: value
            for key, value in fields.items()
            if key in self._WATCHER_CONFIG_FIELDS or key in self._WATCHER_STATE_FIELDS
        }
        values["updated_at"] = now
        values["revision"] = WatcherRow.revision + 1
        async with self.db.sessions() as session, session.begin():
            result = await session.execute(
                update(WatcherRow).where(WatcherRow.id == watcher_id).values(**values)
            )
            if result.rowcount != 1:
                return None
            row = await session.get(WatcherRow, watcher_id)
        return row

    async def delete_watcher(self, watcher_id: str) -> bool:
        async with self.db.sessions() as session, session.begin():
            await session.execute(
                delete(WatcherEventRow).where(WatcherEventRow.watcher_id == watcher_id)
            )
            result = await session.execute(
                delete(WatcherRow).where(WatcherRow.id == watcher_id)
            )
            return result.rowcount == 1

    async def save_watcher_check(
        self,
        watcher_id: str,
        revision: int,
        *,
        fields: dict[str, Any],
        event: dict[str, Any] | None = None,
    ) -> WatcherRow | None:
        """Store a check result only if the watcher was not edited while checking.

        The baseline and any event are written in one transaction. A stale check
        from before a PATCH or DELETE therefore cannot revive old state or emit
        an event for new logic.
        """

        values = {key: value for key, value in fields.items() if key in self._WATCHER_STATE_FIELDS}
        async with self.db.sessions() as session, session.begin():
            result = await session.execute(
                update(WatcherRow)
                .where(WatcherRow.id == watcher_id, WatcherRow.revision == revision)
                .values(**values)
            )
            if result.rowcount != 1:
                return None
            if event is not None:
                session.add(
                    WatcherEventRow(
                        watcher_id=watcher_id,
                        operator=event["operator"],
                        previous=event.get("previous"),
                        current=event.get("current"),
                        page_url=event["page_url"],
                        page_title=event.get("page_title") or "",
                        observed_at=event["observed_at"],
                        created_at=event["observed_at"],
                    )
                )
            row = await session.get(WatcherRow, watcher_id)
        return row

    async def list_watcher_events(
        self,
        *,
        after: int = 0,
        limit: int = 100,
        watcher_id: str | None = None,
    ) -> list[WatcherEventRow]:
        query = select(WatcherEventRow).where(WatcherEventRow.id > after)
        if watcher_id:
            query = query.where(WatcherEventRow.watcher_id == watcher_id)
        async with self.db.sessions() as session:
            return list(
                (
                    await session.execute(
                        query.order_by(WatcherEventRow.id.asc()).limit(limit)
                    )
                ).scalars()
            )

    async def prune_watcher_events(self, before: float) -> None:
        async with self.db.sessions() as session, session.begin():
            await session.execute(
                delete(WatcherEventRow).where(WatcherEventRow.created_at < before)
            )
