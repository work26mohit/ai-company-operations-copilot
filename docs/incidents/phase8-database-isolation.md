# Incident Report: Phase 8 Development Database Truncation & Test Isolation Failure

- **Incident ID:** `INC-2026-12-17-DB-ISOLATION`
- **Severity:** Critical (Development Data Loss; Mandatory Release Blocker Before Phase 9)
- **Date Detected:** `2026-12-17`
- **Status:** Root cause confirmed, local data preserved via `pg_dump`/volume backup, permanent preventive controls implemented (`Phase 8.1`).

---

## 1. Incident Timeline (UTC)

| Timestamp | Event |
|---|---|
| `2026-12-10` – `2026-12-16` | Development accounts (`work26mohit@gmail.com` Employee, `admin@example.com` Admin), knowledge documents (`cd5c0b1c-...pdf` with `210` FAISS vectors, `5be734ce-...pdf` with `10` FAISS vectors), business records, conversations, and research reports existed in `copilot_db` and `/app/data`. |
| `2026-12-17 ~12:52 UTC` | During Phase 8 final verification, `pytest tests/integration -v` and `pytest tests/security -v` were executed via `docker compose exec -T backend` **without** passing `TEST_DATABASE_URL`, `TEST_REDIS_URL`, or an isolated `DATA_DIR` in the process environment. |
| `2026-12-17 12:52:04–12:52:10 UTC` | The integration `client` fixture truncated all application tables in `copilot_db` across test cases. `tests/integration/test_phase8_reliability.py::test_approval_resumption_timeout_enters_pending_reconciliation_then_recovers` seeded ephemeral test accounts (`emp_rec@company.com`, `admin_rec@company.com`), synthetic business rows (`CUST-1001`–`CUST-1010`), and approved synthetic ticket `TKT-1009`. The final test in that file (`test_request_body_size_limit_returns_413_and_rate_limiter_enforces_429`) requested only `db_engine` (not `client`), leaving test #4's synthetic rows behind in `copilot_db`. |
| `2026-12-17 13:32–13:34 UTC` | Automated document tests / background Celery task execution also wrote small `.txt` artifacts (`5ed357fc-...txt`, `c7ad630c-...txt`) into `/app/data/uploads/users/` on the shared `copilot_data` volume because `default_enqueue_ingestion` targeted the container's Redis DB `0` broker (`worker` container) and `get_test_settings()` did not enforce an isolated `data_dir`. |
| `2026-12-17 ~18:00 UTC` | Developer reported HTTP `401 Unauthorized` for both `work26mohit@gmail.com` and `admin@example.com`. Phase 8.1 read-only forensics confirmed those rows were absent from `copilot_db` and only `emp_rec@company.com` / `admin_rec@company.com` existed. |
| `2026-12-17 18:14:55 UTC` | Pre-recovery snapshots created and verified outside Docker volumes (`backups/pre_recovery_20261217T181455Z/`). |

---

## 2. Confirmed Root Cause

A combination of **unsafe container environment precedence**, **silent test fixture fallback**, and **missing database/role/storage enforcement**:

1. **Unsafe Environment Variable Precedence (`docker-compose.yml` + `conftest.py`):**
   - `docker-compose.yml` injects `DATABASE_URL=.../copilot_db`, `REDIS_URL=redis://redis:6379/0`, and `DATA_DIR=/app/data` into the `backend` and `worker` containers.
   - `backend/tests/conftest.py` previously called `os.environ.setdefault("DATABASE_URL", ".../copilot_test")` and `os.environ.setdefault("REDIS_URL", "redis://redis:6379/1")`. `os.environ.setdefault` is a **no-op** whenever a variable is already defined in the container environment, so `DATABASE_URL` remained pointed at `copilot_db` and `REDIS_URL` remained pointed at DB `0`.

2. **Test Fixture Fallback Behavior (`get_test_settings()`):**
   - `get_test_settings()` previously evaluated:
     ```python
     os.environ.get("TEST_DATABASE_URL", os.environ.get("DATABASE_URL", ".../copilot_test"))
     os.environ.get("TEST_REDIS_URL", os.environ.get("REDIS_URL", "redis://redis:6379/1"))
     ```
   - Whenever `TEST_DATABASE_URL` or `TEST_REDIS_URL` was omitted, `conftest.py` silently fell back to the live development `DATABASE_URL` (`copilot_db`) and `REDIS_URL` (`/0`).
   - `get_test_settings()` did not override `data_dir`, leaving `DATA_DIR=/app/data` in force unless an individual test passed `tmp_path`, and `default_enqueue_ingestion` in `DocumentService` still pushed tasks to the module-level `celery_app` broker on Redis DB `0` (consumed by the live `worker` container).

