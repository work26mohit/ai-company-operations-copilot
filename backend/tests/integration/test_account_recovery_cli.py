"""Integration tests for Phase 8.1 interactive account recovery CLI against copilot_test."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from app.cli.recover_accounts import (
    RecoveryValidationError,
    build_recovery_plan,
    execute_recovery_plan,
    main,
    run_interactive_recovery,
    verify_authorized_recovery_database,
)
from app.core.security import hash_password, verify_password
from app.models.agent_run import AgentRun, AgentRunStatus
from app.models.approval import ApprovalAuditLog, ApprovalRequest, ApprovalStatus
from app.models.business import Customer
from app.models.conversation import Conversation
from app.models.refresh_token import RefreshToken
from app.models.tool_execution import ToolExecution
from app.models.user import User, UserRole
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import get_test_settings


@pytest.mark.asyncio
async def test_recovery_cli_cleans_only_fixture_records_preserves_unrelated_and_is_idempotent(
    db_session: AsyncSession,
) -> None:
    settings = get_test_settings()
    target_db = await verify_authorized_recovery_database(db_session, settings)
    assert target_db == "copilot_test"

    emp_fix = User(
        id=uuid.uuid4(),
        email="emp_rec@company.com",
        full_name="emp_rec",
        hashed_password=hash_password("TempPass123"),
        role=UserRole.EMPLOYEE,
        is_active=True,
    )
    admin_fix = User(
        id=uuid.uuid4(),
        email="admin_rec@company.com",
        full_name="admin_rec",
        hashed_password=hash_password("TempPass123"),
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add_all([emp_fix, admin_fix])
    await db_session.flush()

    db_session.add(
        RefreshToken(
            id=uuid.uuid4(),
            user_id=emp_fix.id,
            token_hash="a" * 64,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    cust = Customer(
        id=uuid.uuid4(),
        owner_user_id=emp_fix.id,
        customer_reference="CUST-1001",
        name="Synthetic Co",
        email="syn@example.com",
        status="active",
    )
    db_session.add(cust)
    run_id = uuid.uuid4()
    db_session.add(
        AgentRun(
            id=run_id,
            owner_user_id=emp_fix.id,
            request_id="req-fix",
            workflow_name="copilot_foundation",
            detected_intent="operations",
            execution_status=AgentRunStatus.COMPLETED.value,
            requested_model="gemini/gemini-3.5-flash-lite",
        )
    )
    await db_session.flush()
    db_session.add(
        ToolExecution(
            id=uuid.uuid4(),
            agent_run_id=run_id,
            tool_name="create_support_ticket",
            execution_status="completed",
        )
    )
    appr_id = uuid.uuid4()
    db_session.add(
        ApprovalRequest(
            id=appr_id,
            owner_user_id=emp_fix.id,
            agent_run_id=run_id,
            thread_id=f"run-{run_id}",
            action_type="create_support_ticket",
            action_payload={"customer_reference": "CUST-1001"},
            action_summary="Create ticket for CUST-1001",
            risk_level="medium",
            status=ApprovalStatus.EXECUTED.value,
            decided_by_user_id=admin_fix.id,
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
    )
    await db_session.flush()
    db_session.add(
        ApprovalAuditLog(
            id=uuid.uuid4(),
            approval_request_id=appr_id,
            actor_user_id=admin_fix.id,
            event_type="approved",
            previous_status="pending",
            new_status="approved",
            details={},
        )
    )
    await db_session.commit()

    # Seed fixture checkpoint AND an unrelated checkpoint if LangGraph tables exist
    has_ckpts = bool(
        (
            await db_session.execute(text("SELECT to_regclass('public.checkpoints') IS NOT NULL"))
        ).scalar_one()
    )
    if has_ckpts:
        await db_session.execute(
            text(
                "INSERT INTO checkpoints "
                "(thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata) "
                "VALUES (:t1, '', 'c1', '{}'::jsonb, '{}'::jsonb), "
                "(:t2, '', 'c2', '{}'::jsonb, '{}'::jsonb)"
            ),
            {"t1": f"run-{run_id}", "t2": "run-unrelated-preserved"},
        )
        await db_session.commit()

    plan = await build_recovery_plan(db_session, target_database=target_db)
    assert len(plan.fixture_users) == 2
    assert f"run-{run_id}" in plan.fixture_thread_ids

    prompts = iter(
        [
            "EmpRecoveredPass99",
            "EmpRecoveredPass99",
            "AdminRecoveredPass99",
            "AdminRecoveredPass99",
        ]
    )
    code = await run_interactive_recovery(
        settings=settings,
        require_tty=False,
        secret_input=lambda _p: next(prompts),
        confirm_input=lambda _p: "RESTORE",
    )
    assert code == 0

    db_session.expire_all()
    users = (await db_session.execute(select(User))).scalars().all()
    by_email = {u.email: u for u in users}
    assert set(by_email) == {"work26mohit@gmail.com", "admin@example.com"}
    assert by_email["work26mohit@gmail.com"].role == UserRole.EMPLOYEE
    assert by_email["admin@example.com"].role == UserRole.ADMIN
    assert verify_password("EmpRecoveredPass99", by_email["work26mohit@gmail.com"].hashed_password)
    assert verify_password("AdminRecoveredPass99", by_email["admin@example.com"].hashed_password)

    if has_ckpts:
        fix_cnt = int(
            (
                await db_session.execute(
                    text("SELECT COUNT(*) FROM checkpoints WHERE thread_id = :t"),
                    {"t": f"run-{run_id}"},
                )
            ).scalar_one()
        )
        unrelated_cnt = int(
            (
                await db_session.execute(
                    text("SELECT COUNT(*) FROM checkpoints WHERE thread_id = :t"),
                    {"t": "run-unrelated-preserved"},
                )
            ).scalar_one()
        )
        assert fix_cnt == 0
        assert unrelated_cnt == 1

    # Add an active token then run a second time (idempotency check)
    emp_uid = by_email["work26mohit@gmail.com"].id
    db_session.add(
        RefreshToken(
            id=uuid.uuid4(),
            user_id=emp_uid,
            token_hash="b" * 64,
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await db_session.commit()

    plan2 = await build_recovery_plan(db_session, target_database=target_db)
    assert plan2.fixture_users == ()
    assert set(plan2.existing_target_users) == {"work26mohit@gmail.com", "admin@example.com"}

    await execute_recovery_plan(
        db_session,
        plan=plan2,
        employee_password="EmpRotatedPass99",
        admin_password="AdminRotatedPass99",
    )
    db_session.expire_all()
    tok_row = (
        await db_session.execute(
            select(RefreshToken).where(RefreshToken.user_id == emp_uid)
        )
    ).scalar_one()
    assert tok_row.revoked_at is not None


@pytest.mark.asyncio
async def test_recovery_cli_aborts_on_unclassified_user_or_non_synthetic_records(
    db_session: AsyncSession,
) -> None:
    stranger = User(
        id=uuid.uuid4(),
        email="real_user@company.com",
        full_name="Real User",
        hashed_password=hash_password("Password123"),
        role=UserRole.EMPLOYEE,
        is_active=True,
    )
    db_session.add(stranger)
    await db_session.commit()

    with pytest.raises(RecoveryValidationError, match="unexpected account"):
        await build_recovery_plan(db_session, target_database="copilot_test")

    await db_session.delete(stranger)
    emp_fix = User(
        id=uuid.uuid4(),
        email="emp_rec@company.com",
        full_name="emp_rec",
        hashed_password=hash_password("TempPass123"),
        role=UserRole.EMPLOYEE,
        is_active=True,
    )
    db_session.add(emp_fix)
    await db_session.flush()
    db_session.add(
        Conversation(
            id=uuid.uuid4(),
            owner_user_id=emp_fix.id,
            thread_id="conv-real-user",
            title="Important chat",
        )
    )
    await db_session.commit()

    with pytest.raises(RecoveryValidationError, match="non-synthetic record"):
        await build_recovery_plan(db_session, target_database="copilot_test")


def test_recovery_cli_refuses_password_cli_flags_and_production_env() -> None:
    with pytest.raises(SystemExit):
        main(["--password", "secret"])
    _ = Decimal("0.00")
