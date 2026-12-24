"""Async SQLAlchemy repository for strictly owner-isolated research reports and sources."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.research import ResearchReport, ResearchSource


class ResearchRepository:
    """PostgreSQL persistence for Phase 7 research reports (strict owner_user_id isolation)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_agent_run_id(
        self,
        *,
        agent_run_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> ResearchReport | None:
        """Idempotency lookup ensuring one agent run creates at most one ResearchReport."""
        stmt = (
            select(ResearchReport)
            .options(selectinload(ResearchReport.sources))
            .where(
                ResearchReport.agent_run_id == agent_run_id,
                ResearchReport.owner_user_id == owner_user_id,
            )
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def create_report_with_sources(
        self,
        *,
        report: ResearchReport,
        sources: list[ResearchSource],
    ) -> ResearchReport:
        """Persist a ResearchReport and its validated ResearchSource rows in one transaction."""
        self._db.add(report)
        for src in sources:
            self._db.add(src)
        await self._db.flush()
        await self._db.refresh(report)
        return report

    async def get_for_owner(
        self,
        *,
        report_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        with_sources: bool = True,
    ) -> ResearchReport | None:
        """Fetch an owned ResearchReport strictly scoped to owner_user_id (admin cannot bypass)."""
        stmt = select(ResearchReport).where(
            ResearchReport.id == report_id,
            ResearchReport.owner_user_id == owner_user_id,
        )
        if with_sources:
            stmt = stmt.options(selectinload(ResearchReport.sources))
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_for_owner(
        self,
        *,
        owner_user_id: uuid.UUID,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ResearchReport], int]:
        """List research reports strictly owned by owner_user_id with bounded pagination."""
        total_stmt = (
            select(func.count())
            .select_from(ResearchReport)
            .where(ResearchReport.owner_user_id == owner_user_id)
        )
        total = int((await self._db.execute(total_stmt)).scalar_one())

        stmt = (
            select(ResearchReport)
            .where(ResearchReport.owner_user_id == owner_user_id)
            .order_by(ResearchReport.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._db.execute(stmt)).scalars().all())
        return rows, total

    async def list_recent_for_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_user_id: uuid.UUID,
        limit: int = 3,
    ) -> list[ResearchReport]:
        """Fetch latest persisted reports for an owned conversation for bounded follow-ups."""
        stmt = (
            select(ResearchReport)
            .options(selectinload(ResearchReport.sources))
            .where(
                ResearchReport.conversation_id == conversation_id,
                ResearchReport.owner_user_id == owner_user_id,
            )
            .order_by(ResearchReport.created_at.desc())
            .limit(limit)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def get_sources_for_report(
        self,
        *,
        report_id: uuid.UUID,
        owner_user_id: uuid.UUID,
    ) -> tuple[ResearchReport | None, list[ResearchSource]]:
        """Return validated ResearchSource rows strictly if the parent report belongs to owner."""
        report = await self.get_for_owner(
            report_id=report_id,
            owner_user_id=owner_user_id,
            with_sources=False,
        )
        if report is None:
            return None, []
        stmt = (
            select(ResearchSource)
            .where(ResearchSource.research_report_id == report.id)
            .order_by(ResearchSource.created_at.asc(), ResearchSource.source_reference.asc())
        )
        rows = list((await self._db.execute(stmt)).scalars().all())
        return report, rows
