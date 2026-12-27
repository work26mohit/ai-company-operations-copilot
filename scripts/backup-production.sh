#!/usr/bin/env bash
set -euo pipefail
umask 077
export MSYS_NO_PATHCONV=1

host_path() {
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -m "$1"
  else
    printf '%s\n' "$1"
  fi
}

# ==============================================================================
# AI Company Operations Copilot — Production Backup Script (Phase 10.3)
# Captures consistent PostgreSQL (pg_dump -Fc) + /app/data (uploads/faiss/bm25),
# verifies SHA-256 checksums, writes manifest.json + SHA256SUMS, and uploads to
# private SSE-S3 versioned bucket (or creates verified local-only backup).
# ==============================================================================

ENV_FILE=".env.production"
COMPOSE_FILE="docker-compose.prod.yml"
OUTPUT_ROOT="/var/backups/smartcopilot-ai"
S3_BUCKET="${BACKUP_S3_BUCKET:-smartcopilot-ai-prod-backups}"
S3_PREFIX="${BACKUP_S3_PREFIX:-backups/}"
AWS_REGION="${AWS_REGION:-ap-southeast-2}"
AWS_CLI_BIN="${AWS_CLI_BIN:-aws}"
LOCK_FILE="${BACKUP_LOCK_FILE:-/tmp/smartcopilot-backup.lock}"
MIN_FREE_MB="${BACKUP_MIN_FREE_MB:-1024}"
WAIT_IDLE_SECONDS="${BACKUP_WAIT_IDLE_SECONDS:-15}"
LOCAL_ONLY=0
SKIP_WRITER_STOP=0
ALLOW_EMPTY_ARCHIVE=0

usage() {
  cat <<'EOF'
Usage: scripts/backup-production.sh [options]

Options:
  --env-file <path>           Production env file (default: .env.production; never .env/.env.test)
  --compose-file <path>       Production Compose file (default: docker-compose.prod.yml)
  --output-dir <path>         Local backup output directory (default: /var/backups/smartcopilot-ai)
  --s3-bucket <name>          S3 bucket (default: smartcopilot-ai-prod-backups)
  --s3-prefix <prefix>        Authorized S3 prefix (default: backups/)
  --aws-region <region>       AWS region (default: ap-southeast-2)
  --local-only                Create and verify local backup only (skip S3 upload)
  --min-free-mb <mb>          Minimum required free MB in output/temp paths (default: 1024)
  --wait-idle-seconds <sec>   Seconds to wait for active agent/worker jobs to drain (default: 15)
  --lock-file <path>          Lock file path preventing concurrent backups
  -h, --help                  Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --output-dir) OUTPUT_ROOT="$2"; shift 2 ;;
    --s3-bucket) S3_BUCKET="$2"; shift 2 ;;
    --s3-prefix) S3_PREFIX="$2"; shift 2 ;;
    --aws-region) AWS_REGION="$2"; shift 2 ;;
    --local-only) LOCAL_ONLY=1; shift ;;
    --min-free-mb) MIN_FREE_MB="$2"; shift 2 ;;
    --wait-idle-seconds) WAIT_IDLE_SECONDS="$2"; shift 2 ;;
    --lock-file) LOCK_FILE="$2"; shift 2 ;;
    --skip-writer-stop-for-test) SKIP_WRITER_STOP=1; shift ;;
    --allow-empty-data-test) ALLOW_EMPTY_ARCHIVE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

# ------------------------------------------------------------------------------
# 1. Fail-closed dependency, path, and concurrency lock checks
# ------------------------------------------------------------------------------
for cmd in docker python3 tar sha256sum df date; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: Required command '$cmd' is not available." >&2
    exit 1
  fi
done

if [ "$LOCAL_ONLY" -eq 0 ] && ! command -v "$AWS_CLI_BIN" >/dev/null 2>&1; then
  echo "ERROR: AWS CLI ('$AWS_CLI_BIN') not found. Use --local-only for offline backups." >&2
  exit 1
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: Environment file '$ENV_FILE' does not exist." >&2
  exit 1
