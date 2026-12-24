"""Interactive, transactional Phase 8.1 account recovery CLI (Argon2id + getpass)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import re
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import EmailStr, TypeAdapter
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.core.test_isolation import (
    DEFAULT_EXPECTED_TEST_DATABASE,
    verify_connected_test_database,
)
from app.db.session import build_async_engine, build_session_factory
from app.models.agent_run import AgentRun
from app.models.approval import ApprovalAuditLog, ApprovalRequest
from app.models.business import (
    Customer,
    Invoice,
    Order,
    OrderItem,
    Payment,
    Refund,
    SupportTicket,
)
from app.models.conversation import Conversation, ConversationMessage
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.models.refresh_token import RefreshToken
from app.models.research import ResearchReport, ResearchSource
from app.models.security_event import SecurityEvent
from app.models.tool_execution import ToolExecution
from app.models.user import User, UserRole

FIXTURE_ACCOUNT_ROLES: dict[str, UserRole] = {
    "emp_rec@company.com": UserRole.EMPLOYEE,
    "admin_rec@company.com": UserRole.ADMIN,
}

RESTORE_ACCOUNTS: tuple[tuple[str, str, UserRole], ...] = (
    ("work26mohit@gmail.com", "Mohit Marwal", UserRole.EMPLOYEE),
    ("admin@example.com", "Platform Administrator", UserRole.ADMIN),
)

_ALLOWED_SYNTHETIC_PREFIXES = ("CUST-10", "ORD-10", "INV-10", "PAY-10", "REF-10", "TKT-10")


class RecoveryValidationError(RuntimeError):
    """Raised when pre-flight classification, DB target, or policy checks fail."""


@dataclass(frozen=True)
class FixtureUserSummary:
    """Verified temporary fixture user slated for removal."""

    id: uuid.UUID
    email: str
    role: UserRole


@dataclass(frozen=True)
class RecoveryPlan:
    """Complete pre-flight inventory and transactional cleanup plan."""

    target_database: str
    fixture_users: tuple[FixtureUserSummary, ...]
    existing_target_users: tuple[str, ...]
    agent_run_ids: tuple[uuid.UUID, ...]
    approval_request_ids: tuple[uuid.UUID, ...]
    fixture_thread_ids: tuple[str, ...]
    dependent_counts: dict[str, int]
    checkpoint_counts: dict[str, int]
    unrelated_checkpoint_rows: int


def validate_recovery_email(raw_email: str) -> str:
    """Validate and normalize email address."""
    return str(TypeAdapter(EmailStr).validate_python(raw_email.strip().lower()))


def validate_recovery_password(password: str) -> str:
    """Validate password strength matching platform auth & create_admin policy."""
    if not password or len(password) < 8 or len(password) > 128:
        raise ValueError("Password must be between 8 and 128 characters.")
    if "CHANGE_ME" in password:
        raise ValueError("Password cannot contain placeholder text.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise ValueError("Password must contain at least one letter and one digit.")
    return password


def prompt_validated_password(
    email: str,
    *,
    secret_input: Callable[[str], str] = getpass.getpass,
) -> str:
    """Prompt interactively with hidden input and confirmation until valid."""
    for _attempt in range(3):
        first = secret_input(f"Enter new password for {email}: ")
        confirm = secret_input(f"Confirm password for {email}: ")
        if first != confirm:
            print("Passwords did not match. Please try again.", file=sys.stderr)
            continue
        try:
            return validate_recovery_password(first)
        except ValueError as exc:
            print(f"Invalid password: {exc}", file=sys.stderr)
    raise RecoveryValidationError(f"Exceeded maximum password entry attempts for {email}.")


async def verify_authorized_recovery_database(
    db: AsyncSession,
    settings: Settings,
) -> str:
    """Ensure recovery CLI runs ONLY against authorized local copilot_db or isolated test DB."""
    if settings.app_env not in {"development", "test"}:
        raise RecoveryValidationError(
            "Account recovery CLI is restricted to local development/test "
            f"(got app_env='{settings.app_env}')."
        )

    conn = await db.connection()
    if settings.app_env == "test":
        db_name, _ = await verify_connected_test_database(
            conn, expected_db=DEFAULT_EXPECTED_TEST_DATABASE
        )
        return db_name

    current_db = (await conn.execute(text("SELECT current_database()"))).scalar_one()
    if current_db != "copilot_db":
        raise RecoveryValidationError(
            f"Refusing recovery against unexpected database '{current_db}' (expected 'copilot_db')."
        )
    return str(current_db)


async def build_recovery_plan(db: AsyncSession, *, target_database: str) -> RecoveryPlan:
    """Inspect users and classify all dependent records before modifying anything."""
    for target_email, _, _ in RESTORE_ACCOUNTS:
        validate_recovery_email(target_email)

    users = (await db.execute(select(User).order_by(User.created_at))).scalars().all()
    restore_role_map = {email: role for email, _, role in RESTORE_ACCOUNTS}
    allowed_emails = set(FIXTURE_ACCOUNT_ROLES) | set(restore_role_map)

    fixture_users: list[FixtureUserSummary] = []
    existing_target_users: list[str] = []

    for user in users:
        norm = user.email.strip().lower()
        if norm not in allowed_emails:
            raise RecoveryValidationError(
                f"Aborting: found unexpected account '{user.email}' (id={user.id}) "
                "not in recovery allowlist."
            )
        if norm in FIXTURE_ACCOUNT_ROLES:
            expected_role = FIXTURE_ACCOUNT_ROLES[norm]
            if user.role != expected_role:
                raise RecoveryValidationError(
                    f"Aborting: fixture account '{norm}' has unexpected role '{user.role.value}'."
                )
            fixture_users.append(FixtureUserSummary(id=user.id, email=norm, role=user.role))
        elif norm in restore_role_map:
            expected_role = restore_role_map[norm]
            if user.role != expected_role:
                raise RecoveryValidationError(
                    f"Aborting: target account '{norm}' exists with mismatched role "
                    f"'{user.role.value}'."
                )
            existing_target_users.append(norm)

    fixture_ids = [u.id for u in fixture_users]
    dependent_counts: dict[str, int] = {
        "refresh_tokens": 0,
        "approval_audit_logs": 0,
        "approval_requests": 0,
        "tool_executions": 0,
        "agent_runs": 0,
        "refunds": 0,
        "support_tickets": 0,
        "payments": 0,
        "invoices": 0,
        "order_items": 0,
        "orders": 0,
        "customers": 0,
    }
    checkpoint_counts = {"checkpoints": 0, "checkpoint_blobs": 0, "checkpoint_writes": 0}
    run_ids: list[uuid.UUID] = []
    approval_ids: list[uuid.UUID] = []
    thread_ids: list[str] = []

    if fixture_ids:
        # Abort immediately if fixture accounts own personal/unclassified resources.
        for label, _model_cls, col in (
            ("documents", Document, Document.owner_user_id),
            ("document_chunks", DocumentChunk, DocumentChunk.owner_user_id),
            ("conversations", Conversation, Conversation.owner_user_id),
            ("conversation_messages", ConversationMessage, ConversationMessage.owner_user_id),
            ("research_reports", ResearchReport, ResearchReport.owner_user_id),
            ("security_events", SecurityEvent, SecurityEvent.user_id),
        ):
            cnt = int(
                (await db.execute(select(func.count()).where(col.in_(fixture_ids)))).scalar_one()
            )
            if cnt > 0:
                raise RecoveryValidationError(
                    f"Aborting: fixture accounts own {cnt} non-synthetic record(s) in '{label}'."
                )

        src_cnt = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(ResearchSource)
                    .join(ResearchReport, ResearchSource.research_report_id == ResearchReport.id)
                    .where(ResearchReport.owner_user_id.in_(fixture_ids))
                )
            ).scalar_one()
        )
        if src_cnt > 0:
            raise RecoveryValidationError(
                f"Aborting: fixture accounts own {src_cnt} non-synthetic record(s) "
                "in 'research_sources'."
            )

        # Verify agent runs are synthetic Phase 8 test artifacts.
        runs = (
            await db.execute(select(AgentRun).where(AgentRun.owner_user_id.in_(fixture_ids)))
        ).scalars().all()
        for run in runs:
            if run.conversation_id is not None or run.workflow_name != "copilot_foundation":
                raise RecoveryValidationError(
                    f"Aborting: unclassified AgentRun id={run.id} "
                    f"(workflow={run.workflow_name}, conv={run.conversation_id})."
                )
            run_ids.append(run.id)
            thread_ids.append(f"run-{run.id}")

        # Verify approval requests belong exclusively to fixture users & synthetic business tests.
        approvals = (
            await db.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.owner_user_id.in_(fixture_ids)
                    | ApprovalRequest.decided_by_user_id.in_(fixture_ids)
                )
            )
        ).scalars().all()
        for req in approvals:
            if req.conversation_id is not None:
                raise RecoveryValidationError(
                    f"Aborting: unclassified ApprovalRequest id={req.id} "
                    f"linked to conversation={req.conversation_id}."
                )
            approval_ids.append(req.id)
            if req.thread_id not in thread_ids:
                thread_ids.append(req.thread_id)

        # Verify business records use only synthetic test references.
        for model_cls, ref_col in (
            (Customer, Customer.customer_reference),
            (Order, Order.order_reference),
            (Invoice, Invoice.invoice_reference),
            (Payment, Payment.payment_reference),
            (Refund, Refund.refund_reference),
            (SupportTicket, SupportTicket.ticket_reference),
        ):
            refs = (
                await db.execute(
                    select(ref_col).where(model_cls.owner_user_id.in_(fixture_ids))
                )
            ).scalars().all()
            for ref in refs:
                if not any(str(ref).startswith(pfx) for pfx in _ALLOWED_SYNTHETIC_PREFIXES):
                    raise RecoveryValidationError(
                        f"Aborting: unexpected non-synthetic business reference '{ref}' found."
                    )

        dependent_counts["refresh_tokens"] = int(
            (
                await db.execute(
                    select(func.count()).where(RefreshToken.user_id.in_(fixture_ids))
                )
            ).scalar_one()
        )
        if approval_ids:
            dependent_counts["approval_audit_logs"] = int(
                (
                    await db.execute(
                        select(func.count()).where(
                            ApprovalAuditLog.approval_request_id.in_(approval_ids)
                            | ApprovalAuditLog.actor_user_id.in_(fixture_ids)
                        )
                    )
                ).scalar_one()
            )
        else:
            dependent_counts["approval_audit_logs"] = int(
                (
                    await db.execute(
                        select(func.count()).where(ApprovalAuditLog.actor_user_id.in_(fixture_ids))
                    )
                ).scalar_one()
            )
        dependent_counts["approval_requests"] = len(approval_ids)
        if run_ids:
            dependent_counts["tool_executions"] = int(
                (
                    await db.execute(
                        select(func.count()).where(ToolExecution.agent_run_id.in_(run_ids))
                    )
                ).scalar_one()
            )
        dependent_counts["agent_runs"] = len(run_ids)

        order_ids_subq = select(Order.id).where(Order.owner_user_id.in_(fixture_ids))
        dependent_counts["order_items"] = int(
            (
                await db.execute(
                    select(func.count()).where(OrderItem.order_id.in_(order_ids_subq))
                )
            ).scalar_one()
        )
        for tbl_name, model_cls in (
            ("refunds", Refund),
            ("support_tickets", SupportTicket),
            ("payments", Payment),
            ("invoices", Invoice),
            ("orders", Order),
            ("customers", Customer),
        ):
            dependent_counts[tbl_name] = int(
                (
                    await db.execute(
                        select(func.count()).where(model_cls.owner_user_id.in_(fixture_ids))
                    )
                ).scalar_one()
            )

    # Check LangGraph checkpoints ONLY for verified fixture thread_ids.
    has_checkpoints = bool(
        (
            await db.execute(text("SELECT to_regclass('public.checkpoints') IS NOT NULL"))
        ).scalar_one()
    )
    unrelated_checkpoint_rows = 0
    if has_checkpoints:
        total_ckpts = int(
            (await db.execute(text("SELECT COUNT(*) FROM checkpoints"))).scalar_one()
        )
        if thread_ids:
            count_queries = (
                (
                    "checkpoints",
                    "public.checkpoints",
                    text("SELECT COUNT(*) FROM checkpoints WHERE thread_id = ANY(:tids)"),
                ),
                (
                    "checkpoint_blobs",
                    "public.checkpoint_blobs",
                    text("SELECT COUNT(*) FROM checkpoint_blobs WHERE thread_id = ANY(:tids)"),
                ),
                (
                    "checkpoint_writes",
                    "public.checkpoint_writes",
                    text("SELECT COUNT(*) FROM checkpoint_writes WHERE thread_id = ANY(:tids)"),
                ),
            )
            for tbl_name, reg_name, count_stmt in count_queries:
                exists = bool(
                    (
                        await db.execute(
                            text("SELECT to_regclass(:tname) IS NOT NULL"),
                            {"tname": reg_name},
                        )
                    ).scalar_one()
                )
                if exists:
                    cnt = int(
                        (await db.execute(count_stmt, {"tids": thread_ids})).scalar_one()
                    )
                    checkpoint_counts[tbl_name] = cnt
        unrelated_checkpoint_rows = max(0, total_ckpts - checkpoint_counts["checkpoints"])

    return RecoveryPlan(
        target_database=target_database,
        fixture_users=tuple(fixture_users),
        existing_target_users=tuple(existing_target_users),
        agent_run_ids=tuple(run_ids),
        approval_request_ids=tuple(approval_ids),
        fixture_thread_ids=tuple(thread_ids),
        dependent_counts=dependent_counts,
        checkpoint_counts=checkpoint_counts,
        unrelated_checkpoint_rows=unrelated_checkpoint_rows,
    )


async def execute_recovery_plan(
    db: AsyncSession,
    *,
    plan: RecoveryPlan,
    employee_password: str,
    admin_password: str,
) -> dict[str, uuid.UUID]:
    """Execute validated fixture cleanup and restore employee + admin accounts transactionally."""
    validate_recovery_password(employee_password)
    validate_recovery_password(admin_password)

    passwords_by_email = {
        "work26mohit@gmail.com": employee_password,
        "admin@example.com": admin_password,
    }
    fixture_ids = [u.id for u in plan.fixture_users]

    try:
        if fixture_ids:
            await db.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(fixture_ids)))
            if plan.approval_request_ids:
                await db.execute(
                    delete(ApprovalAuditLog).where(
                        ApprovalAuditLog.approval_request_id.in_(plan.approval_request_ids)
                        | ApprovalAuditLog.actor_user_id.in_(fixture_ids)
                    )
                )
                await db.execute(
                    delete(ApprovalRequest).where(
                        ApprovalRequest.id.in_(plan.approval_request_ids)
                    )
                )
            if plan.agent_run_ids:
                await db.execute(
                    delete(ToolExecution).where(
                        ToolExecution.agent_run_id.in_(plan.agent_run_ids)
                    )
                )
                await db.execute(delete(AgentRun).where(AgentRun.id.in_(plan.agent_run_ids)))

            # Business tables in strict FK deletion order (no TRUNCATE).
            await db.execute(delete(Refund).where(Refund.owner_user_id.in_(fixture_ids)))
            await db.execute(
                delete(SupportTicket).where(SupportTicket.owner_user_id.in_(fixture_ids))
            )
            await db.execute(delete(Payment).where(Payment.owner_user_id.in_(fixture_ids)))
            await db.execute(delete(Invoice).where(Invoice.owner_user_id.in_(fixture_ids)))
            order_ids_subq = select(Order.id).where(Order.owner_user_id.in_(fixture_ids))
            await db.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids_subq)))
            await db.execute(delete(Order).where(Order.owner_user_id.in_(fixture_ids)))
            await db.execute(delete(Customer).where(Customer.owner_user_id.in_(fixture_ids)))

            if plan.fixture_thread_ids:
                delete_queries = (
                    (
                        "public.checkpoint_writes",
                        text("DELETE FROM checkpoint_writes WHERE thread_id = ANY(:tids)"),
                    ),
                    (
                        "public.checkpoint_blobs",
                        text("DELETE FROM checkpoint_blobs WHERE thread_id = ANY(:tids)"),
                    ),
                    (
                        "public.checkpoints",
                        text("DELETE FROM checkpoints WHERE thread_id = ANY(:tids)"),
                    ),
                )
                for reg_name, delete_stmt in delete_queries:
                    exists = bool(
                        (
                            await db.execute(
                                text("SELECT to_regclass(:tname) IS NOT NULL"),
                                {"tname": reg_name},
                            )
                        ).scalar_one()
                    )
                    if exists:
                        await db.execute(delete_stmt, {"tids": list(plan.fixture_thread_ids)})

            await db.execute(delete(User).where(User.id.in_(fixture_ids)))

        restored_ids: dict[str, uuid.UUID] = {}
        now = datetime.now(UTC)
        for email, default_name, role in RESTORE_ACCOUNTS:
            existing = (
                await db.execute(select(User).where(User.email == email))
            ).scalar_one_or_none()
            hashed = hash_password(passwords_by_email[email])
            if existing is not None:
                existing.hashed_password = hashed
                existing.role = role
                existing.is_active = True
                await db.execute(
                    update(RefreshToken)
                    .where(RefreshToken.user_id == existing.id, RefreshToken.revoked_at.is_(None))
                    .values(revoked_at=now)
                )
                restored_ids[email] = existing.id
            else:
                new_user = User(
                    id=uuid.uuid4(),
                    email=email,
                    full_name=default_name,
                    hashed_password=hashed,
                    role=role,
                    is_active=True,
                )
                db.add(new_user)
                await db.flush()
                restored_ids[email] = new_user.id

        await db.commit()
        return restored_ids
    except Exception:
        await db.rollback()
        raise


def _print_plan(plan: RecoveryPlan) -> None:
    print(f"\n=== Account Recovery Cleanup Plan (database={plan.target_database}) ===")
    if plan.fixture_users:
        print("Temporary fixture accounts to remove:")
        for fu in plan.fixture_users:
            print(f"  - {fu.email} (id={fu.id}, role={fu.role.value})")
    else:
        print("Temporary fixture accounts to remove: none (already removed; idempotent re-run)")

    non_zero_deps = {k: v for k, v in plan.dependent_counts.items() if v > 0}
    print(f"Synthetic fixture dependent rows to delete: {non_zero_deps or 'none'}")
    if plan.fixture_thread_ids:
        print(
            f"Fixture checkpoint thread_id(s) to delete: {list(plan.fixture_thread_ids)} "
            f"({plan.checkpoint_counts})"
        )
    else:
        print("Fixture checkpoint rows to delete: none")
    print(
        f"Unrelated checkpoint threads preserved untouched: {plan.unrelated_checkpoint_rows} row(s)"
    )
    print("Volume storage (/app/data): untouched (surviving PDFs/TXTs/indexes preserved)")
    print("Accounts to restore/rotate interactively:")
    for email, name, role in RESTORE_ACCOUNTS:
        action = (
            "rotate password & revoke active tokens"
            if email in plan.existing_target_users
            else "create"
        )
        print(f"  - {email} ({name}, role={role.value}, active=True) [{action}]")


async def run_interactive_recovery(
    *,
    settings: Settings | None = None,
    require_tty: bool = True,
    secret_input: Callable[[str], str] = getpass.getpass,
    confirm_input: Callable[[str], str] = input,
) -> int:
    """Run interactive terminal account recovery cleanly with confirmation and rollback."""
    if require_tty and not sys.stdin.isatty():
        print(
            "ERROR: Interactive TTY required for hidden password entry. "
            "Run: docker compose exec backend python -m app.cli.recover_accounts",
            file=sys.stderr,
        )
        return 1

    resolved_settings = settings or get_settings()
    engine = build_async_engine(resolved_settings)
    session_factory = build_session_factory(engine)
    try:
        async with session_factory() as db:
            target_db = await verify_authorized_recovery_database(db, resolved_settings)
            plan = await build_recovery_plan(db, target_database=target_db)
            _print_plan(plan)

            emp_password = prompt_validated_password(
                "work26mohit@gmail.com", secret_input=secret_input
            )
            admin_password = prompt_validated_password(
                "admin@example.com", secret_input=secret_input
            )

            ack = confirm_input(
                "\nType 'RESTORE' to apply this transactional recovery plan: "
            ).strip()
            if ack != "RESTORE":
                print("Aborted by operator; no database changes were made.")
                return 1

            restored = await execute_recovery_plan(
                db,
                plan=plan,
                employee_password=emp_password,
                admin_password=admin_password,
            )
            print("\nRecovery committed successfully:")
            for email, uid in restored.items():
                print(f"  - {email}: id={uid} (active)")
            return 0
    except RecoveryValidationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint (intentionally accepts zero password arguments)."""
    parser = argparse.ArgumentParser(
        description=(
            "Interactive Phase 8.1 account recovery CLI for "
            "work26mohit@gmail.com and admin@example.com."
        )
    )
    parser.parse_args(argv)
    raise SystemExit(asyncio.run(run_interactive_recovery()))


if __name__ == "__main__":
    main()
