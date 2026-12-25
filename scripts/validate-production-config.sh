#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${1:-.env.production}"
COMPOSE_FILE="${2:-docker-compose.prod.yml}"

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: Missing production env file '$ENV_FILE'." >&2
  exit 1
fi

if [ ! -f "$COMPOSE_FILE" ]; then
  echo "ERROR: Missing production Compose file '$COMPOSE_FILE'." >&2
  exit 1
fi

echo "==> Validating production environment variables in '$ENV_FILE' (without printing secrets)..."
python3 - "$ENV_FILE" <<'PY'
import ipaddress
import json
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

env_path = Path(sys.argv[1])
vals = {}
for line in env_path.read_text(encoding="utf-8").splitlines():
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        continue
    if "=" not in stripped:
        continue
    k, v = stripped.split("=", 1)
    v = v.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        v = v[1:-1]
    vals[k.strip()] = v

errors = []
warnings = []

def require_non_placeholder(key: str, min_len: int = 1) -> str:
    val = vals.get(key, "")
    if not val:
        errors.append(f"{key} is missing or empty")
        return ""
    if "CHANGE_ME" in val or val.startswith("YOUR_"):
        errors.append(f"{key} still contains placeholder text")
    if len(val) < min_len:
        errors.append(f"{key} must be at least {min_len} characters")
    return val

if vals.get("APP_ENV") != "production":
    errors.append("APP_ENV must be 'production'")
if vals.get("DEBUG", "").lower() != "false":
    errors.append("DEBUG must be 'false' in production")
if vals.get("COOKIE_SECURE", "").lower() != "true":
    errors.append("COOKIE_SECURE must be 'true' in production")
if vals.get("RATE_LIMIT_FAIL_CLOSED", "").lower() != "true":
    errors.append("RATE_LIMIT_FAIL_CLOSED must remain 'true' in production")
if vals.get("LANGFUSE_ENABLED", "").lower() == "true":
    warnings.append("LANGFUSE_ENABLED is true (confirm privacy opt-in)")
if vals.get("EVAL_LLM_JUDGE_ENABLED", "").lower() == "true":
    warnings.append("EVAL_LLM_JUDGE_ENABLED is true (paid judge calls enabled)")

if vals.get("ALLOW_PUBLIC_REGISTRATION", "false").lower() != "false":
    warnings.append("ALLOW_PUBLIC_REGISTRATION is not false; ensure strict public registration abuse controls")

require_non_placeholder("JWT_SECRET_KEY", min_len=32)
pg_admin_pw = require_non_placeholder("POSTGRES_PASSWORD", min_len=16)
pg_app_pw = require_non_placeholder("POSTGRES_APP_PASSWORD", min_len=16)
if vals.get("POSTGRES_USER") == vals.get("POSTGRES_APP_USER"):
    errors.append("POSTGRES_APP_USER must be distinct from POSTGRES_USER")
if pg_admin_pw and pg_app_pw and pg_admin_pw == pg_app_pw:
    errors.append("POSTGRES_APP_PASSWORD must differ from POSTGRES_PASSWORD")
if vals.get("POSTGRES_DB") in {"copilot_db", "copilot_test"}:
    errors.append("POSTGRES_DB must not reuse development or test database names")

db_url = require_non_placeholder("DATABASE_URL", min_len=16)
if db_url:
    p_db = urlparse(db_url)
    if p_db.username != vals.get("POSTGRES_APP_USER"):
        errors.append("DATABASE_URL must connect as runtime non-superuser POSTGRES_APP_USER")
    if unquote(p_db.password or "") != pg_app_pw:
        errors.append("DATABASE_URL password does not match POSTGRES_APP_PASSWORD")

redis_pw = require_non_placeholder("REDIS_PASSWORD", min_len=16)
redis_url = require_non_placeholder("REDIS_URL", min_len=16)
if redis_url:
    p_red = urlparse(redis_url)
    if p_red.scheme not in {"redis", "rediss"} or not p_red.hostname:
        errors.append("REDIS_URL must be a valid redis:// or rediss:// URL")
    if unquote(p_red.password or "") != redis_pw:
        errors.append("REDIS_URL embedded password must match REDIS_PASSWORD (URL-encoded if special chars)")

cors_raw = vals.get("BACKEND_CORS_ORIGINS", "")
try:
    cors = json.loads(cors_raw) if cors_raw.startswith("[") else [c.strip() for c in cors_raw.split(",") if c.strip()]
    if not cors or any("*" in c or "localhost" in c or "127.0.0.1" in c for c in cors):
        errors.append("BACKEND_CORS_ORIGINS must contain production HTTPS origin(s) only")
except Exception as exc:
    errors.append(f"BACKEND_CORS_ORIGINS invalid: {exc}")

if vals.get("TRUST_PROXY_HEADERS", "").lower() != "true":
    errors.append("TRUST_PROXY_HEADERS must be 'true' behind Caddy reverse proxy")
t_raw = vals.get("TRUSTED_PROXY_IPS", "")
try:
    proxies = json.loads(t_raw) if t_raw.startswith("[") else [p.strip() for p in t_raw.split(",") if p.strip()]
    if not proxies:
        errors.append("TRUSTED_PROXY_IPS cannot be empty")
    for item in proxies:
        net = ipaddress.ip_network(item, strict=False)
        if net.prefixlen == 0:
            errors.append(f"Overly broad TRUSTED_PROXY_IPS entry: {item}")
except Exception as exc:
    errors.append(f"TRUSTED_PROXY_IPS invalid: {exc}")

require_non_placeholder("INITIAL_ADMIN_PASSWORD", min_len=12)

for w in warnings:
    print(f"WARNING: {w}")
if errors:
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    sys.exit(1)
print("Production env validation passed.")
PY

echo "==> Validating Docker Compose production schema..."
PROD_ENV_FILE="$ENV_FILE" docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" config -q
echo "Docker Compose config validation passed."