fi
if [ ! -f "$COMPOSE_FILE" ]; then
  echo "ERROR: Compose file '$COMPOSE_FILE' does not exist." >&2
  exit 1
fi

ENV_BASENAME=$(basename "$ENV_FILE")
case "$ENV_BASENAME" in
  .env|.env.test|.env.example|.env.production.example)
    echo "SAFETY ABORT: Refusing non-deployment env file '$ENV_FILE'." >&2
    exit 1
    ;;
esac

case "$S3_PREFIX" in
  */) ;;
  *) S3_PREFIX="${S3_PREFIX}/" ;;
esac
if [ "$LOCAL_ONLY" -eq 0 ] && [ "$S3_PREFIX" != "backups/" ] && [[ "$S3_PREFIX" != backups/* ]]; then
  echo "SAFETY ABORT: S3 prefix must stay under authorized 'backups/' prefix (got '$S3_PREFIX')." >&2
  exit 1
fi

# Concurrency protection: prefer flock on Linux, fallback to atomic mkdir lock.
LOCK_DIR=""
if command -v flock >/dev/null 2>&1; then
  exec 200>"$LOCK_FILE"
  if ! flock -n 200; then
    echo "ERROR: Another backup process already holds lock '$LOCK_FILE'." >&2
    exit 1
  fi
else
  LOCK_DIR="${LOCK_FILE}.d"
  if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "ERROR: Another backup process already holds lock '$LOCK_DIR'." >&2
    exit 1
  fi
  echo "$$" > "$LOCK_DIR/pid"
fi

mkdir -p "$OUTPUT_ROOT"
chmod 700 "$OUTPUT_ROOT"
STAGING_DIR=$(mktemp -d "${OUTPUT_ROOT}/.staging.XXXXXX")
chmod 700 "$STAGING_DIR"

STOPPED_SERVICES=()
BACKUP_STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
BACKUP_TS=$(date -u +%Y%m%dT%H%M%SZ)
RAND_HEX=$(python3 -c 'import secrets; print(secrets.token_hex(4))')
BACKUP_ID="copilot-backup-${BACKUP_TS}-${RAND_HEX}"

# Parse required non-secret & connection parameters safely inside Python (no stdout secret printing).
read_env_field() {
  python3 - "$(host_path "$ENV_FILE")" "$1" <<'PY'
import sys
from pathlib import Path
env_path, key = Path(sys.argv[1]), sys.argv[2]
for line in env_path.read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    if k.strip() == key:
        v = v.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1]
        print(v)
        sys.exit(0)
PY
}

APP_ENV_VAL=$(read_env_field "APP_ENV")
COMPOSE_PROJECT=$(read_env_field "COMPOSE_PROJECT_NAME")
PG_DB=$(read_env_field "POSTGRES_DB")
PG_USER=$(read_env_field "POSTGRES_USER")
PG_PASSWORD=$(read_env_field "POSTGRES_PASSWORD")

if [ "$APP_ENV_VAL" != "production" ]; then
  echo "SAFETY ABORT: APP_ENV must be 'production' (got '${APP_ENV_VAL}')." >&2
  exit 1
fi
if [ -z "$COMPOSE_PROJECT" ] || [ "$COMPOSE_PROJECT" = "ai-company-operations-copilot" ]; then
  echo "SAFETY ABORT: COMPOSE_PROJECT_NAME must be explicitly configured and never development namespace." >&2
  exit 1
fi
if [ -z "$PG_DB" ] || [ "$PG_DB" = "copilot_db" ] || [ "$PG_DB" = "copilot_test" ] || [ "$PG_DB" = "postgres" ]; then
  echo "SAFETY ABORT: POSTGRES_DB '$PG_DB' is forbidden as a production backup source." >&2
  exit 1
fi
if [ -z "$PG_USER" ] || [ -z "$PG_PASSWORD" ]; then
  echo "ERROR: POSTGRES_USER and POSTGRES_PASSWORD must be set in '$ENV_FILE'." >&2
  exit 1
fi

compose_cmd() {
  local env_host
  env_host=$(host_path "$ENV_FILE")
  PROD_ENV_FILE="$env_host" docker compose --env-file "$env_host" -f "$COMPOSE_FILE" "$@"
}

cleanup() {
  local exit_code=$?
  if [ "${#STOPPED_SERVICES[@]}" -gt 0 ]; then
    local rev_services=()
    local idx
    for (( idx=${#STOPPED_SERVICES[@]}-1 ; idx>=0 ; idx-- )); do
      rev_services+=("${STOPPED_SERVICES[$idx]}")
    done
    echo "==> Restoring temporarily stopped services: ${rev_services[*]}..."
    if ! compose_cmd start "${rev_services[@]}" >/dev/null 2>&1; then
      echo "CRITICAL: Failed to restart services (${rev_services[*]}) during cleanup!" >&2
      exit_code=1
    fi
  fi
  rm -rf "$STAGING_DIR" || true
  if [ -n "$LOCK_DIR" ]; then
    rm -rf "$LOCK_DIR" || true
  fi
  exit "$exit_code"
}
trap cleanup EXIT INT TERM

# ------------------------------------------------------------------------------
# 2. Verify available disk space and live PostgreSQL target identity
# ------------------------------------------------------------------------------
FREE_MB=$(df -Pm "$OUTPUT_ROOT" | awk 'NR==2 {print $4}')
if [ "${FREE_MB:-0}" -lt "$MIN_FREE_MB" ]; then
  echo "ERROR: Insufficient free disk space in '$OUTPUT_ROOT' (${FREE_MB} MB < ${MIN_FREE_MB} MB)." >&2
  exit 1
fi

LIVE_DB_INFO=$(compose_cmd exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -At -c "SELECT current_database() || '|' || current_user;")
if [ "$LIVE_DB_INFO" != "${PG_DB}|${PG_USER}" ]; then
  echo "SAFETY ABORT: Connected DB mismatch (expected '${PG_DB}|${PG_USER}', got '${LIVE_DB_INFO}')." >&2
  exit 1
fi

ALEMBIC_REV=$(compose_cmd exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -At -c "SELECT version_num FROM alembic_version LIMIT 1;")
if [ -z "$ALEMBIC_REV" ]; then
  echo "ERROR: Unable to determine alembic_version from '$PG_DB'." >&2
  exit 1
fi

# ------------------------------------------------------------------------------
# 3. Inspect active application writers & Celery tasks before maintenance window
# ------------------------------------------------------------------------------
RUNNING_SERVICES=$(compose_cmd ps --services --status running || true)
is_running() {
  echo "$RUNNING_SERVICES" | grep -qx "$1"
}

check_active_work() {
  local active_counts
  active_counts=$(compose_cmd exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -At -c "
    SELECT
      (SELECT count(*) FROM agent_runs WHERE execution_status = 'running') +
      (SELECT count(*) FROM evaluation_runs WHERE status = 'running') +
      (SELECT count(*) FROM documents WHERE processing_status = 'processing');
  ")
  if [ "${active_counts:-0}" -gt 0 ]; then
    return 1
  fi
  if is_running "worker"; then
    local celery_out
    if ! celery_out=$(compose_cmd exec -T worker celery -A app.workers.celery_app:celery_app inspect active reserved --timeout=5 2>/dev/null); then
      return 1
    fi
    if ! python3 - "$celery_out" <<'PY'
import sys
text = sys.argv[1]
if "- empty -" in text:
    sys.exit(0)
sys.exit(1)
PY
    then
      return 1
    fi
  fi
  return 0
}

WAITED=0
while ! check_active_work; do
  if [ "$WAITED" -ge "$WAIT_IDLE_SECONDS" ]; then
    echo "ERROR: Active agent, evaluation, ingestion, or Celery tasks remain running after ${WAIT_IDLE_SECONDS}s; refusing unsafe backup." >&2
    exit 2
  fi
  sleep 3
  WAITED=$((WAITED + 3))
done

# ------------------------------------------------------------------------------
# 4. Controlled maintenance window: stop ONLY currently running writers
# ------------------------------------------------------------------------------
CONSISTENCY_STRATEGY="controlled_maintenance_window_writers_stopped"
if [ "$SKIP_WRITER_STOP" -eq 0 ]; then
  for svc in worker backend; do
    if is_running "$svc"; then
      echo "==> Stopping running writer service '$svc' for consistent snapshot..."
      compose_cmd stop "$svc" >/dev/null
      STOPPED_SERVICES+=("$svc")
    fi
  done
else
  CONSISTENCY_STRATEGY="live_snapshot_test_override"
fi

# ------------------------------------------------------------------------------
# 5. Capture PostgreSQL custom dump and application-data (/app/data) archive
# ------------------------------------------------------------------------------
DUMP_PATH="${STAGING_DIR}/postgres.dump"
DATA_PATH="${STAGING_DIR}/application-data.tar.gz"
MANIFEST_PATH="${STAGING_DIR}/manifest.json"
SUMS_PATH="${STAGING_DIR}/SHA256SUMS"
COMPLETE_PATH="${STAGING_DIR}/COMPLETE"

echo "==> Dumping PostgreSQL database '$PG_DB' (custom format)..."
compose_cmd exec -T -e PGPASSWORD="$PG_PASSWORD" postgres \
  pg_dump -U "$PG_USER" -d "$PG_DB" -Fc > "$DUMP_PATH"

if [ ! -s "$DUMP_PATH" ]; then
  echo "ERROR: PostgreSQL dump is empty." >&2
  exit 1
fi
TOC_ENTRIES=$(compose_cmd exec -T postgres pg_restore --list < "$DUMP_PATH" | grep -cvE '^[[:space:]]*(;|$)' || true)
if [ "${TOC_ENTRIES:-0}" -le 0 ]; then
  echo "ERROR: pg_restore --list returned 0 TOC entries." >&2
  exit 1
fi

echo "==> Archiving /app/data (uploads, faiss, bm25) preserving permissions..."
compose_cmd run --rm --no-deps -T --entrypoint sh backend -c 'tar -cpzf - -C /app/data .' > "$DATA_PATH"
if [ ! -s "$DATA_PATH" ]; then
  echo "ERROR: application-data.tar.gz is empty." >&2
  exit 1
fi

# Verify archive readability and ensure no secrets/env files slipped in.
ARCHIVE_CHECK=$(python3 - "$(host_path "$DATA_PATH")" "$ALLOW_EMPTY_ARCHIVE" <<'PY'
import hashlib, json, sys, tarfile
path, allow_empty = sys.argv[1], int(sys.argv[2])
files_meta = {}
counts = {"uploads": 0, "faiss": 0, "bm25": 0, "other": 0}
forbidden_hits = []
with tarfile.open(path, "r:gz") as tf:
    for m in tf.getmembers():
        clean = m.name.lstrip("./")
        if not clean or clean == ".":
            continue
        lower = clean.lower()
        base = lower.rsplit("/", 1)[-1]
        if base.startswith(".env") or base.endswith((".pem", ".key")):
            forbidden_hits.append(clean)
        if m.isfile():
            fobj = tf.extractfile(m)
            if fobj is None:
                raise SystemExit(f"Unreadable archive member: {m.name}")
            h = hashlib.sha256()
            size = 0
            for chunk in iter(lambda: fobj.read(65536), b""):
                size += len(chunk)
                h.update(chunk)
            files_meta[clean] = {"size_bytes": size, "sha256": h.hexdigest()}
            top = clean.split("/", 1)[0]
            if top in counts:
                counts[top] += 1
            else:
                counts["other"] += 1
if forbidden_hits:
    raise SystemExit(f"Forbidden secret-like files inside archive: {forbidden_hits}")
print(json.dumps({"file_count": len(files_meta), "component_counts": counts, "files": files_meta}))
PY
)

# Restart stopped writer services immediately after snapshot capture (minimizes downtime).
SERVICES_TO_START=()
if [ "${#STOPPED_SERVICES[@]}" -gt 0 ]; then
  for (( idx=${#STOPPED_SERVICES[@]}-1 ; idx>=0 ; idx-- )); do
    SERVICES_TO_START+=("${STOPPED_SERVICES[$idx]}")
  done
  echo "==> Restarting temporarily stopped services: ${SERVICES_TO_START[*]}..."
  STOPPED_SERVICES=()
  compose_cmd start "${SERVICES_TO_START[@]}" >/dev/null
fi

# Collect deterministic table row counts & md5 fingerprints for manifest verification.
ROW_COUNTS_JSON=$(compose_cmd exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -At -c "
WITH tbls AS (SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename)
SELECT json_object_agg(tablename, json_build_object(
  'count', (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I', tablename), false, true, '')))[1]::text::int,
  'row_md5', (xpath('/row/h/text()', query_to_xml(format('SELECT md5(coalesce(string_agg(t::text, chr(10) ORDER BY t::text), '''')) AS h FROM %I t', tablename), false, true, '')))[1]::text
)) FROM tbls;
")

GIT_REV=$(git rev-parse --short HEAD 2>/dev/null || echo "unknown")
SERVICES_JSON=$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' ${SERVICES_TO_START[@]+"${SERVICES_TO_START[@]}"})

python3 - "$BACKUP_ID" "$BACKUP_STARTED_AT" "$PG_DB" "$ALEMBIC_REV" "$COMPOSE_PROJECT" \
  "$GIT_REV" "$CONSISTENCY_STRATEGY" "$SERVICES_JSON" "$(host_path "$DUMP_PATH")" "$(host_path "$DATA_PATH")" \
  "$TOC_ENTRIES" "$ARCHIVE_CHECK" "$ROW_COUNTS_JSON" "$(host_path "$MANIFEST_PATH")" <<'PY'
import hashlib, json, sys
from pathlib import Path

(
    backup_id, created_at, db_name, alembic_rev, compose_project,
    git_rev, strategy, services_json, dump_p, data_p,
    toc_entries, archive_info_raw, tables_raw, out_path
) = sys.argv[1:]

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

dump_path = Path(dump_p)
data_path = Path(data_p)
archive_info = json.loads(archive_info_raw)
tables_info = json.loads(tables_raw)

manifest = {
    "backup_id": backup_id,
    "backup_format_version": "1.0",
    "created_at_utc": created_at,
    "application_name": "AI Company Operations Copilot",
    "environment": "production",
    "compose_project": compose_project,
    "git_revision": git_rev,
    "database_migration_revision": alembic_rev,
    "consistency_strategy": strategy,
    "services_temporarily_stopped": json.loads(services_json),
    "included_storage_components": [
        "postgresql_custom_dump",
        "uploads",
        "faiss",
        "bm25",
    ],
    "excluded_sensitive_or_transient": [
        ".env_files",
        "aws_credentials",
        "api_keys",
        "redis_transient_queues",
        "caddy_acme_keys",
        "live_pgdata_files",
    ],
    "database": {
        "database_name": db_name,
        "file": "postgres.dump",
        "size_bytes": dump_path.stat().st_size,
        "sha256": sha256_file(dump_path),
        "pg_restore_toc_entries": int(toc_entries),
        "tables": tables_info,
    },
    "storage": {
        "volume": f"{compose_project}_copilot_data",
        "file": "application-data.tar.gz",
        "size_bytes": data_path.stat().st_size,
        "sha256": sha256_file(data_path),
        "file_count": archive_info["file_count"],
        "component_counts": archive_info["component_counts"],
        "files": archive_info.get("files", {}),
    },
}
Path(out_path).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY

(cd "$STAGING_DIR" && sha256sum postgres.dump application-data.tar.gz manifest.json > SHA256SUMS)

# Publish local backup directory atomically before optional S3 upload.
FINAL_LOCAL_DIR="${OUTPUT_ROOT}/${BACKUP_ID}"
mv "$STAGING_DIR" "$FINAL_LOCAL_DIR"
chmod 700 "$FINAL_LOCAL_DIR"

# Re-point staging check so cleanup doesn't fail.
STAGING_DIR="${OUTPUT_ROOT}/.staging_done_${BACKUP_ID}"

# ------------------------------------------------------------------------------
# 6. Upload artifacts to S3 (or finalize local-only backup) and write COMPLETE
# ------------------------------------------------------------------------------
write_complete_marker() {
  local mode="$1"
  local s3_uri="$2"
  python3 - "$BACKUP_ID" "$mode" "$s3_uri" "$(host_path "${FINAL_LOCAL_DIR}/COMPLETE")" <<'PY'
import json, sys
from datetime import UTC, datetime
from pathlib import Path
Path(sys.argv[4]).write_text(
    json.dumps({
        "backup_id": sys.argv[1],
        "completed_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": sys.argv[2],
        "s3_uri": sys.argv[3] or None,
    }, indent=2) + "\n",
    encoding="utf-8",
)
PY
}

if [ "$LOCAL_ONLY" -eq 1 ]; then
  write_complete_marker "local_only" ""
  echo "Backup completed (local-only): ${FINAL_LOCAL_DIR}"
  exit 0
fi

echo "==> Uploading backup artifacts to s3://${S3_BUCKET}/${S3_PREFIX}${BACKUP_ID}/ (SSE-S3 AES256)..."
for fname in postgres.dump application-data.tar.gz manifest.json SHA256SUMS; do
  fpath="${FINAL_LOCAL_DIR}/${fname}"
  key="${S3_PREFIX}${BACKUP_ID}/${fname}"
  local_size=$(wc -c < "$fpath" | tr -d ' ')
  "$AWS_CLI_BIN" s3 cp "$fpath" "s3://${S3_BUCKET}/${key}" \
    --region "$AWS_REGION" --sse AES256 --only-show-errors

  head_json=$("$AWS_CLI_BIN" s3api head-object \
    --region "$AWS_REGION" --bucket "$S3_BUCKET" --key "$key")
  python3 - "$head_json" "$local_size" "$fname" <<'PY'
import json, sys
meta = json.loads(sys.argv[1])
expected_size = int(sys.argv[2])
fname = sys.argv[3]
if int(meta.get("ContentLength", -1)) != expected_size:
    raise SystemExit(f"ERROR: Uploaded size mismatch for {fname}: {meta.get('ContentLength')} != {expected_size}")
if meta.get("ServerSideEncryption") != "AES256":
    raise SystemExit(f"ERROR: Missing AES256 SSE on S3 object {fname}: {meta.get('ServerSideEncryption')}")
PY
done

write_complete_marker "s3_verified" "s3://${S3_BUCKET}/${S3_PREFIX}${BACKUP_ID}/"
"$AWS_CLI_BIN" s3 cp "${FINAL_LOCAL_DIR}/COMPLETE" \
  "s3://${S3_BUCKET}/${S3_PREFIX}${BACKUP_ID}/COMPLETE" \
  --region "$AWS_REGION" --sse AES256 --only-show-errors

head_complete=$("$AWS_CLI_BIN" s3api head-object \
  --region "$AWS_REGION" --bucket "$S3_BUCKET" --key "${S3_PREFIX}${BACKUP_ID}/COMPLETE")
python3 - "$head_complete" "$(wc -c < "${FINAL_LOCAL_DIR}/COMPLETE" | tr -d ' ')" <<'PY'
import json, sys
meta = json.loads(sys.argv[1])
if int(meta.get("ContentLength", -1)) != int(sys.argv[2]) or meta.get("ServerSideEncryption") != "AES256":
    raise SystemExit("ERROR: COMPLETE marker verification failed on S3.")
PY

echo "Backup completed and verified on S3: s3://${S3_BUCKET}/${S3_PREFIX}${BACKUP_ID}/"
