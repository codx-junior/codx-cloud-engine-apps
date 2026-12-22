from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import JSON, Float, Index, Integer, String, Text, event, inspect, select, update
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


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_async_engine(url, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, class_=AsyncSession, expire_on_commit=False)

        @event.listens_for(self.engine.sync_engine, "connect")
        def _sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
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
        max_steps: int,
        timeout_seconds: float,
        now: float,
    ) -> AgentTaskRow:
        row = AgentTaskRow(
            id=new_id("agt"),
            input_text=input_text,
            page_id=page_id,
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

    async def list_agent_tasks(self, limit: int = 50) -> list[AgentTaskRow]:
        async with self.db.sessions() as session:
            return list(
                (
                    await session.execute(
                        select(AgentTaskRow)
                        .order_by(AgentTaskRow.created_at.desc(), AgentTaskRow.id.desc())
                        .limit(limit)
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

    async def completed_agent_context(self, limit: int) -> list[AgentTaskRow]:
        if limit <= 0:
            return []
        async with self.db.sessions() as session:
            rows = list(
                (
                    await session.execute(
                        select(AgentTaskRow)
                        .where(AgentTaskRow.status == "completed", AgentTaskRow.response.is_not(None))
                        .order_by(AgentTaskRow.finished_at.desc(), AgentTaskRow.id.desc())
                        .limit(limit)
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
