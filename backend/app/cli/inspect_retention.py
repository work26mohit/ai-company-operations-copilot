"""Read-only telemetry, evaluation, and LangGraph checkpoint retention inspection CLI.

Never executes DELETE, UPDATE, or TRUNCATE statements; reports current row counts,
timestamp spans, table disk sizes, and candidate counts under proposed retention windows.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import column, create_engine, func, select, table, text
from sqlalchemy.engine import Connection

from app.core.config import get_settings


@dataclass(frozen=True, slots=True)
class RetentionTableReport:
    """Read-only storage and candidate retention summary for a single table."""

    table_name: str
    total_rows: int
    oldest_timestamp: str | None
    newest_timestamp: str | None
    total_bytes: int | None
    retention_days: int
    cutoff_utc: str
    candidate_rows: int | None
    protection_rule: str


def _table_exists(conn: Connection, table_name: str) -> bool:
    return (
        conn.execute(
            text("SELECT to_regclass(:rel)"),
            {"rel": f"public.{table_name}"},
        ).scalar_one_or_none()
        is not None
    )


def _safe_table_stats(
    conn: Connection,
    *,
    table_name: str,
    ts_column: str | None,
    retention_days: int,
    candidate_where_sql: str | None,
    cutoff_dt: datetime,
    table_alias: str | None = None,
) -> RetentionTableReport:
    if not _table_exists(conn, table_name):
        return RetentionTableReport(
            table_name=table_name,
            total_rows=0,
            oldest_timestamp=None,
            newest_timestamp=None,
            total_bytes=None,
            retention_days=retention_days,
            cutoff_utc=cutoff_dt.isoformat(),
            candidate_rows=None,
            protection_rule="table_absent",
        )

    base_tbl = table(table_name)
    tbl: Any = base_tbl.alias(table_alias) if table_alias else base_tbl
    total_rows = int(conn.execute(select(func.count()).select_from(tbl)).scalar_one() or 0)
    total_bytes = conn.execute(
        text("SELECT pg_total_relation_size(CAST(:rel AS regclass))"),
        {"rel": f'public."{table_name}"'},
    ).scalar_one_or_none()

    oldest_iso: str | None = None
    newest_iso: str | None = None
    if ts_column is not None:
        ts_col: Any = column(ts_column)
        row = conn.execute(
            select(func.min(ts_col), func.max(ts_col)).select_from(tbl)
        ).fetchone()
        if row is not None:
            if row[0] is not None:
                oldest_iso = row[0].isoformat() if hasattr(row[0], "isoformat") else str(row[0])
            if row[1] is not None:
                newest_iso = row[1].isoformat() if hasattr(row[1], "isoformat") else str(row[1])

    candidate_rows: int | None = None
    if candidate_where_sql is not None:
        candidate_rows = int(
            conn.execute(
                select(func.count()).select_from(tbl).where(text(candidate_where_sql)),
                {"cutoff": cutoff_dt},
            ).scalar_one()
            or 0
        )

    return RetentionTableReport(
        table_name=table_name,
        total_rows=total_rows,
        oldest_timestamp=oldest_iso,
        newest_timestamp=newest_iso,
        total_bytes=int(total_bytes) if total_bytes is not None else None,
        retention_days=retention_days,
        cutoff_utc=cutoff_dt.isoformat(),
        candidate_rows=candidate_rows,
        protection_rule=(
            "Read-only dry-run estimate; automatic pruning disabled and active "
            "conversations/approvals/running workflows are always excluded."
        ),
    )


def inspect_retention_report(
    *,
    telemetry_days: int = 90,
    evaluation_days: int = 180,
    agent_run_days: int = 180,
    security_event_days: int = 90,
    checkpoint_days: int = 90,
) -> dict[str, Any]:
    """Inspect current table growth and dry-run retention candidates without deleting rows."""
    settings = get_settings()
    now = datetime.now(UTC)
    engine = create_engine(settings.sync_database_url)
    reports: list[RetentionTableReport] = []

    try:
        with engine.connect() as conn:
            db_name = str(conn.execute(text("SELECT current_database()")).scalar_one())
            reports.append(
                _safe_table_stats(
                    conn,
                    table_name="llm_usage_events",
                    ts_column="created_at",
                    retention_days=telemetry_days,
                    cutoff_dt=now - timedelta(days=telemetry_days),
                    candidate_where_sql="created_at < :cutoff",
                )
            )
            reports.append(
                _safe_table_stats(
                    conn,
                    table_name="evaluation_runs",
                    ts_column="created_at",
                    retention_days=evaluation_days,
                    cutoff_dt=now - timedelta(days=evaluation_days),
                    candidate_where_sql=(
                        "created_at < :cutoff AND status NOT IN ('pending', 'running')"
                    ),
                )
            )
            reports.append(
                _safe_table_stats(
                    conn,
                    table_name="evaluation_results",
                    ts_column="created_at",
                    retention_days=evaluation_days,
                    cutoff_dt=now - timedelta(days=evaluation_days),
                    candidate_where_sql="created_at < :cutoff",
                )
            )
            reports.append(
                _safe_table_stats(
                    conn,
                    table_name="agent_runs",
                    ts_column="created_at",
                    retention_days=agent_run_days,
                    cutoff_dt=now - timedelta(days=agent_run_days),
                    candidate_where_sql=(
                        "created_at < :cutoff AND execution_status NOT IN "
                        "('running', 'awaiting_approval') AND approval_request_id IS NULL"
                    ),
                )
            )
            reports.append(
                _safe_table_stats(
                    conn,
                    table_name="security_events",
                    ts_column="created_at",
                    retention_days=security_event_days,
                    cutoff_dt=now - timedelta(days=security_event_days),
                    candidate_where_sql="created_at < :cutoff",
                )
            )
            ckpt_cutoff = now - timedelta(days=checkpoint_days)
            # Only consider checkpoints whose conversation thread_id and agent_run thread_id
            # ('run-<id>') are older than the cutoff and have no running or approval workflows.
            ckpt_where = (
                "NOT EXISTS ("
                "SELECT 1 FROM conversations c "
                "WHERE c.thread_id = ckpt_t.thread_id AND ("
                "c.updated_at >= :cutoff "
                "OR EXISTS ("
                "SELECT 1 FROM agent_runs ar "
                "WHERE ar.conversation_id = c.id "
                "AND ar.execution_status IN ('running', 'awaiting_approval')"
                ") OR EXISTS ("
                "SELECT 1 FROM approval_requests req "
                "WHERE req.conversation_id = c.id "
                "AND req.status IN ('pending', 'approved', 'executing')"
                ")"
                ")"
                ") AND NOT EXISTS ("
                "SELECT 1 FROM agent_runs ar "
                "WHERE ('run-' || ar.id::text) = ckpt_t.thread_id AND ("
                "ar.created_at >= :cutoff "
                "OR ar.execution_status IN ('running', 'awaiting_approval') "
                "OR ar.approval_request_id IS NOT NULL"
                ")"
                ")"
            )
            for tbl in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                reports.append(
                    _safe_table_stats(
                        conn,
                        table_name=tbl,
                        ts_column=None,
                        retention_days=checkpoint_days,
                        cutoff_dt=ckpt_cutoff,
                        candidate_where_sql=ckpt_where,
                        table_alias="ckpt_t",
                    )
                )
    finally:
        engine.dispose()

    return {
        "database": db_name,
        "inspected_at_utc": now.isoformat(),
        "automatic_cleanup_enabled": False,
        "tables": [asdict(r) for r in reports],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only retention dry-run inspector.")
    parser.add_argument("--telemetry-days", type=int, default=90)
    parser.add_argument("--evaluation-days", type=int, default=180)
    parser.add_argument("--agent-run-days", type=int, default=180)
    parser.add_argument("--security-event-days", type=int, default=90)
    parser.add_argument("--checkpoint-days", type=int, default=90)
    args = parser.parse_args()

    payload = inspect_retention_report(
        telemetry_days=args.telemetry_days,
        evaluation_days=args.evaluation_days,
        agent_run_days=args.agent_run_days,
        security_event_days=args.security_event_days,
        checkpoint_days=args.checkpoint_days,
    )
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
