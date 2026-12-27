# Phase 10.3 — Production Persistent Storage, Backup & Disaster Recovery

**Target Production Environment:** `smartcopilot-ai-server` (`i-04e5a911b1a5e720f`, `m7i-flex.large`, `ap-southeast-2`, Ubuntu `26.04.1 LTS`, `/opt/smartcopilot-ai`, S3 bucket `smartcopilot-ai-prod-backups`, prefix `backups/`)  
**Phase Status:** Phase 10.3 Implemented & Verified in Isolated Smoke/Disposable Environment *(Systemd timer NOT installed or activated yet; awaits Stage 10.4/10.5 deployment)*

---

## 1. Persistent Storage Mapping (`docker-compose.prod.yml`)

All production volumes are isolated under `${COMPOSE_PROJECT_NAME:-copilot_prod}_*` on the encrypted `30 GiB gp3` EBS root/data volume:

| Volume / Path | Container Mount | Services | Contents & Durability Classification | Backup Strategy |
|---|---|---|---|---|
| `${COMPOSE_PROJECT_NAME}_pgdata` | `/var/lib/postgresql/data` | `postgres` | **Critical Durable:** All `30` tables (users, refresh tokens, documents, chunks, conversations, agent runs, tool executions, business records, approvals + audit logs, research reports/sources, security events, evaluation datasets/runs/results, `llm_usage_events`, `alembic_version`, LangGraph `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`) | Logical `pg_dump -Fc` -> `postgres.dump` *(never raw live PG directory copy)* |
| `${COMPOSE_PROJECT_NAME}_copilot_data` | `/app/data` | `backend`, `worker` | **Critical Durable:** `uploads/users/<uid>/<doc>.<ext>`, `faiss/<uid>/{index.faiss,metadata.json}`, `bm25/<uid>/index.json` | Compressed tarball `application-data.tar.gz` (`tar -cpzf`) preserving ownership/permissions + per-file SHA-256 manifest |
| `${COMPOSE_PROJECT_NAME}_redisdata` | `/data` | `redis` | **Transient + Soft Quotas:** Celery queue (`celery`), Celery results, `60s` rate-limit windows, active thread/index locks, Tavily hourly/daily/UTC-monthly budget counters (`rq:global_month:YYYYMM`) | **Not backed up / not restored** — avoids replaying stale Celery queues or expired locks after DR; after DR, inspect `RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET` if mid-month reset occurred |
| `${COMPOSE_PROJECT_NAME}_caddy_data` | `/data` | `proxy` | **Recreateable State:** Let's Encrypt ACME TLS certificates & account keys for `smartcopilot-ai.duckdns.org` | Persisted on EBS across restarts; excluded from app backups (ACME auto-reissues on fresh host, keeps TLS keys out of backup archives) |
| `${COMPOSE_PROJECT_NAME}_caddy_config` | `/config` | `proxy` | **Recreateable State:** Caddy runtime JSON config cache | Excluded |
| `/opt/smartcopilot-ai/.env.production` | `env_file` | `backend`, `worker`, `postgres`, `redis` | **Secrets (Excluded from Backups):** `JWT_SECRET_KEY`, DB passwords, `REDIS_PASSWORD`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TAVILY_API_KEY` | **Never** stored in S3 backups; recover separately from operator's secure password manager / encrypted vault |

---

## 2. Backup Consistency Strategy

`scripts/backup-production.sh` avoids database/filesystem drift between `documents`/`document_chunks` rows and `/app/data/{uploads,faiss,bm25}` using a **controlled maintenance window**:

1. **Fail-Closed Pre-Flight:** Verifies `APP_ENV=production`, non-dev `COMPOSE_PROJECT_NAME`, non-forbidden `POSTGRES_DB`, live PostgreSQL identity (`current_database()` + `current_user`), disk space (`--min-free-mb`, default `1024`), and exclusive concurrency lock (`flock` on Linux, atomic lock dir fallback).
2. **Active Work Check (Zero Blind Interruption):** Queries PostgreSQL for active `agent_runs` (`running`), `evaluation_runs` (`running`), or `documents` (`processing`), and inspects Celery (`celery inspect active reserved`). If active work is found, waits up to `--wait-idle-seconds` (`15s`); if still busy, **aborts cleanly (exit `2`) without interrupting active runs or taking an inconsistent backup**.
3. **Controlled Writer Pause:** Records currently running writer services (`worker`, `backend`) and stops **only** those running writers (`postgres` remains running for `pg_dump`). An `EXIT`/`INT`/`TERM` trap guarantees that **only the services stopped by the script** are restarted cleanly even if `pg_dump`, `tar`, or `aws s3 cp` fails.
4. **Atomic Capture & Immediate Restart:** Captures `pg_dump -Fc` (`postgres.dump`) + `tar -cpzf` (`application-data.tar.gz`) + validates both archives immediately (`pg_restore --list` + Python `tarfile` scan rejecting `.env*`/`.pem`/`.key`), then **immediately restarts** `backend` and `worker` before S3 upload so downtime stays brief.

> **Honest Guarantee Scope:** This is a **brief maintenance-window consistent snapshot**, not zero-downtime hot physical WAL replication.

---

## 3. Backup Format & Manifest

Each backup writes a unique UTC-stamped directory `backups/copilot-backup-<YYYYMMDDTHHMMSSZ>-<hex>/`:
- `postgres.dump` — PostgreSQL custom-format dump (`pg_dump -Fc`)
- `application-data.tar.gz` — `/app/data` archive preserving permissions (`uploads/`, `faiss/`, `bm25/`)
- `manifest.json` — Backup ID, format version `1.0`, UTC timestamp, Git revision, `alembic_version`, consistency strategy, stopped services, `pg_restore` TOC entry count, per-table counts + deterministic `row_md5` fingerprints, per-file `size_bytes` + `sha256` digests
- `SHA256SUMS` — SHA-256 checksums for `postgres.dump`, `application-data.tar.gz`, and `manifest.json`
- `COMPLETE` — Written locally and uploaded to S3 **only after** all 4 prior objects upload over HTTPS (`--sse AES256`) and pass `aws s3api head-object` `ContentLength` + `ServerSideEncryption == AES256` verification *(never using multipart ETag as SHA-256)*. Any backup missing `COMPLETE` is rejected by `restore-backup.sh`.

---

## 4. Required IAM Permissions (`SmartCopilotS3BackupPolicy`)

Configured on EC2 instance role `SmartCopilotEC2Role` (no static AWS keys required):
- `s3:GetBucketLocation`, `s3:ListBucket` scoped to `smartcopilot-ai-prod-backups` with `s3:prefix` `backups/*`
- `s3:PutObject`, `s3:GetObject`, `s3:AbortMultipartUpload` scoped to `arn:aws:s3:::smartcopilot-ai-prod-backups/backups/*` *(plus `s3:GetObjectVersion` if restoring versioned objects; no `s3:DeleteObject` required or used — `aws s3 sync --delete` is forbidden)*.

---

## 5. Commands Reference

### Production S3 Backup (on EC2 `/opt/smartcopilot-ai`)
```bash
./scripts/backup-production.sh \
  --env-file /opt/smartcopilot-ai/.env.production \
  --compose-file /opt/smartcopilot-ai/docker-compose.prod.yml \
  --output-dir /var/backups/smartcopilot-ai
```

### Local-Only Backup (No AWS Credentials / Network Required)
```bash
./scripts/backup-production.sh \
  --env-file /opt/smartcopilot-ai/.env.production \
  --compose-file /opt/smartcopilot-ai/docker-compose.prod.yml \
  --output-dir /var/backups/smartcopilot-ai \
  --local-only
```

### Safe Isolated Restore Verification (Local or S3)
```bash
# From S3 into a brand-new disposable DB + isolated directory:
./scripts/restore-backup.sh \
  --backup-id copilot-backup-20261227T020000Z-a1b2c3d4 \
  --env-file /opt/smartcopilot-ai/.env.production \
  --compose-file /opt/smartcopilot-ai/docker-compose.prod.yml \
  --expected-revision 0009_eval_observability \
  --drop-disposable-db \
  --cleanup-restore-dir

# From a local backup directory:
./scripts/restore-backup.sh \
  --local-dir /var/backups/smartcopilot-ai/copilot-backup-20261227T020000Z-a1b2c3d4 \
  --env-file /opt/smartcopilot-ai/.env.production \
  --compose-file /opt/smartcopilot-ai/docker-compose.prod.yml
```

*(Note: `restore-backup.sh` strictly forbids `copilot_db`, `copilot_test`, `copilot_db_prod`, `postgres`, `template0`, `template1`, any configured active `POSTGRES_DB`, or any already-existing database, and validates archive member paths against traversal/symlinks before extraction.)*

---

## 6. Systemd Daily Scheduling (Deferred Until Post-Deploy Verification)

Unit files are provided in `deploy/systemd/`:
- `deploy/systemd/smartcopilot-backup.service` (`oneshot`, runs as `deploy`, logs to `journald` under `smartcopilot-backup`)
- `deploy/systemd/smartcopilot-backup.timer` (`OnCalendar=*-*-* 02:00:00 UTC`, `Persistent=true`)

**Do NOT enable until Stage 10.5 deployment and an initial manual S3 backup + restore verification pass.** Installation steps on EC2 after Stage 10.5:
```bash
sudo mkdir -p /var/backups/smartcopilot-ai
sudo chown deploy:deploy /var/backups/smartcopilot-ai
sudo chmod 700 /var/backups/smartcopilot-ai
sudo cp deploy/systemd/smartcopilot-backup.service deploy/systemd/smartcopilot-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now smartcopilot-backup.timer
```

**Viewing Logs & Troubleshooting:**
```bash
systemctl list-timers smartcopilot-backup.timer
journalctl -u smartcopilot-backup.service -n 100 --no-pager
```
- **Exit `2` (Active operations):** An agent run, evaluation, or Celery document ingestion was still running after `--wait-idle-seconds`. Re-run after active task finishes or inspect `/api/v1/evaluations/runs` / `celery inspect active`.
- **S3 Upload Failure:** Local backup remains under `/var/backups/smartcopilot-ai/<backup-id>/` **without** a `COMPLETE` marker on S3; writer containers are already restarted automatically. Inspect IAM role/DNS/clock sync (`timedatectl`).

---

## 7. Manual Production Disaster Recovery Runbook (Future Operator Procedure Only)

`restore-backup.sh` is intentionally isolated-only and never overwrites a live production database. In an actual disaster on a fresh or recovered EC2 host:

1. **Recover Secrets Separately:** Recreate `/opt/smartcopilot-ai/.env.production` (`chmod 600`) from your password manager / secret vault (backups intentionally exclude `.env*`).
2. **Download & Verify Backup First:** Run `scripts/restore-backup.sh --backup-id <id> --drop-disposable-db` against a clean Postgres container to confirm `COMPLETE`, `SHA256SUMS`, `pg_restore`, and per-file checksums pass.
3. **Stop Application Writers:** `docker compose --env-file .env.production -f docker-compose.prod.yml stop worker backend proxy`.
4. **Restore PostgreSQL & `/app/data` Into Fresh Production Volumes:**
   - Start `postgres` cleanly (`init-roles.sh` creates `POSTGRES_APP_USER` on empty `pgdata`), extract `postgres.dump` with `pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error` (re-grant DML to `POSTGRES_APP_USER` if restoring onto a fresh DB), and extract `application-data.tar.gz` into the `/app/data` volume owned by `appuser`.
5. **Do Not Auto-Replay Pending Operations:** Inspect `approval_requests` (`status='pending'`) and `documents` (`processing_status='processing'`) before starting `worker`; stale `processing` documents recover via existing Phase 2 stale-recovery logic without auto-executing pending financial/approval actions.
6. **Start & Verify:** Start `backend` -> `worker` -> `proxy`, verify `/api/v1/health`, `/api/v1/readiness`, document search, and authentication.

---

## 8. RPO, RTO & Recovery Limitations

- **Target RPO:** **`24 hours`** once the daily `02:00 UTC` timer is activated (plus ad-hoc backups before upgrades/migrations).
- **Target RTO Considerations:** Depends on EC2 provisioning/image pull/download throughput and database/storage size; isolated smoke-test backup+restore timings are measured on synthetic data and do not represent full multi-gigabyte EC2 production transfer times.
- **Limitations:** Redis transient queues, rate-limit counters, and active locks are excluded; `.env.production` secrets must be recovered separately; local `/var/backups/smartcopilot-ai` retention cleanup on EC2 should be pruned only after verifying successful S3 upload.