3. **Destructive `TRUNCATE` Without Target Verification:**
   - The `db_session` and `client` fixtures in `conftest.py` executed `TRUNCATE TABLE ... RESTART IDENTITY CASCADE` (and truncated `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`) **without** asserting `TEST_DATABASE_URL` presence, verifying `SELECT current_database()`, or using an unprivileged PostgreSQL test role.

4. **Shared PostgreSQL Superuser Role & Default `PUBLIC` Privileges:**
   - Automated tests connected as the same `copilot` superuser role that owns `copilot_db`, and PostgreSQL `copilot_db` retained default `PUBLIC` `CONNECT` privileges, so PostgreSQL itself could not block a misrouted test connection.

*(Note: Phase 8 live verification/cleanup scripts `scratch/live_verify_phase8.py` and `scratch/cleanup_live_phase8.py` only created and cleaned `p8_live_%` / `L8-%` artifacts and did **not** cause the loss of `work26mohit@gmail.com` or `admin@example.com`.)*

---

## 3. Affected Databases, Tables, Data Loss & Surviving Files

### Affected Target
- **`copilot_db`** (PostgreSQL development database) and **`redis://redis:6379/0`** (development Redis DB `0`, plus `copilot_data` volume `/app/data`).

### Tables Truncated in `copilot_db`
- **Lost Development Rows (no PostgreSQL archive/dump existed prior to `2026-12-17 18:14:55Z`; PostgreSQL `archive_mode = off`):**
  - `users` (including `work26mohit@gmail.com` and `admin@example.com`), `refresh_tokens`
  - `documents`, `document_chunks` (metadata rows lost; `0` rows remaining)
  - `conversations`, `conversation_messages` (`0` rows remaining)
  - `research_reports`, `research_sources` (`0` rows remaining)
  - `customers`, `orders`, `order_items`, `invoices`, `payments`, `refunds`, `support_tickets` (prior dev rows replaced by `test_phase8_reliability.py` synthetic fixture rows owned by `emp_rec@company.com`)
  - `agent_runs`, `tool_executions`, `approval_requests`, `approval_audit_logs`, `security_events`
- **Surviving Test-Artifact State Preserved Before Recovery (`backups/pre_recovery_20261217T181455Z/`):**
  - Ephemeral fixture accounts `emp_rec@company.com` (`employee`) and `admin_rec@company.com` (`admin`), synthetic dataset (`10` customers, `20` orders, `21` order items, `20` invoices, `18` payments, `3` refunds, `9` support tickets including `TKT-1009`), `1` agent run, `1` tool execution, `1` approval request, `4` approval audit logs, `126` `checkpoints` across `run-*` threads, `2` `refresh_tokens`.
- **Surviving Storage Files on `/app/data` (`copilot_data` volume, exported read-only to `recovered_documents/export_20261217T181455Z/`):**
  - `8` uploaded files (`2` PDFs including the `303,515`-byte PDF `cd5c0b1c-6205-4912-a045-d30c7bf939eb.pdf` with `210` orphaned FAISS vectors and `5be734ce-c82f-44e8-abc9-0e87d0d4175b.pdf`, plus `6` `.txt` files) and associated orphaned FAISS/BM25 directory trees.
  - Because BM25 (`index.json`) and FAISS (`metadata.json`) do not store original filenames and PostgreSQL `documents` rows were truncated, historical document ownership and original filenames cannot be reconstructed automatically; files are preserved for manual review and re-ingestion through the Knowledge Base UI.

---

## 4. Recovery Procedure (Phase 8.1)

1. Captured verified pre-recovery backups (`pg_dump -Fc` + `tar.gz` of `/app/data`, SHA-256 verified) under `backups/pre_recovery_20261217T181455Z/`.
2. Exported all surviving uploaded files from `/app/data/uploads/` with SHA-256 checksums into `recovered_documents/export_20261217T181455Z/` without mutating `copilot_data` or re-attaching stale vector/BM25 indexes.
3. Implemented permanent PostgreSQL role, database, Redis, Celery, checkpoint, and storage isolation controls (Section 5) before touching any account.
4. Restored `work26mohit@gmail.com` (`employee`) and `admin@example.com` (`admin`) via the interactive CLI (`backend/app/cli/recover_accounts.py` using `getpass` hidden input and Argon2id `hash_password`), cleaning only the verified synthetic `emp_rec@company.com` / `admin_rec@company.com` fixture records without using `TRUNCATE`.
5. Re-seeded clean Phase 5 synthetic business records under `work26mohit@gmail.com` via `python -m app.cli.seed_business_data --owner-email work26mohit@gmail.com`.

