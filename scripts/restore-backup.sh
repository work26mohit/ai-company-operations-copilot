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
# AI Company Operations Copilot — Isolated Backup Restoration & Verification
# Restores a verified backup (local or S3) strictly into a BRAND-NEW isolated
# PostgreSQL database and isolated extraction directory. Never overwrites
# copilot_db, copilot_test, or an active production database/data directory.
# ==============================================================================

ENV_FILE=".env.production"
COMPOSE_FILE="docker-compose.prod.yml"
LOCAL_DIR=""
BACKUP_ID=""
S3_BUCKET="${BACKUP_S3_BUCKET:-smartcopilot-ai-prod-backups}"
S3_PREFIX="${BACKUP_S3_PREFIX:-backups/}"
AWS_REGION="${AWS_REGION:-ap-southeast-2}"
AWS_CLI_BIN="${AWS_CLI_BIN:-aws}"
TARGET_DB=""
RESTORE_DIR=""
EXPECTED_ALEMBIC_REV=""
MIN_FREE_MB="${RESTORE_MIN_FREE_MB:-1024}"
DROP_DISPOSABLE_DB=0
CLEANUP_RESTORE_DIR=0

usage() {
  cat <<'EOF'
Usage: scripts/restore-backup.sh [options]

Options:
  --local-dir <path>           Local backup directory containing COMPLETE, SHA256SUMS, manifest.json
  --backup-id <id>             Backup identifier to download from S3 (under authorized prefix)
  --s3-bucket <name>           S3 bucket (default: smartcopilot-ai-prod-backups)
  --s3-prefix <prefix>         S3 prefix (default: backups/)
  --aws-region <region>        AWS region (default: ap-southeast-2)
  --env-file <path>            Env file pointing at target Postgres instance (default: .env.production)
  --compose-file <path>        Compose file (default: docker-compose.prod.yml)
  --target-db <name>           New isolated database name (auto-generated if omitted; existing DBs rejected)
  --restore-dir <path>         Isolated target directory for extracted /app/data (auto-created if omitted)
  --expected-revision <rev>    Assert restored database alembic_version matches expected revision
  --min-free-mb <mb>           Minimum free MB before downloading/extracting (default: 1024)
  --drop-disposable-db         Drop disposable verification DB after checks pass (for automated tests)
  --cleanup-restore-dir        Remove isolated extraction directory after checks pass
  -h, --help                   Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --local-dir) LOCAL_DIR="$2"; shift 2 ;;
    --backup-id) BACKUP_ID="$2"; shift 2 ;;
    --s3-bucket) S3_BUCKET="$2"; shift 2 ;;
    --s3-prefix) S3_PREFIX="$2"; shift 2 ;;
    --aws-region) AWS_REGION="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --target-db) TARGET_DB="$2"; shift 2 ;;
    --restore-dir) RESTORE_DIR="$2"; shift 2 ;;
    --expected-revision) EXPECTED_ALEMBIC_REV="$2"; shift 2 ;;
    --min-free-mb) MIN_FREE_MB="$2"; shift 2 ;;
    --drop-disposable-db) DROP_DISPOSABLE_DB=1; shift ;;
    --cleanup-restore-dir) CLEANUP_RESTORE_DIR=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage; exit 1 ;;
  esac
done

for cmd in docker python3 tar sha256sum df date; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: Required command '$cmd' is not available." >&2
    exit 1
  fi
done

if [ -z "$LOCAL_DIR" ] && [ -z "$BACKUP_ID" ]; then
  echo "ERROR: Specify either --local-dir or --backup-id." >&2
  exit 1
fi
if [ -n "$LOCAL_DIR" ] && [ -n "$BACKUP_ID" ]; then
  echo "ERROR: --local-dir and --backup-id are mutually exclusive." >&2
  exit 1
fi
if [ ! -f "$ENV_FILE" ] || [ ! -f "$COMPOSE_FILE" ]; then
  echo "ERROR: Missing env file '$ENV_FILE' or compose file '$COMPOSE_FILE'." >&2
  exit 1
fi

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

PG_DB=$(read_env_field "POSTGRES_DB")
PG_USER=$(read_env_field "POSTGRES_USER")
PG_PASSWORD=$(read_env_field "POSTGRES_PASSWORD")

if [ -z "$TARGET_DB" ]; then
  TS_SAFE=$(date -u +%Y%m%dt%H%M%Sz)
  RAND_SAFE=$(python3 -c 'import secrets; print(secrets.token_hex(3))')
  TARGET_DB="copilot_restore_verify_${TS_SAFE}_${RAND_SAFE}"
