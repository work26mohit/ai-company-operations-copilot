<#
.SYNOPSIS
Create a timestamped, SHA-256-verified backup of PostgreSQL (copilot_db) and Docker storage volume (copilot_data).
Never deletes existing backups automatically.
#>
param(
    [string]$Label = "backup",
    [string]$OutputRoot = "backups"
)

$ErrorActionPreference = "Stop"

if ($Label -notmatch '^[A-Za-z0-9_-]+$') {
    throw "Label must contain only letters, digits, underscores, or hyphens."
}

$ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$rootPath = Join-Path (Get-Location) $OutputRoot
$backupDir = Join-Path $rootPath "${Label}_$ts"
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

$dumpFile = Join-Path $backupDir "copilot_db_$ts.dump"
$dataArchive = Join-Path $backupDir "copilot_data_$ts.tar.gz"

Write-Host "==> Dumping PostgreSQL database to $dumpFile..."
cmd /c "docker compose exec -T postgres sh -c ""pg_dump -U `$POSTGRES_USER -d `$POSTGRES_DB -Fc"" > ""$dumpFile"""
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $dumpFile) -or (Get-Item $dumpFile).Length -eq 0) {
    throw "PostgreSQL pg_dump failed."
}

Write-Host "==> Archiving /app/data (copilot_data volume) to $dataArchive..."
cmd /c "docker compose exec -T backend tar -czf - -C /app/data . > ""$dataArchive"""
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $dataArchive) -or (Get-Item $dataArchive).Length -eq 0) {
    throw "Storage volume backup failed."
}

Write-Host "==> Verifying archive integrity, SHA-256 checksums, and generating manifest.json..."
$verifyPy = @'
import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path

bdir = Path(sys.argv[1])
ts = sys.argv[2]
dump_p = Path(sys.argv[3])
data_p = Path(sys.argv[4])

with dump_p.open("rb") as fh:
    toc_proc = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", "pg_restore", "--list"],
        stdin=fh,
        capture_output=True,
        text=True,
        check=True,
    )
toc_lines = [ln for ln in toc_proc.stdout.splitlines() if ln.strip() and not ln.strip().startswith(";")]

with tarfile.open(data_p, "r:gz") as tf:
    members = tf.getmembers()
    file_members = [m for m in members if m.isfile()]
    for fm in file_members:
        fobj = tf.extractfile(fm)
        if fobj is None:
            raise SystemExit(f"Unreadable archive member: {fm.name}")
        _ = fobj.read(64)

def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

count_script = """
import json, os, psycopg
u = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
counts = {}
with psycopg.connect(u) as conn:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name"
        )
        tables = [r[0] for r in cur.fetchall()]
        for t in tables:
            cur.execute(f'SELECT COUNT(*) FROM "{t}"')
            counts[t] = cur.fetchone()[0]
print(json.dumps(counts))
"""
counts_proc = subprocess.run(
    ["docker", "compose", "exec", "-T", "backend", "python", "-"],
    input=count_script,
    capture_output=True,
    text=True,
    check=True,
)
row_counts = json.loads(counts_proc.stdout)

manifest = {
    "timestamp_utc": ts,
    "purpose": sys.argv[5],
    "database": {
        "target": "copilot_db",
        "file": str(dump_p.relative_to(Path.cwd())).replace("\\", "/"),
        "size_bytes": dump_p.stat().st_size,
        "sha256": sha256(dump_p),
        "pg_restore_toc_entries": len(toc_lines),
        "table_row_counts": row_counts,
    },
    "storage": {
        "volume": "ai-company-operations-copilot_copilot_data",
        "file": str(data_p.relative_to(Path.cwd())).replace("\\", "/"),
        "size_bytes": data_p.stat().st_size,
        "sha256": sha256(data_p),
        "total_entries": len(members),
        "file_entries": len(file_members),
    },
}
(bdir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
print(json.dumps(manifest, indent=2))
'@

$tmpPy = Join-Path $backupDir "_verify_manifest_tmp.py"
Set-Content -Path $tmpPy -Value $verifyPy -Encoding UTF8
try {
    python $tmpPy $backupDir $ts $dumpFile $dataArchive "Local snapshot ($Label)"
    if ($LASTEXITCODE -ne 0) {
        throw "Backup verification failed."
    }
} finally {
    Remove-Item -Path $tmpPy -ErrorAction SilentlyContinue
}
Write-Host "Backup verified successfully: $backupDir"