---

## 5. Preventive Controls Implemented

- **Fail-Closed Test Isolation (`backend/app/core/test_isolation.py` + `backend/tests/conftest.py`):**
  - Requires explicit `TEST_DATABASE_URL`, `TEST_REDIS_URL`, `TEST_REDIS_NAMESPACE`, and isolated `TEST_DATA_DIR` (or pytest temp path).
  - Completely eliminates `os.environ.setdefault` and fallbacks to `DATABASE_URL` / `REDIS_URL`.
  - Rejects `copilot_db`, `postgres`, `template0`, `template1`, and any non-`copilot_test` database target.
  - Verifies live `SELECT current_database()`, `current_user`, and PostgreSQL role privileges (`rolsuper = false`, `rolcreatedb = false`, `rolcreaterole = false`, `current_user != 'copilot'`) immediately before Alembic migrations, `TRUNCATE`, or destructive fixture setup.
  - Enforces runtime guard inside `create_app()` whenever `app_env == "test"` so dependency overrides or direct app instantiation cannot touch `copilot_db`, `copilot`, Redis DB `0`, or `/app/data`.
- **Dedicated Least-Privilege PostgreSQL Test Role (`copilot_test_runner`):**
  - `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION`.
  - Granted privileges exclusively on `copilot_test`; `PUBLIC` `CONNECT`/`CREATE`/`USAGE` and `copilot_test_runner` privileges revoked from `copilot_db`, `postgres`, and `template1`.
- **Redis, Checkpoint, Storage & Celery Isolation:**
  - Rejects Redis DB `0` and requires explicit `TEST_REDIS_NAMESPACE` (`copilot_test:` prefix for `RedisRateLimiter`, `ThreadLockHandle`, and `user_write_lock`); cleanup uses scoped `SCAN` + `DELETE` on `f"{namespace}*"` (never `FLUSHALL`).
  - Checkpointer uses only validated `copilot_test` URL.
  - Storage defaults to isolated pytest temporary directories (`TEST_DATA_DIR` / `tmp_path_factory`) and rejects `/app/data` or `./data`.
  - Test `autouse` isolation stubs `default_enqueue_ingestion` and `default_enqueue_reindex` and rejects unsafe Celery configs pointing to Redis DB `0`, `copilot_db`, or `/app/data`.
- **Standardized Safe Test Runner (`scripts/run-tests.ps1`) & Backup/Restore Toolkit (`scripts/backup.ps1`, `scripts/restore-verify.ps1`).**

---

## 6. Documentation Corrections

Previous notes in `docs/TESTING.md` (Section 11) and `CHANGELOG.md` (`[0.8.0]`) stated that all Phase 8 integration and security checks ran against the isolated `copilot_test` database and Redis `/1`. Investigation proved that the `docker compose exec -T backend pytest tests/integration` and `tests/security` invocations during final Phase 8 verification omitted the `TEST_DATABASE_URL` / `TEST_REDIS_URL` environment wrapper and actually executed against `copilot_db` and Redis DB `0`. Both documents have been corrected with explicit incident cross-references.

---

## 7. Remaining Limitations & Tracked Deferred Issues

- **Shared PostgreSQL & Redis Server Daemons:** Test containers connect to the same local Docker `postgres` and `redis` instances (using separate database `copilot_test` + restricted role `copilot_test_runner` + Redis DB `/1` + key prefix `copilot_test:`), rather than dedicated separate container daemons (to preserve the constrained `3.68 GiB` Docker memory envelope).
- **Historical DB State:** Because PostgreSQL `archive_mode` was `off` and no prior SQL dump existed, original user passwords, chat history, research reports, and document metadata rows from before `2026-12-17 12:52 UTC` are unrecoverable from PostgreSQL.
- **Tracked Technical Issues (Scheduled for Dedicated Post-8.1 Verification, Not Phase 9 Scope):**
  1. LangGraph checkpoint deserialization warning for `ResearchReportStatus`.
  2. Numeric `total_tokens` telemetry being overly redacted by output/log guardrails.
  3. Abandoned LLM executor work accumulation under repeated provider timeouts.
  4. LangGraph PostgreSQL checkpoint retention / pruning policy.
  5. Monthly Tavily credit budget enforcement across billing cycles.