fi

# Strict fail-closed rejection of development, test, system, or active production DB targets.
case "$TARGET_DB" in
  copilot_db|copilot_test|copilot_db_prod|postgres|template0|template1)
    echo "SAFETY ABORT: Refusing forbidden restore target database '$TARGET_DB'." >&2
    exit 1
    ;;
esac
if [ -n "$PG_DB" ] && [ "$TARGET_DB" = "$PG_DB" ]; then
  echo "SAFETY ABORT: Refusing restore into configured primary POSTGRES_DB '$PG_DB'." >&2
  exit 1
fi
if ! python3 - "$TARGET_DB" <<'PY'
import re, sys
if not re.fullmatch(r"[a-z][a-z0-9_]{2,62}", sys.argv[1]):
    raise SystemExit(1)
PY
then
  echo "SAFETY ABORT: Invalid isolated database name '$TARGET_DB' (use lowercase letters/digits/underscore)." >&2
  exit 1
fi

compose_cmd() {
  local env_host
  env_host=$(host_path "$ENV_FILE")
  PROD_ENV_FILE="$env_host" docker compose --env-file "$env_host" -f "$COMPOSE_FILE" "$@"
}

DOWNLOAD_STAGE=""
AUTO_RESTORE_DIR=0
CREATED_DB=0

cleanup() {
  local exit_code=$?
  if [ "$DROP_DISPOSABLE_DB" -eq 1 ] && [ "$CREATED_DB" -eq 1 ]; then
    compose_cmd exec -T -e PGPASSWORD="$PG_PASSWORD" postgres \
      psql -U "$PG_USER" -d postgres -c "DROP DATABASE IF EXISTS \"$TARGET_DB\";" >/dev/null 2>&1 || true
  fi
  if [ "$CLEANUP_RESTORE_DIR" -eq 1 ] && [ -n "$RESTORE_DIR" ] && [ -d "$RESTORE_DIR" ]; then
    rm -rf "$RESTORE_DIR" || true
  fi
  if [ -n "$DOWNLOAD_STAGE" ] && [ -d "$DOWNLOAD_STAGE" ]; then
    rm -rf "$DOWNLOAD_STAGE" || true
  fi
  exit "$exit_code"
}
trap cleanup EXIT INT TERM

# ------------------------------------------------------------------------------
# 1. Obtain backup directory (local or S3 download) and validate disk space
# ------------------------------------------------------------------------------
if [ -n "$BACKUP_ID" ]; then
  if ! command -v "$AWS_CLI_BIN" >/dev/null 2>&1; then
    echo "ERROR: AWS CLI ('$AWS_CLI_BIN') not found for S3 download." >&2
    exit 1
  fi
  case "$S3_PREFIX" in
    */) ;;
    *) S3_PREFIX="${S3_PREFIX}/" ;;
  esac
  DOWNLOAD_STAGE=$(mktemp -d /tmp/smartcopilot-restore-dl.XXXXXX)
  chmod 700 "$DOWNLOAD_STAGE"
  WORK_BACKUP_DIR="${DOWNLOAD_STAGE}/${BACKUP_ID}"
  mkdir -p "$WORK_BACKUP_DIR"

  echo "==> Downloading backup '${BACKUP_ID}' from s3://${S3_BUCKET}/${S3_PREFIX}${BACKUP_ID}/..."
  for fname in COMPLETE manifest.json SHA256SUMS postgres.dump application-data.tar.gz; do
    "$AWS_CLI_BIN" s3 cp "s3://${S3_BUCKET}/${S3_PREFIX}${BACKUP_ID}/${fname}" \
      "${WORK_BACKUP_DIR}/${fname}" --region "$AWS_REGION" --only-show-errors
  done
else
  WORK_BACKUP_DIR=$(cd "$LOCAL_DIR" && pwd)
fi

if [ -z "$RESTORE_DIR" ]; then
  RESTORE_DIR=$(mktemp -d /tmp/smartcopilot-restore-data.XXXXXX)
  AUTO_RESTORE_DIR=1
