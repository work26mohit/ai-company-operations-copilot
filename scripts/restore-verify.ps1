<#
.SYNOPSIS
Verify checksums and test-restore a backup directory ONLY against a separate disposable database
and an isolated local directory. Never targets copilot_db or /app/data.
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupDir,
    [string]$DisposableDbName = "copilot_restore_verify"
)

$ErrorActionPreference = "Stop"

$forbidden = @("copilot_db", "copilot_test", "postgres", "template0", "template1")
if ($DisposableDbName -in $forbidden -or $DisposableDbName -notmatch '^[a-z][a-z0-9_]{2,40}$') {
    throw "SAFETY ABORT: DisposableDbName '$DisposableDbName' is forbidden or invalid."
}

$resolvedDir = (Resolve-Path $BackupDir).Path
$manifestPath = Join-Path $resolvedDir "manifest.json"
if (-not (Test-Path $manifestPath)) {
    throw "Missing manifest.json in $resolvedDir"
}

$py = @'
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

bdir = Path(sys.argv[1])
disp_db = sys.argv[2]
manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))

dump_p = Path(manifest["database"]["file"])
data_p = Path(manifest["storage"]["file"])
if not dump_p.is_absolute():
    dump_p = (Path.cwd() / dump_p).resolve()
if not data_p.is_absolute():
    data_p = (Path.cwd() / data_p).resolve()

def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

if sha256(dump_p) != manifest["database"]["sha256"]:
    raise SystemExit("Checksum mismatch for PostgreSQL dump archive!")
if sha256(data_p) != manifest["storage"]["sha256"]:
    raise SystemExit("Checksum mismatch for storage tar.gz archive!")

# 1. Create disposable database inside postgres container
create_sql = (
    "import os, psycopg; from psycopg import sql; "
    "u = os.environ['DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://').rsplit('/', 1)[0] + '/postgres'; "
    "c = psycopg.connect(u, autocommit=True); cur = c.cursor(); "
    f"cur.execute(sql.SQL('DROP DATABASE IF EXISTS {{}}').format(sql.Identifier('{disp_db}'))); "
    f"cur.execute(sql.SQL('CREATE DATABASE {{}}').format(sql.Identifier('{disp_db}')))"
)
subprocess.run(["docker", "compose", "exec", "-T", "backend", "python", "-c", create_sql], check=True)

temp_storage_dir = bdir / f"_restore_verify_tmp"
if temp_storage_dir.exists():
    shutil.rmtree(temp_storage_dir)
temp_storage_dir.mkdir(parents=True, exist_ok=True)

try:
    # 2. Restore PostgreSQL dump strictly into disposable DB
    with dump_p.open("rb") as fh:
        subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "postgres",
                "sh",
                "-c",
                f'pg_restore -U "$POSTGRES_USER" -d "{disp_db}" --no-owner --exit-on-error',
            ],
            stdin=fh,
            check=True,
        )

    # 3. Verify row counts on disposable DB match manifest.json
    check_py = f"""
import json, os, psycopg
u = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0] + "/{disp_db}"
counts = {{}}
with psycopg.connect(u) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        assert cur.fetchone()[0] == "{disp_db}"
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name"
        )
        tables = [r[0] for r in cur.fetchall()]
        for t in tables:
            cur.execute(f'SELECT COUNT(*) FROM "{{t}}"')
            counts[t] = cur.fetchone()[0]
print(json.dumps(counts))
"""
    res = subprocess.run(
        ["docker", "compose", "exec", "-T", "backend", "python", "-"],
        input=check_py,
        capture_output=True,
        text=True,
        check=True,
    )
    restored_counts = json.loads(res.stdout)
    expected_counts = manifest["database"]["table_row_counts"]
    if restored_counts != expected_counts:
        raise SystemExit(
            f"Restored DB row count mismatch!\nExpected: {expected_counts}\nActual:   {restored_counts}"
        )

    # 4. Extract storage archive strictly into isolated temp directory & verify file count
    extracted_files = 0
    with tarfile.open(data_p, "r:gz") as tf:
        for member in tf.getmembers():
            # Prevent path traversal during test extraction
            target_path = (temp_storage_dir / member.name).resolve()
            if temp_storage_dir.resolve() not in target_path.parents and target_path != temp_storage_dir.resolve():
                raise SystemExit(f"Unsafe archive path detected: {member.name}")
        tf.extractall(temp_storage_dir, filter="data")
        extracted_files = sum(1 for p in temp_storage_dir.rglob("*") if p.is_file())

    if extracted_files != manifest["storage"]["file_entries"]:
        raise SystemExit(
            f"Restored storage file count mismatch: expected {manifest['storage']['file_entries']}, got {extracted_files}"
        )

    print(
        json.dumps(
            {
                "status": "RESTORE_VERIFIED",
                "disposable_db": disp_db,
                "verified_tables": len(restored_counts),
                "verified_storage_files": extracted_files,
                "database_sha256_ok": True,
                "storage_sha256_ok": True,
            },
            indent=2,
        )
    )
finally:
    drop_sql = (
        "import os, psycopg; from psycopg import sql; "
        "u = os.environ['DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://').rsplit('/', 1)[0] + '/postgres'; "
        "c = psycopg.connect(u, autocommit=True); cur = c.cursor(); "
        f"cur.execute(sql.SQL('DROP DATABASE IF EXISTS {{}}').format(sql.Identifier('{disp_db}')))"
    )
    subprocess.run(["docker", "compose", "exec", "-T", "backend", "python", "-c", drop_sql], check=False)
    shutil.rmtree(temp_storage_dir, ignore_errors=True)
'@

$tmpPy = Join-Path $resolvedDir "_restore_verify_runner.py"
Set-Content -Path $tmpPy -Value $py -Encoding UTF8
try {
    python $tmpPy $resolvedDir $DisposableDbName
    if ($LASTEXITCODE -ne 0) {
        throw "Restore verification failed."
    }
} finally {
    Remove-Item -Path $tmpPy -ErrorAction SilentlyContinue
}
