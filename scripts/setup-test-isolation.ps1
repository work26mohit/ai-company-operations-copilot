<#
.SYNOPSIS
Provision the least-privilege copilot_test_runner PostgreSQL role, harden copilot_db/PUBLIC ACLs,
and generate gitignored .env.test without modifying .env.
#>
$ErrorActionPreference = "Stop"

$envTestPath = Join-Path (Get-Location) ".env.test"
$existingPw = ""
if (Test-Path $envTestPath) {
    foreach ($line in Get-Content $envTestPath) {
        if ($line -match '^TEST_DATABASE_URL=postgresql\+psycopg://copilot_test_runner:([^@]+)@') {
            $existingPw = $Matches[1]
            break
        }
    }
}

if (-not $existingPw) {
    $existingPw = python -c "import secrets; chars='ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'; print(''.join(secrets.choice(chars) for _ in range(28)))"
    if ($LASTEXITCODE -ne 0 -or -not $existingPw) {
        throw "Failed to generate test runner password."
    }
    $existingPw = $existingPw.Trim()
}

$py = @'
import json
import os
import psycopg
from psycopg import sql

test_pw = os.environ["COPILOT_TEST_RUNNER_PW"]
admin_base = os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://").rsplit("/", 1)[0]

# 1. Harden databases & create dedicated unprivileged copilot_test_runner role
with psycopg.connect(f"{admin_base}/postgres", autocommit=True) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'copilot_test_runner'")
        exists = cur.fetchone() is not None
        if exists:
            cur.execute(
                sql.SQL(
                    "ALTER ROLE copilot_test_runner WITH LOGIN NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOINHERIT NOREPLICATION PASSWORD {}"
                ).format(sql.Literal(test_pw))
            )
        else:
            cur.execute(
                sql.SQL(
                    "CREATE ROLE copilot_test_runner WITH LOGIN NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOINHERIT NOREPLICATION PASSWORD {}"
                ).format(sql.Literal(test_pw))
            )

        cur.execute("SELECT 1 FROM pg_database WHERE datname = 'copilot_test'")
        if cur.fetchone() is None:
            cur.execute("CREATE DATABASE copilot_test")

        for db_name in ("copilot_db", "postgres", "template1"):
            cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db_name)))
            cur.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM copilot_test_runner").format(
                    sql.Identifier(db_name)
                )
            )
        cur.execute("GRANT ALL PRIVILEGES ON DATABASE copilot_db TO copilot")
        cur.execute("REVOKE ALL ON DATABASE copilot_test FROM PUBLIC")
        cur.execute("GRANT CONNECT, TEMP ON DATABASE copilot_test TO copilot_test_runner")

# 2. Harden copilot_db public schema/table ACLs against PUBLIC & copilot_test_runner
with psycopg.connect(f"{admin_base}/copilot_db", autocommit=True) as conn:
    with conn.cursor() as cur:
        cur.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        cur.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC")
        cur.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC")
        cur.execute("REVOKE ALL ON SCHEMA public FROM copilot_test_runner")
        cur.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM copilot_test_runner")
        cur.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM copilot_test_runner")

# 3. Grant schema/table ownership & privileges inside copilot_test ONLY to copilot_test_runner
with psycopg.connect(f"{admin_base}/copilot_test", autocommit=True) as conn:
    with conn.cursor() as cur:
        cur.execute("ALTER SCHEMA public OWNER TO copilot_test_runner")
        cur.execute("GRANT ALL ON SCHEMA public TO copilot_test_runner")
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        )
        for (tbl,) in cur.fetchall():
            cur.execute(
                sql.SQL("ALTER TABLE public.{} OWNER TO copilot_test_runner").format(
                    sql.Identifier(tbl)
                )
            )
        cur.execute(
            "SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' ORDER BY sequencename"
        )
        for (seq,) in cur.fetchall():
            cur.execute(
                sql.SQL("ALTER SEQUENCE public.{} OWNER TO copilot_test_runner").format(
                    sql.Identifier(seq)
                )
            )
        cur.execute("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO copilot_test_runner")
        cur.execute("GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO copilot_test_runner")
        cur.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO copilot_test_runner"
        )
        cur.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO copilot_test_runner"
        )

# 4. Live verification of role privileges (never print passwords)
verification = {
    "test_db_connect": False,
    "dev_db_blocked": False,
    "postgres_db_blocked": False,
    "app_dev_ok": False,
    "role_flags": {},
}
with psycopg.connect(
    f"postgresql://copilot_test_runner:{test_pw}@postgres:5432/copilot_test"
) as conn:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT current_database(), current_user, r.rolsuper, r.rolcreatedb, r.rolcreaterole, r.rolinherit "
            "FROM pg_roles r WHERE r.rolname = current_user"
        )
        row = cur.fetchone()
        verification["test_db_connect"] = row[0] == "copilot_test" and row[1] == "copilot_test_runner"
        verification["role_flags"] = {
            "rolsuper": row[2],
            "rolcreatedb": row[3],
            "rolcreaterole": row[4],
            "rolinherit": row[5],
        }

for target, key in (("copilot_db", "dev_db_blocked"), ("postgres", "postgres_db_blocked")):
    try:
        with psycopg.connect(f"postgresql://copilot_test_runner:{test_pw}@postgres:5432/{target}"):
            verification[key] = False
    except psycopg.OperationalError:
        verification[key] = True

with psycopg.connect(os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database(), current_user")
        r = cur.fetchone()
        verification["app_dev_ok"] = r[0] == "copilot_db" and r[1] == "copilot"

print(json.dumps(verification, indent=2))
if not all([
    verification["test_db_connect"],
    verification["dev_db_blocked"],
    verification["postgres_db_blocked"],
    verification["app_dev_ok"],
    not any(verification["role_flags"].values()),
]):
    raise SystemExit("Test role isolation verification failed!")
'@

$py | docker compose exec -T -e "COPILOT_TEST_RUNNER_PW=$existingPw" backend python -
if ($LASTEXITCODE -ne 0) {
    throw "Test role provisioning failed!"
}

$envTestContent = @(
    "# Isolated test configuration (auto-generated by scripts/setup-test-isolation.ps1; gitignored)",
    "TEST_DATABASE_URL=postgresql+psycopg://copilot_test_runner:${existingPw}@postgres:5432/copilot_test",
    "TEST_REDIS_URL=redis://redis:6379/1",
    "TEST_REDIS_NAMESPACE=copilot_test:",
    "TEST_DATA_DIR=/tmp/copilot_test_data",
    "TEST_EXPECTED_DATABASE=copilot_test",
    "TEST_EXPECTED_DB_ROLE=copilot_test_runner"
) -join "`n"
Set-Content -Path $envTestPath -Value ($envTestContent + "`n") -Encoding UTF8 -NoNewline

Write-Host "Successfully provisioned copilot_test_runner role and updated .env.test (password omitted)."
