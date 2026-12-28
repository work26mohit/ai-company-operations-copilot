"""Async repository for Phase 6 ApprovalRequests, AuditLogs, and idempotent write queries."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.approval import (
    ApprovalAuditEventType,
    ApprovalAuditLog,
    ApprovalRequest,
    ApprovalStatus,
)
from app.models.business import Customer, Order, Refund, SupportTicket


class ApprovalRepository:
    """PostgreSQL access layer for HITL approval requests and append-only audit logs."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def create_request(self, req: ApprovalRequest) -> ApprovalRequest:
        """Persist a new ApprovalRequest."""
        self._db.add(req)
        await self._db.flush()
        await self._db.refresh(req)
        return req

    async def append_audit_log(
        self,
        *,
        approval_request_id: uuid.UUID,
        actor_user_id: uuid.UUID | None,
        event_type: ApprovalAuditEventType,
        previous_status: str | None,
        new_status: str,
        details: dict[str, Any] | None = None,
    ) -> ApprovalAuditLog:
        """Append an immutable audit log entry for an approval lifecycle event."""
        entry = ApprovalAuditLog(
            approval_request_id=approval_request_id,
            actor_user_id=actor_user_id,
            event_type=event_type.value,
            previous_status=previous_status,
            new_status=new_status,
            details=details,
        )
        self._db.add(entry)
        await self._db.flush()
        return entry

    async def get_by_id(
        self,
        *,
        approval_id: uuid.UUID,
        for_update: bool = False,
        with_audit_logs: bool = False,
    ) -> ApprovalRequest | None:
        """Load an ApprovalRequest by ID with optional row lock and relations."""
        stmt = (
            select(ApprovalRequest)
            .options(
                selectinload(ApprovalRequest.owner),
                selectinload(ApprovalRequest.decided_by),
            )
            .execution_options(populate_existing=True)
            .where(ApprovalRequest.id == approval_id)
        )
        if with_audit_logs:
            stmt = stmt.options(selectinload(ApprovalRequest.audit_logs))
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_by_agent_run_id(self, *, agent_run_id: uuid.UUID) -> ApprovalRequest | None:
        """Look up an approval created by a specific agent run for replay idempotency."""
        stmt = select(ApprovalRequest).where(ApprovalRequest.agent_run_id == agent_run_id)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_active_by_thread_id(self, *, thread_id: str) -> ApprovalRequest | None:
        """Return active (pending/approved/executing) approval blocking thread progression."""
        stmt = select(ApprovalRequest).where(
            ApprovalRequest.thread_id == thread_id,
            ApprovalRequest.status.in_(
                [
                    ApprovalStatus.PENDING.value,
                    ApprovalStatus.APPROVED.value,
                    ApprovalStatus.EXECUTING.value,
                ]
            ),
        )
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def list_requests(
        self,
        *,
        owner_user_id: uuid.UUID | None,
        status_filter: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[ApprovalRequest], int]:
        """List approvals scoped to owner_user_id (or all queues when None for admin)."""
        filters = []
        if owner_user_id is not None:
            filters.append(ApprovalRequest.owner_user_id == owner_user_id)
        if status_filter:
            filters.append(ApprovalRequest.status == status_filter)

        count_stmt = select(func.count()).select_from(ApprovalRequest).where(*filters)
        total = int((await self._db.execute(count_stmt)).scalar_one())

        stmt = (
            select(ApprovalRequest)
            .options(
                selectinload(ApprovalRequest.owner),
                selectinload(ApprovalRequest.decided_by),
            )
            .where(*filters)
            .order_by(ApprovalRequest.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._db.execute(stmt)).scalars().all())
        return rows, total

    async def get_order_for_update(
        self,
        *,
        order_reference: str,
        owner_user_id: uuid.UUID,
        allow_admin_scope: bool,
    ) -> Order | None:
        """Lock an authorized Order row with freshly hydrated Customer, Payments, and Refunds."""
        stmt = (
            select(Order)
            .options(
                selectinload(Order.customer),
                selectinload(Order.payments),
                selectinload(Order.refunds),
            )
            .execution_options(populate_existing=True)
            .where(Order.order_reference == order_reference)
            .with_for_update(of=Order)
        )
        if not allow_admin_scope:
            stmt = stmt.where(Order.owner_user_id == owner_user_id)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_customer_for_update(
        self,
        *,
        customer_reference: str,
        owner_user_id: uuid.UUID,
        allow_admin_scope: bool,
    ) -> Customer | None:
        """Lock an authorized Customer row before creating linked records."""
        stmt = (
            select(Customer)
            .execution_options(populate_existing=True)
            .where(Customer.customer_reference == customer_reference)
            .with_for_update()
        )
        if not allow_admin_scope:
            stmt = stmt.where(Customer.owner_user_id == owner_user_id)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_refund_by_source_approval(self, *, approval_id: uuid.UUID) -> Refund | None:
        """Check whether this approval has already produced a Refund row."""
        stmt = select(Refund).where(Refund.source_approval_id == approval_id)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def get_ticket_by_source_approval(
        self, *, approval_id: uuid.UUID
    ) -> SupportTicket | None:
        """Check whether this approval has already produced a SupportTicket row."""
        stmt = select(SupportTicket).where(SupportTicket.source_approval_id == approval_id)
        return (await self._db.execute(stmt)).scalar_one_or_none()

    async def generate_next_refund_reference(self) -> str:
        """Generate a collision-safe REF-XXXX reference inside the active transaction."""
        await self._db.execute(text("SELECT pg_advisory_xact_lock(hashtext('ref_seq_lock'))"))
        refs = (await self._db.execute(select(Refund.refund_reference))).scalars().all()
        max_num = 1000
        for ref in refs:
            tail = ref.rsplit("-", 1)[-1]
            if tail.isdigit():
                max_num = max(max_num, int(tail))
        return f"REF-{max_num + 1}"

    async def generate_next_ticket_reference(self) -> str:
        """Generate a collision-safe TKT-XXXX reference inside the active transaction."""
        await self._db.execute(text("SELECT pg_advisory_xact_lock(hashtext('tkt_seq_lock'))"))
        refs = (await self._db.execute(select(SupportTicket.ticket_reference))).scalars().all()
        max_num = 1000
        for ref in refs:
            tail = ref.rsplit("-", 1)[-1]
            if tail.isdigit():
                max_num = max(max_num, int(tail))
        return f"TKT-{max_num + 1}"

    async def list_expired_pending(
        self,
        *,
        now: datetime | None = None,
        owner_user_id: uuid.UUID | None = None,
    ) -> list[ApprovalRequest]:
        """Find pending approval requests whose deadline has passed."""
        cutoff = now or datetime.now(UTC)
        filters = [
            ApprovalRequest.status == ApprovalStatus.PENDING.value,
            ApprovalRequest.expires_at <= cutoff,
        ]
        if owner_user_id is not None:
            filters.append(ApprovalRequest.owner_user_id == owner_user_id)
        stmt = select(ApprovalRequest).where(*filters).with_for_update()
        return list((await self._db.execute(stmt)).scalars().all())

    async def list_executing_skip_locked(self, *, limit: int = 50) -> list[ApprovalRequest]:
        """Claim interrupted executing approvals safely without racing concurrent workers."""
        stmt = (
            select(ApprovalRequest)
            .where(ApprovalRequest.status == ApprovalStatus.EXECUTING.value)
            .order_by(ApprovalRequest.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._db.execute(stmt)).scalars().all())