else
  case "$RESTORE_DIR" in
    /app/data|/app/data/*|/var/lib/postgresql/*|/|/opt/smartcopilot-ai/data)
      echo "SAFETY ABORT: Refusing to extract into active or system path '$RESTORE_DIR'." >&2
      exit 1
      ;;
  esac
  if [ -e "$RESTORE_DIR" ] && [ -n "$(ls -A "$RESTORE_DIR" 2>/dev/null || true)" ]; then
    echo "SAFETY ABORT: Restore directory '$RESTORE_DIR' already exists and is non-empty." >&2
    exit 1
  fi
  mkdir -p "$RESTORE_DIR"
fi
chmod 700 "$RESTORE_DIR"

FREE_MB=$(df -Pm "$RESTORE_DIR" | awk 'NR==2 {print $4}')
if [ "${FREE_MB:-0}" -lt "$MIN_FREE_MB" ]; then
  echo "ERROR: Insufficient disk space in '$RESTORE_DIR' (${FREE_MB} MB < ${MIN_FREE_MB} MB)." >&2
  exit 1
fi

# ------------------------------------------------------------------------------
# 2. Verify COMPLETE marker, SHA-256 checksums, manifest schema, and tar safety
# ------------------------------------------------------------------------------
for req in COMPLETE manifest.json SHA256SUMS postgres.dump application-data.tar.gz; do
  if [ ! -f "${WORK_BACKUP_DIR}/${req}" ]; then
    echo "ERROR: Incomplete backup — missing required file '${req}'." >&2
    exit 1
  fi
done

echo "==> Verifying SHA256SUMS..."
(cd "$WORK_BACKUP_DIR" && sha256sum -c SHA256SUMS)

echo "==> Validating manifest.json & archive member safety..."
python3 - "$(host_path "$WORK_BACKUP_DIR")" "$EXPECTED_ALEMBIC_REV" <<'PY'
import hashlib, json, sys, tarfile
from pathlib import Path

bdir = Path(sys.argv[1])
expected_rev = sys.argv[2].strip()
complete = json.loads((bdir / "COMPLETE").read_text(encoding="utf-8"))
manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))

if complete.get("backup_id") != manifest.get("backup_id"):
    raise SystemExit("ERROR: COMPLETE backup_id does not match manifest.json")
if manifest.get("backup_format_version") != "1.0":
    raise SystemExit(f"ERROR: Unsupported backup_format_version: {manifest.get('backup_format_version')}")
if expected_rev and manifest.get("database_migration_revision") != expected_rev:
    raise SystemExit(
        f"ERROR: Migration revision mismatch ({manifest.get('database_migration_revision')} != {expected_rev})"
    )

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

dump_p = bdir / manifest["database"]["file"]
data_p = bdir / manifest["storage"]["file"]
if dump_p.stat().st_size != manifest["database"]["size_bytes"] or sha256_file(dump_p) != manifest["database"]["sha256"]:
    raise SystemExit("ERROR: postgres.dump metadata/checksum mismatch against manifest.json")
if data_p.stat().st_size != manifest["storage"]["size_bytes"] or sha256_file(data_p) != manifest["storage"]["sha256"]:
    raise SystemExit("ERROR: application-data.tar.gz metadata/checksum mismatch against manifest.json")

# Validate every tar member against traversal, absolute paths, links, and special files.
with tarfile.open(data_p, "r:gz") as tf:
    for m in tf.getmembers():
        if m.name in (".", "./"):
            continue
        if m.name.startswith("/") or "\\" in m.name:
            raise SystemExit(f"ERROR: Unsafe absolute/backslash archive path: {m.name}")
        parts = Path(m.name).parts
        if ".." in parts:
            raise SystemExit(f"ERROR: Unsafe path traversal member: {m.name}")
        if m.issym() or m.islnk():
            raise SystemExit(f"ERROR: Symlink/hardlink member not permitted in backup archive: {m.name}")
        if not (m.isdir() or m.isfile()):
            raise SystemExit(f"ERROR: Special/device archive entry not permitted: {m.name}")
        base = parts[-1].lower()
        if base.startswith(".env") or base.endswith((".pem", ".key")):
            raise SystemExit(f"ERROR: Forbidden secret-like entry inside archive: {m.name}")
print(f"Manifest & tar safety validated for backup_id={manifest['backup_id']}")
PY

# ------------------------------------------------------------------------------
# 3. Create brand-new isolated DB and restore via pg_restore
# ------------------------------------------------------------------------------
EXISTS=$(compose_cmd exec -T -e PGPASSWORD="$PG_PASSWORD" postgres \
  psql -U "$PG_USER" -d postgres -At -c "SELECT count(*) FROM pg_database WHERE datname = '${TARGET_DB}';")
if [ "${EXISTS:-0}" -ne 0 ]; then
  echo "SAFETY ABORT: Target database '$TARGET_DB' already exists; refusing to overwrite." >&2
  exit 1
fi

echo "==> Creating isolated database '$TARGET_DB' and running pg_restore..."
compose_cmd exec -T -e PGPASSWORD="$PG_PASSWORD" postgres \
  psql -U "$PG_USER" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$TARGET_DB\";" >/dev/null
CREATED_DB=1

compose_cmd exec -T -e PGPASSWORD="$PG_PASSWORD" postgres \
  pg_restore -U "$PG_USER" -d "$TARGET_DB" --no-owner --exit-on-error < "${WORK_BACKUP_DIR}/postgres.dump"

# Verify DB identity, migration revision, table counts, and deterministic row_md5 fingerprints.
ACTUAL_TABLES_JSON=$(compose_cmd exec -T -e PGPASSWORD="$PG_PASSWORD" postgres \
  psql -U "$PG_USER" -d "$TARGET_DB" -At -c "
WITH tbls AS (SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename)
SELECT json_build_object(
  'db', current_database(),
  'alembic_version', (SELECT version_num FROM alembic_version LIMIT 1),
  'tables', (SELECT json_object_agg(tablename, json_build_object(
    'count', (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I', tablename), false, true, '')))[1]::text::int,
    'row_md5', (xpath('/row/h/text()', query_to_xml(format('SELECT md5(coalesce(string_agg(t::text, chr(10) ORDER BY t::text), '''')) AS h FROM %I t', tablename), false, true, '')))[1]::text
  )) FROM tbls)
);
")

python3 - "$(host_path "${WORK_BACKUP_DIR}/manifest.json")" "$ACTUAL_TABLES_JSON" "$TARGET_DB" <<'PY'
import json, sys
from pathlib import Path
manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
actual = json.loads(sys.argv[2])
target_db = sys.argv[3]
if actual["db"] != target_db:
    raise SystemExit(f"ERROR: Restored DB identity mismatch: {actual['db']} != {target_db}")
if actual["alembic_version"] != manifest["database_migration_revision"]:
    raise SystemExit(
        f"ERROR: Restored migration revision mismatch: {actual['alembic_version']} != {manifest['database_migration_revision']}"
    )
expected_tables = manifest["database"]["tables"]
actual_tables = actual["tables"]
diffs = {k: (expected_tables.get(k), actual_tables.get(k)) for k in set(expected_tables) | set(actual_tables) if expected_tables.get(k) != actual_tables.get(k)}
if diffs:
    raise SystemExit(f"ERROR: Restored database row/fingerprint mismatch: {diffs}")
print(f"DB restore verified: db={target_db} revision={actual['alembic_version']} tables={len(actual_tables)}")
PY

# ------------------------------------------------------------------------------
# 4. Extract application-data.tar.gz safely into isolated directory & verify
# ------------------------------------------------------------------------------
echo "==> Extracting application-data.tar.gz into isolated '$RESTORE_DIR'..."
EXTRACT_RESULT=$(python3 - "$(host_path "${WORK_BACKUP_DIR}/application-data.tar.gz")" "$(host_path "$RESTORE_DIR")" "$(host_path "${WORK_BACKUP_DIR}/manifest.json")" <<'PY'
import hashlib, json, sys, tarfile
from pathlib import Path

archive_p = Path(sys.argv[1])
dest = Path(sys.argv[2]).resolve()
manifest = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))

with tarfile.open(archive_p, "r:gz") as tf:
    tf.extractall(dest, filter="data")

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

actual_files = {}
for p in sorted(dest.rglob("*")):
    if p.is_file():
        rel = p.relative_to(dest).as_posix()
        actual_files[rel] = {"size_bytes": p.stat().st_size, "sha256": sha256_file(p)}

expected_count = int(manifest["storage"]["file_count"])
if len(actual_files) != expected_count:
    raise SystemExit(f"ERROR: Extracted file count mismatch: {len(actual_files)} != {expected_count}")

expected_files = manifest["storage"].get("files")
if isinstance(expected_files, dict) and expected_files != actual_files:
    raise SystemExit("ERROR: Extracted file checksum/size mismatch against manifest.json")

print(json.dumps({"extracted_files": len(actual_files), "checksums_verified": True, "restore_dir": str(dest)}))
PY
)

echo "RESTORE_VERIFIED target_db=${TARGET_DB} ${EXTRACT_RESULT}"
