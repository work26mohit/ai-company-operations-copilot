# Backup & Restore Guide (`copilot_db` & `copilot_data`)

This toolkit provides local, zero-cost, SHA-256-verified backups and isolated restore verification for PostgreSQL (`copilot_db`) and document/index storage (`copilot_data` -> `/app/data`).

Backups are stored locally under `backups/` (outside Docker volumes) and excluded from Git via `.gitignore`. Old backups are **never deleted automatically**.

---

## 1. Creating a Verified Backup

```powershell
powershell -ExecutionPolicy Bypass -File scripts/backup.ps1 -Label manual
```

Outputs created under `backups/manual_<UTC_TIMESTAMP>/`:
- `copilot_db_<UTC_TIMESTAMP>.dump` — PostgreSQL custom-format archive (`pg_dump -Fc`)
- `copilot_data_<UTC_TIMESTAMP>.tar.gz` — Full `/app/data` archive (`uploads/`, `faiss/`, `bm25/`)
- `manifest.json` — Timestamp, file sizes, SHA-256 digests, `pg_restore --list` TOC entry count, `table_row_counts`, and storage member counts.

---

## 2. Verifying Restorability Safely (Disposable Targets Only)

`scripts/restore-verify.ps1` verifies SHA-256 checksums, restores PostgreSQL into a **disposable verification database** (`copilot_restore_verify` by default — explicitly forbidding `copilot_db`, `copilot_test`, `postgres`, `template0`, `template1`), compares all table row counts against `manifest.json`, extracts `copilot_data_*.tar.gz` into a temporary verification directory with path-traversal guards, checks extracted file counts, and cleans up ONLY the disposable targets:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/restore-verify.ps1 -BackupDir backups/pre_recovery_<UTC_TIMESTAMP>
```

---

## 3. Database & Storage Consistency Considerations

- PostgreSQL stores authoritative `documents` and `document_chunks` metadata, while `/app/data` stores uploaded source files, FAISS vectors, and BM25 JSON corpora.
- To avoid transient mismatches during active ingestion in production, pause/drain Celery ingestion workers briefly (or schedule backups during low-traffic windows) before taking paired PostgreSQL + volume snapshots, or verify/reindex any `processing` documents after a restore (`POST /api/v1/documents/reindex`).

---

## 4. Manual Disaster Recovery Procedure (Explicit Operator Action)

Never run destructive restore steps without taking a fresh pre-restore snapshot first:

```powershell
# 1. Inspect manifest and verify checksums + disposable restore first
powershell -ExecutionPolicy Bypass -File scripts/restore-verify.ps1 -BackupDir backups/<BACKUP_FOLDER>

# 2. Only if full production/dev restore is explicitly intended:
# Stop backend & worker so no active writes occur during restore
docker compose stop backend worker
cmd /c "docker compose exec -T postgres sh -c ""pg_restore -U `$POSTGRES_USER -d `$POSTGRES_DB --clean --if-exists --no-owner"" < backups/<BACKUP_FOLDER>/copilot_db_<TS>.dump"
# Restore /app/data volume cleanly if required, then restart backend & worker
docker compose up -d backend worker
```

---

## 5. Proposed Retention Policy (For Future Approval)

- **Local Development:** Keep last `7` daily snapshots + manual pre-phase/pre-migration snapshots (manual cleanup only; no auto-deletion enabled yet).
- **AWS Production Target (`EC2 + S3`):**
  - Enable PostgreSQL continuous archiving or scheduled nightly `pg_dump -Fc` + `/app/data` sync to a versioned, SSE-KMS/SSE-S3 encrypted S3 bucket with Block Public Access enabled.
  - Retain `7` daily snapshots, `4` weekly snapshots, and `3` monthly snapshots via S3 Lifecycle rules, plus monthly automated restore verification against a disposable DB.
