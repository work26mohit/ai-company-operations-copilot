"""Domain, authorization, transactional execution, and crash recovery for HITL approvals."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationAppError,
)
from app.models.agent_run import AgentRunStatus
from app.models.approval import (
    ApprovalActionType,
    ApprovalAuditEventType,
    ApprovalRequest,
    ApprovalRiskLevel,
    ApprovalStatus,
)
from app.models.business import Customer, Order, Refund, RefundStatus, SupportTicket, TicketStatus
from app.models.conversation import ConversationMessageRole
from app.models.user import User, UserRole
from app.repositories.agent_run_repository import AgentRunRepository
from app.repositories.approval_repository import ApprovalRepository
from app.repositories.business_repository import BusinessAccessScope, BusinessRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.user_repository import UserRepository
from app.schemas.approval import (
    ApprovalAuditLogRead,
    ApprovalDecisionResponse,
    ApprovalDetailResponse,
    ApprovalListResponse,
    ApprovalRequestRead,
)
from app.services.refund_eligibility_service import RefundEligibilityService
from app.tools.business_tools import CreateSupportTicketInput, RequestRefundInput

logger = logging.getLogger(__name__)


class ApprovalService:
    """Authoritative HITL approval state machine, revalidation, and idempotent execution."""

    def __init__(self, *, db: AsyncSession, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._repo = ApprovalRepository(db)
        self._business_repo = BusinessRepository(db)
        self._conv_repo = ConversationRepository(db)
        self._run_repo = AgentRunRepository(db)
        self._user_repo = UserRepository(db)
        self._eligibility = RefundEligibilityService()

    async def _require_active_user(
        self,
        user_id: uuid.UUID,
        *,
        expected_role: UserRole | None = None,
        label: str = "User",
        allow_must_change_password: bool = True,
    ) -> User | None:
        """Reload authoritative user state from DB when running against an AsyncSession."""
        if not isinstance(self._db, AsyncSession):
            return None
        user = await self._user_repo.get_by_id(user_id, populate_existing=True)
        if user is None or not user.is_active:
            raise AuthorizationError(
                f"{label} account is inactive or no longer authorized.",
                error_code="user_account_inactive",
            )
        if expected_role is not None and user.role != expected_role:
            raise AuthorizationError(
                f"{label} account no longer holds required authorization.",
                error_code="role_authorization_changed",
            )
        if not allow_must_change_password and user.must_change_password:
            raise AuthorizationError(
                f"{label} must change their password before continuing.",
                error_code="password_change_required",
            )
        return user

    @staticmethod
    def to_read(req: ApprovalRequest) -> ApprovalRequestRead:
        """Convert ApprovalRequest ORM entity into a safe response schema."""
        owner_obj = req.owner
        decided_obj = req.decided_by
        requester_email = owner_obj.email if owner_obj is not None else None
        decided_email = decided_obj.email if decided_obj is not None else None
        return ApprovalRequestRead(
            id=req.id,
            owner_user_id=req.owner_user_id,
            requester_email=requester_email,
            conversation_id=req.conversation_id,
            agent_run_id=req.agent_run_id,
            action_type=cast(Literal["request_refund", "create_support_ticket"], req.action_type),
            action_payload=dict(req.action_payload),
            action_summary=req.action_summary,
            risk_level=cast(Literal["low", "medium", "high"], req.risk_level),
            status=req.status,
            decision_reason=req.decision_reason,
            decided_by_user_id=req.decided_by_user_id,
            decided_by_email=decided_email,
            decided_at=req.decided_at,
            executed_at=req.executed_at,
            execution_result_summary=(
                dict(req.execution_result_summary) if req.execution_result_summary else None
            ),
            safe_error_message=req.safe_error_message,
            expires_at=req.expires_at,
            created_at=req.created_at,
            updated_at=req.updated_at,
        )

    async def validate_proposal(
        self,
        *,
        owner_user_id: uuid.UUID,
        owner_role: UserRole,
        tool_name: str,
        raw_arguments: dict[str, Any],
        thread_id: str | None = None,
    ) -> tuple[bool, dict[str, Any] | None, str | None]:
        """Validate schema, ownership scope, and business preconditions before queueing."""
        try:
            await self._require_active_user(
                owner_user_id,
                expected_role=owner_role,
                label="Requesting user",
                allow_must_change_password=False,
            )
        except AuthorizationError as exc:
            return False, None, exc.message

        if thread_id:
            existing_active = await self._repo.get_active_by_thread_id(thread_id=thread_id)
            if existing_active is not None:
                return (
                    False,
                    None,
                    "This conversation already has an active pending approval "
                    f"({existing_active.id}). Resolve or cancel it before proposing another.",
                )

        scope = BusinessAccessScope(user_id=owner_user_id, role=owner_role)

        if tool_name == ApprovalActionType.REQUEST_REFUND.value:
            try:
                parsed = RequestRefundInput.model_validate(raw_arguments)
            except ValidationError as exc:
                msg = exc.errors()[0].get("msg", "Invalid refund parameters")
                return False, None, f"Invalid refund proposal: {msg}."

            order = await self._business_repo.get_order_by_reference(
                order_reference=parsed.order_reference,
                scope=scope,
            )
            if order is None:
                return (
                    False,
                    None,
                    f"Order {parsed.order_reference} was not found within your authorized scope.",
                )

            eligibility = self._eligibility.evaluate(
                order=order,
                order_reference=parsed.order_reference,
                requested_amount=parsed.amount,
                currency=order.currency,
            )
            if not eligibility.eligible:
                return False, None, eligibility.explanation

            amount_str = f"{parsed.amount.quantize(Decimal('0.01'))}"
            payload: dict[str, Any] = {
                "order_reference": order.order_reference,
                "customer_reference": order.customer.customer_reference if order.customer else None,
                "amount": amount_str,
                "currency": order.currency.upper(),
                "reason": parsed.reason,
            }
            summary = (
                f"Create pending synthetic refund of {amount_str} {order.currency.upper()} "
                f"for order {order.order_reference}"
            )
            return (
                True,
                {
                    "action_type": ApprovalActionType.REQUEST_REFUND.value,
                    "action_payload": payload,
                    "action_summary": summary,
                    "risk_level": ApprovalRiskLevel.HIGH.value,
                },
                None,
            )

        if tool_name == ApprovalActionType.CREATE_SUPPORT_TICKET.value:
            try:
                parsed_tkt = CreateSupportTicketInput.model_validate(raw_arguments)
            except ValidationError as exc:
                msg = exc.errors()[0].get("msg", "Invalid support ticket parameters")
                return False, None, f"Invalid support ticket proposal: {msg}."

            customer = await self._business_repo.get_customer_by_reference(
                customer_reference=parsed_tkt.customer_reference,
                scope=scope,
            )
            if customer is None:
                return (
                    False,
                    None,
                    f"Customer {parsed_tkt.customer_reference} was not found within your "
                    "authorized scope.",
                )

            resolved_order_ref: str | None = None
            if parsed_tkt.order_reference is not None:
                linked_order = await self._business_repo.get_order_by_reference(
                    order_reference=parsed_tkt.order_reference,
                    scope=scope,
                )
                if linked_order is None or linked_order.customer_id != customer.id:
                    return (
                        False,
                        None,
                        f"Order {parsed_tkt.order_reference} was not found for customer "
                        f"{customer.customer_reference} within your authorized scope.",
                    )
                resolved_order_ref = linked_order.order_reference

            tkt_payload: dict[str, Any] = {
                "customer_reference": customer.customer_reference,
                "order_reference": resolved_order_ref,
                "subject": parsed_tkt.subject,
                "description": parsed_tkt.description,
                "priority": parsed_tkt.priority,
            }
            order_suffix = f" (Order {resolved_order_ref})" if resolved_order_ref else ""
            tkt_summary = (
                f"Create {parsed_tkt.priority}-priority support ticket for "
                f"{customer.customer_reference}{order_suffix}: {parsed_tkt.subject[:120]}"
            )
            return (
                True,
                {
                    "action_type": ApprovalActionType.CREATE_SUPPORT_TICKET.value,
                    "action_payload": tkt_payload,
                    "action_summary": tkt_summary[:480],
                    "risk_level": ApprovalRiskLevel.MEDIUM.value,
                },
                None,
            )

        return False, None, f"Unsupported approval action '{tool_name}'."

    async def create_pending_approval(
        self,
        *,
        owner_user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        agent_run_id: uuid.UUID | None,
        thread_id: str,
        proposed_action: dict[str, Any],
    ) -> ApprovalRequest:
        """Persist and commit a pending ApprovalRequest strictly before LangGraph interrupt()."""
        await self._require_active_user(
            owner_user_id,
            label="Requesting user",
            allow_must_change_password=False,
        )
        if agent_run_id is not None:
            existing_run_req = await self._repo.get_by_agent_run_id(agent_run_id=agent_run_id)
            if existing_run_req is not None:
                return existing_run_req

        existing_thread_req = await self._repo.get_active_by_thread_id(thread_id=thread_id)
        if existing_thread_req is not None:
            raise ConflictError(
                "An active approval request already exists for this conversation thread."
            )

        now = datetime.now(UTC)
        expires_at = now + timedelta(hours=max(1, self._settings.approval_expiration_hours))
        req = ApprovalRequest(
            owner_user_id=owner_user_id,
            conversation_id=conversation_id,
            agent_run_id=agent_run_id,
            thread_id=thread_id,
            action_type=str(proposed_action["action_type"]),
            action_payload=dict(proposed_action["action_payload"]),
            action_summary=str(proposed_action["action_summary"])[:500],
            risk_level=str(proposed_action.get("risk_level") or ApprovalRiskLevel.MEDIUM.value),
            status=ApprovalStatus.PENDING.value,
            expires_at=expires_at,
        )
        await self._repo.create_request(req)
        await self._repo.append_audit_log(
            approval_request_id=req.id,
            actor_user_id=owner_user_id,
            event_type=ApprovalAuditEventType.REQUESTED,
            previous_status=None,
            new_status=ApprovalStatus.PENDING.value,
            details={
                "action_type": req.action_type,
                "risk_level": req.risk_level,
                "expires_at": expires_at.isoformat(),
            },
        )
        if agent_run_id is not None:
            run = await self._run_repo.get_by_id(run_id=agent_run_id)
            if run is not None:
                run.execution_status = AgentRunStatus.AWAITING_APPROVAL.value
                run.approval_request_id = req.id
        await self._db.commit()
        loaded = await self._repo.get_by_id(approval_id=req.id)
        return loaded or req

    async def expire_overdue_requests(
        self,
        *,
        owner_user_id: uuid.UUID | None = None,
    ) -> int:
        """Transition expired pending requests atomically with audit logs."""
        overdue = await self._repo.list_expired_pending(owner_user_id=owner_user_id)
        if not overdue:
            return 0
        for req in overdue:
            prev = req.status
            req.status = ApprovalStatus.EXPIRED.value
            req.safe_error_message = "Approval request expired before an administrator decided."
            await self._repo.append_audit_log(
                approval_request_id=req.id,
                actor_user_id=None,
                event_type=ApprovalAuditEventType.EXPIRED,
                previous_status=prev,
                new_status=ApprovalStatus.EXPIRED.value,
                details={"expired_at": datetime.now(UTC).isoformat()},
            )
            if req.agent_run_id is not None:
                run = await self._run_repo.get_by_id(run_id=req.agent_run_id)
                if (
                    run is not None
                    and run.execution_status == AgentRunStatus.AWAITING_APPROVAL.value
                ):
                    run.execution_status = AgentRunStatus.FAILED.value
                    run.safe_error_category = "approval_expired"
                    run.operations_status = "expired"
                    run.completed_at = datetime.now(UTC)
            if req.conversation_id is not None:
                conv = await self._conv_repo.get_by_id_for_owner(
                    conversation_id=req.conversation_id,
                    owner_user_id=req.owner_user_id,
                )
                if conv is not None:
                    await self._conv_repo.append_message(
                        conversation=conv,
                        role=ConversationMessageRole.ASSISTANT,
                        content=(
                            f"Approval request {req.id} expired without a decision: "
                            f"{req.action_summary}. No business record was modified."
                        ),
                        agent_run_id=req.agent_run_id,
                        display_metadata={
                            "approval_request_id": str(req.id),
                            "approval_status": ApprovalStatus.EXPIRED.value,
                        },
                    )
        await self._db.commit()
        return len(overdue)

    async def list_approvals(
        self,
        *,
        current_user: User,
        status_filter: str | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> ApprovalListResponse:
        """Employees list their own requests; Admins view the full team approval queue."""
        owner_filter = None if current_user.role == UserRole.ADMIN else current_user.id
        await self.expire_overdue_requests(owner_user_id=owner_filter)
        rows, total = await self._repo.list_requests(
            owner_user_id=owner_filter,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )
        return ApprovalListResponse(
            items=[self.to_read(r) for r in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_approval_detail(
        self,
        *,
        current_user: User,
        approval_id: uuid.UUID,
    ) -> ApprovalDetailResponse:
        """Fetch an approval and its audit logs strictly for owner or Admin reviewer."""
        await self.expire_overdue_requests()
        req = await self._repo.get_by_id(approval_id=approval_id, with_audit_logs=True)
        if req is None:
            raise NotFoundError("Approval request not found")
        if current_user.role != UserRole.ADMIN and req.owner_user_id != current_user.id:
            raise NotFoundError("Approval request not found")

        return ApprovalDetailResponse(
            approval=self.to_read(req),
            audit_logs=[ApprovalAuditLogRead.model_validate(entry) for entry in req.audit_logs],
        )

    async def _lock_and_check_revalidation(
        self,
        *,
        req: ApprovalRequest,
    ) -> tuple[bool, str | None, Order | None, Customer | None]:
        """Re-check live DB business state and active user authorization right before mutation."""
        if req.owner is None or not req.owner.is_active:
            return (
                False,
                "Requesting user account is inactive or no longer authorized.",
                None,
                None,
            )
        if req.decided_by is not None and (
            not req.decided_by.is_active or req.decided_by.role != UserRole.ADMIN
        ):
            return (
                False,
                "Approving administrator account is no longer active or authorized.",
                None,
                None,
            )

        requester_is_admin = req.owner.role == UserRole.ADMIN
        payload = dict(req.action_payload)

        if req.action_type == ApprovalActionType.REQUEST_REFUND.value:
            order_ref = str(payload.get("order_reference") or "")
            raw_amt = Decimal(str(payload.get("amount") or "0.00"))
            order = await self._repo.get_order_for_update(
                order_reference=order_ref,
                owner_user_id=req.owner_user_id,
                allow_admin_scope=requester_is_admin,
            )
            if order is None:
                return (
                    False,
                    f"Target order {order_ref} is no longer available within owner scope.",
                    None,
                    None,
                )
            eligibility = self._eligibility.evaluate(
                order=order,
                order_reference=order_ref,
                requested_amount=raw_amt,
                currency=str(payload.get("currency") or order.currency),
            )
            if not eligibility.eligible:
                return False, eligibility.explanation, order, None
            return True, None, order, order.customer

        if req.action_type == ApprovalActionType.CREATE_SUPPORT_TICKET.value:
            cust_ref = str(payload.get("customer_reference") or "")
            ord_ref = payload.get("order_reference")
            customer = await self._repo.get_customer_for_update(
                customer_reference=cust_ref,
                owner_user_id=req.owner_user_id,
                allow_admin_scope=requester_is_admin,
            )
            if customer is None:
                return (
                    False,
                    f"Target customer {cust_ref} is no longer available within owner scope.",
                    None,
                    None,
                )
            linked_order: Order | None = None
            if ord_ref:
                linked_order = await self._repo.get_order_for_update(
                    order_reference=str(ord_ref),
                    owner_user_id=req.owner_user_id,
                    allow_admin_scope=requester_is_admin,
                )
                if linked_order is None or linked_order.customer_id != customer.id:
                    return (
                        False,
                        f"Linked order {ord_ref} is no longer valid for customer {cust_ref}.",
                        None,
                        customer,
                    )
            return True, None, linked_order, customer

        return False, f"Unsupported approval action '{req.action_type}'.", None, None

    async def revalidate_existing_approval(
        self,
        *,
        approval_id: uuid.UUID,
    ) -> tuple[bool, str | None]:
        """Revalidate approval rules prior to executing approved mutation inside LangGraph."""
        req = await self._repo.get_by_id(approval_id=approval_id, for_update=True)
        if req is None:
            return False, "Approval request record was not found."
        if req.status not in {ApprovalStatus.APPROVED.value, ApprovalStatus.EXECUTING.value}:
            return False, f"Approval status '{req.status}' cannot be executed."

        ok, err, _, _ = await self._lock_and_check_revalidation(req=req)
        if not ok:
            prev = req.status
            req.status = ApprovalStatus.FAILED.value
            req.safe_error_message = err or "Pre-execution business revalidation failed."
            await self._repo.append_audit_log(
                approval_request_id=req.id,
                actor_user_id=req.decided_by_user_id,
                event_type=ApprovalAuditEventType.EXECUTION_FAILED,
                previous_status=prev,
                new_status=ApprovalStatus.FAILED.value,
                details={"reason": req.safe_error_message},
            )
            await self._db.commit()
            return False, req.safe_error_message
        return True, None

    async def execute_approved_action_atomic(
        self,
        *,
        approval_id: uuid.UUID,
        actor_user_id: uuid.UUID | None,
        is_recovery: bool = False,
    ) -> tuple[bool, str, dict[str, Any], list[dict[str, Any]]]:
        """Execute ONE idempotent transactional business write for an approved request."""
        req = await self._repo.get_by_id(approval_id=approval_id, for_update=True)
        if req is None:
            return False, "Approval request record not found.", {}, []

        # Strict idempotency guard: never insert a duplicate Refund or SupportTicket.
        if req.action_type == ApprovalActionType.REQUEST_REFUND.value:
            existing_refund = await self._repo.get_refund_by_source_approval(approval_id=req.id)
            if existing_refund is not None:
                summary = req.execution_result_summary or {
                    "record_type": "refund",
                    "reference_id": existing_refund.refund_reference,
                    "amount": f"{existing_refund.amount}",
                    "currency": existing_refund.currency,
                    "status": existing_refund.status,
                }
                if req.status != ApprovalStatus.EXECUTED.value:
                    prev = req.status
                    req.status = ApprovalStatus.EXECUTED.value
                    req.executed_at = req.executed_at or datetime.now(UTC)
                    req.execution_result_summary = summary
                    await self._repo.append_audit_log(
                        approval_request_id=req.id,
                        actor_user_id=actor_user_id,
                        event_type=ApprovalAuditEventType.RECOVERED,
                        previous_status=prev,
                        new_status=ApprovalStatus.EXECUTED.value,
                        details=summary,
                    )
                    await self._db.commit()
                msg = (
                    f"Approved action executed: Synthetic pending refund "
                    f"{existing_refund.refund_reference} ({existing_refund.amount} "
                    f"{existing_refund.currency}) is recorded."
                )
                refs = [
                    {
                        "reference_id": existing_refund.refund_reference,
                        "record_type": "refund",
                        "status": existing_refund.status,
                        "summary": f"{existing_refund.amount} {existing_refund.currency}",
                    }
                ]
                return True, msg, summary, refs

        if req.action_type == ApprovalActionType.CREATE_SUPPORT_TICKET.value:
            existing_ticket = await self._repo.get_ticket_by_source_approval(approval_id=req.id)
            if existing_ticket is not None:
                summary = req.execution_result_summary or {
                    "record_type": "ticket",
                    "reference_id": existing_ticket.ticket_reference,
                    "priority": existing_ticket.priority,
                    "status": existing_ticket.status,
                }
                if req.status != ApprovalStatus.EXECUTED.value:
                    prev = req.status
                    req.status = ApprovalStatus.EXECUTED.value
                    req.executed_at = req.executed_at or datetime.now(UTC)
                    req.execution_result_summary = summary
                    await self._repo.append_audit_log(
                        approval_request_id=req.id,
                        actor_user_id=actor_user_id,
                        event_type=ApprovalAuditEventType.RECOVERED,
                        previous_status=prev,
                        new_status=ApprovalStatus.EXECUTED.value,
                        details=summary,
                    )
                    await self._db.commit()
                msg = (
                    f"Approved action executed: Support ticket {existing_ticket.ticket_reference} "
                    f"is recorded ({existing_ticket.priority} priority)."
                )
                refs = [
                    {
                        "reference_id": existing_ticket.ticket_reference,
                        "record_type": "ticket",
                        "status": existing_ticket.status,
                        "summary": existing_ticket.subject,
                    }
                ]
                return True, msg, summary, refs

        if req.status not in {ApprovalStatus.APPROVED.value, ApprovalStatus.EXECUTING.value}:
            return (
                False,
                f"Cannot execute approval in state '{req.status}'.",
                {},
                [],
            )

        prev_status = req.status
        req.status = ApprovalStatus.EXECUTING.value
        await self._repo.append_audit_log(
            approval_request_id=req.id,
            actor_user_id=actor_user_id,
            event_type=ApprovalAuditEventType.EXECUTION_STARTED,
            previous_status=prev_status,
            new_status=ApprovalStatus.EXECUTING.value,
            details={"recovery": is_recovery},
        )
        await self._db.flush()

        ok, err, locked_order, locked_customer = await self._lock_and_check_revalidation(req=req)
        if not ok:
            req.status = ApprovalStatus.FAILED.value
            req.safe_error_message = err or "Execution failed validation."
            await self._repo.append_audit_log(
                approval_request_id=req.id,
                actor_user_id=actor_user_id,
                event_type=ApprovalAuditEventType.EXECUTION_FAILED,
                previous_status=ApprovalStatus.EXECUTING.value,
                new_status=ApprovalStatus.FAILED.value,
                details={"reason": req.safe_error_message},
            )
            await self._db.commit()
            return False, req.safe_error_message, {}, []

        payload = dict(req.action_payload)
        now = datetime.now(UTC)
        result_summary: dict[str, Any]

        if req.action_type == ApprovalActionType.REQUEST_REFUND.value and locked_order is not None:
            refund_ref = await self._repo.generate_next_refund_reference()
            amount_dec = Decimal(str(payload["amount"])).quantize(Decimal("0.01"))
            refund = Refund(
                owner_user_id=locked_order.owner_user_id,
                order_id=locked_order.id,
                source_approval_id=req.id,
                refund_reference=refund_ref,
                amount=amount_dec,
                currency=locked_order.currency,
                status=RefundStatus.PENDING.value,
                reason=str(payload["reason"])[:255],
            )
            self._db.add(refund)
            result_summary = {
                "record_type": "refund",
                "reference_id": refund_ref,
                "order_reference": locked_order.order_reference,
                "amount": f"{amount_dec}",
                "currency": locked_order.currency,
                "status": RefundStatus.PENDING.value,
            }
            refs = [
                {
                    "reference_id": refund_ref,
                    "record_type": "refund",
                    "status": RefundStatus.PENDING.value,
                    "summary": f"{amount_dec} {locked_order.currency}",
                },
                {
                    "reference_id": locked_order.order_reference,
                    "record_type": "order",
                    "status": locked_order.status,
                    "summary": f"{locked_order.total_amount} {locked_order.currency}",
                },
            ]
            msg = (
                f"Approved action executed: Created pending synthetic refund {refund_ref} for "
                f"{amount_dec} {locked_order.currency} on order {locked_order.order_reference}."
            )
        elif (
            req.action_type == ApprovalActionType.CREATE_SUPPORT_TICKET.value
            and locked_customer is not None
        ):
            ticket_ref = await self._repo.generate_next_ticket_reference()
            ticket = SupportTicket(
                owner_user_id=locked_customer.owner_user_id,
                customer_id=locked_customer.id,
                order_id=locked_order.id if locked_order is not None else None,
                source_approval_id=req.id,
                ticket_reference=ticket_ref,
                subject=str(payload["subject"])[:200],
                description=str(payload["description"]),
                priority=str(payload.get("priority") or "medium"),
                status=TicketStatus.OPEN.value,
            )
            self._db.add(ticket)
            result_summary = {
                "record_type": "ticket",
                "reference_id": ticket_ref,
                "customer_reference": locked_customer.customer_reference,
                "order_reference": locked_order.order_reference if locked_order else None,
                "priority": ticket.priority,
                "status": TicketStatus.OPEN.value,
            }
            refs = [
                {
                    "reference_id": ticket_ref,
                    "record_type": "ticket",
                    "status": TicketStatus.OPEN.value,
                    "summary": ticket.subject,
                },
                {
                    "reference_id": locked_customer.customer_reference,
                    "record_type": "customer",
                    "status": locked_customer.status,
                    "summary": locked_customer.name,
                },
            ]
            msg = (
                f"Approved action executed: Created support ticket {ticket_ref} for customer "
                f"{locked_customer.customer_reference} (priority: {ticket.priority})."
            )
        else:
            req.status = ApprovalStatus.FAILED.value
            req.safe_error_message = "Missing locked business target during execution."
            await self._db.commit()
            return False, req.safe_error_message, {}, []

        req.status = ApprovalStatus.EXECUTED.value
        req.executed_at = now
        req.execution_result_summary = result_summary
        req.safe_error_message = None
        await self._repo.append_audit_log(
            approval_request_id=req.id,
            actor_user_id=actor_user_id,
            event_type=(
                ApprovalAuditEventType.RECOVERED if is_recovery else ApprovalAuditEventType.EXECUTED
            ),
            previous_status=ApprovalStatus.EXECUTING.value,
            new_status=ApprovalStatus.EXECUTED.value,
            details=result_summary,
        )
        await self._db.commit()
        return True, msg, result_summary, refs

    async def prepare_admin_decision(
        self,
        *,
        approval_id: uuid.UUID,
        actor: User,
        decision: Literal["approve", "reject"],
        reason: str | None = None,
    ) -> ApprovalRequest:
        """Enforce Admin RBAC, separation of duties, expiration, and atomic decision commit."""
        await self._require_active_user(
            actor.id,
            expected_role=UserRole.ADMIN,
            label="Administrator",
            allow_must_change_password=False,
        )
        if not actor.is_active or actor.role != UserRole.ADMIN:
            raise AuthorizationError("Only active administrators may approve or reject requests.")

        await self.expire_overdue_requests()
        req = await self._repo.get_by_id(approval_id=approval_id, for_update=True)
        if req is None:
            raise NotFoundError("Approval request not found")

        if decision == "approve" and (req.owner is None or not req.owner.is_active):
            raise ConflictError("Requesting user account is no longer active.")

        if req.owner_user_id == actor.id:
            raise AuthorizationError(
                "Separation of duties violation: you cannot approve or reject your own request."
            )

        if req.status != ApprovalStatus.PENDING.value:
            raise ConflictError(
                f"Approval request cannot be {decision}ed because its current status is "
                f"'{req.status}'."
            )

        now = datetime.now(UTC)
        if req.expires_at <= now:
            await self.expire_overdue_requests()
            raise ConflictError("Approval request has expired.")

        clean_reason = reason.strip() if reason else None
        req.decided_by_user_id = actor.id
        req.decided_at = now
        req.decision_reason = clean_reason

        if decision == "approve":
            req.status = ApprovalStatus.APPROVED.value
            audit_ev = ApprovalAuditEventType.APPROVED
            new_st = ApprovalStatus.APPROVED.value
        else:
            req.status = ApprovalStatus.REJECTED.value
            audit_ev = ApprovalAuditEventType.REJECTED
            new_st = ApprovalStatus.REJECTED.value

        await self._repo.append_audit_log(
            approval_request_id=req.id,
            actor_user_id=actor.id,
            event_type=audit_ev,
            previous_status=ApprovalStatus.PENDING.value,
            new_status=new_st,
            details={"reason": clean_reason} if clean_reason else None,
        )
        await self._db.commit()
        refreshed = await self._repo.get_by_id(approval_id=req.id)
        return refreshed or req

    async def prepare_owner_cancellation(
        self,
        *,
        approval_id: uuid.UUID,
        actor: User,
        reason: str | None = None,
    ) -> ApprovalRequest:
        """Allow the requesting user (only) to cancel their own pending approval."""
        await self._require_active_user(
            actor.id,
            label="Requesting user",
            allow_must_change_password=False,
        )
        await self.expire_overdue_requests(owner_user_id=actor.id)
        req = await self._repo.get_by_id(approval_id=approval_id, for_update=True)
        if req is None:
            raise NotFoundError("Approval request not found")
        if req.owner_user_id != actor.id:
            raise AuthorizationError(
                "Only the requesting owner may cancel their pending approval request."
            )
        if req.status != ApprovalStatus.PENDING.value:
            raise ConflictError(
                f"Only pending approval requests can be cancelled (current status: '{req.status}')."
            )

        now = datetime.now(UTC)
        clean_reason = reason.strip() if reason else None
        req.status = ApprovalStatus.CANCELLED.value
        req.decided_by_user_id = actor.id
        req.decided_at = now
        req.decision_reason = clean_reason
        await self._repo.append_audit_log(
            approval_request_id=req.id,
            actor_user_id=actor.id,
            event_type=ApprovalAuditEventType.CANCELLED,
            previous_status=ApprovalStatus.PENDING.value,
            new_status=ApprovalStatus.CANCELLED.value,
            details={"reason": clean_reason} if clean_reason else None,
        )
        await self._db.commit()
        refreshed = await self._repo.get_by_id(approval_id=req.id)
        return refreshed or req

    async def finalize_post_decision_records(
        self,
        *,
        approval_id: uuid.UUID,
        resumed_message: str,
        outcome_status: str,
        ref_count: int = 0,
    ) -> ApprovalDecisionResponse:
        """Synchronize AgentRun telemetry and owner Conversation history after decision/recovery."""
        req = await self._repo.get_by_id(approval_id=approval_id)
        if req is None:
            raise NotFoundError("Approval request not found")

        now = datetime.now(UTC)
        if req.agent_run_id is not None:
            run = await self._run_repo.get_by_id(run_id=req.agent_run_id)
            if run is not None:
                wait_ms = max(0, int((now - req.created_at).total_seconds() * 1000))
                run.approval_wait_ms = wait_ms
                run.operations_status = outcome_status
                if ref_count > 0:
                    run.business_reference_count = ref_count
                if req.status == ApprovalStatus.EXECUTED.value:
                    run.execution_status = AgentRunStatus.COMPLETED.value
                    run.safe_error_category = None
                elif req.status == ApprovalStatus.REJECTED.value:
                    run.execution_status = AgentRunStatus.REJECTED.value
                    run.safe_error_category = "approval_rejected"
                elif req.status == ApprovalStatus.CANCELLED.value:
                    run.execution_status = AgentRunStatus.COMPLETED.value
                    run.safe_error_category = "approval_cancelled"
                elif req.status == ApprovalStatus.EXPIRED.value:
                    run.execution_status = AgentRunStatus.FAILED.value
                    run.safe_error_category = "approval_expired"
                elif req.status == ApprovalStatus.FAILED.value:
                    run.execution_status = AgentRunStatus.FAILED.value
                    run.safe_error_category = "approval_execution_failed"
                if outcome_status == "pending_reconciliation":
                    run.execution_status = AgentRunStatus.AWAITING_APPROVAL.value
                    run.safe_error_category = "pending_reconciliation"
                    run.completed_at = None
                else:
                    run.completed_at = now

        if req.conversation_id is not None and outcome_status != "pending_reconciliation":
            conv = await self._conv_repo.get_by_id_for_owner(
                conversation_id=req.conversation_id,
                owner_user_id=req.owner_user_id,
                for_update=True,
            )
            if conv is not None:
                already_posted = await self._conv_repo.has_approval_resolution_message(
                    conversation_id=conv.id,
                    owner_user_id=req.owner_user_id,
                    approval_id=req.id,
                    approval_status=req.status,
                )
                if not already_posted:
                    await self._conv_repo.append_message(
                        conversation=conv,
                        role=ConversationMessageRole.ASSISTANT,
                        content=resumed_message,
                        agent_run_id=req.agent_run_id,
                        display_metadata={
                            "approval_resolution_id": str(req.id),
                            "approval_status": req.status,
                            "operations_status": outcome_status,
                        },
                    )

        await self._db.commit()
        refreshed = await self._repo.get_by_id(approval_id=req.id)
        final_req = refreshed or req
        return ApprovalDecisionResponse(
            approval=self.to_read(final_req),
            resumed_response=resumed_message,
            agent_run_id=final_req.agent_run_id,
            conversation_id=final_req.conversation_id,
            execution_outcome=outcome_status,
        )

    async def reconcile_on_startup(self) -> int:
        """Expire overdue approvals and finish interrupted transactions safely on server boot."""
        count = await self.expire_overdue_requests()
        # Recover any request interrupted mid-execution using SKIP LOCKED to avoid racing /recover.
        rows = await self._repo.list_executing_skip_locked(limit=50)
        for req in rows:
            try:
                ok, msg, _, refs = await self.execute_approved_action_atomic(
                    approval_id=req.id,
                    actor_user_id=req.decided_by_user_id,
                    is_recovery=True,
                )
                await self.finalize_post_decision_records(
                    approval_id=req.id,
                    resumed_message=msg,
                    outcome_status="approved_executed" if ok else "approval_failed",
                    ref_count=len(refs),
                )
                count += 1
            except Exception as exc:
                logger.warning(
                    "Startup approval reconciliation failed safely",
                    extra={"approval_id": str(req.id), "error_type": type(exc).__name__},
                )
                await self._db.rollback()
        return count

    @staticmethod
    def assert_valid_status_filter(status_filter: str | None) -> str | None:
        """Validate optional status query parameter cleanly."""
        if status_filter is None or not status_filter.strip():
            return None
        cleaned = status_filter.strip().lower()
        allowed = {s.value for s in ApprovalStatus}
        if cleaned not in allowed:
            raise ValidationAppError(f"Unsupported approval status filter: {status_filter}")
        return cleaned
