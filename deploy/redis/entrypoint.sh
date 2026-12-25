#!/bin/sh
set -eu

if [ -z "${REDIS_PASSWORD:-}" ]; then
  echo "ERROR: REDIS_PASSWORD must be set in production." >&2
  exit 1
fi

case "$REDIS_PASSWORD" in
  *CHANGE_ME*|YOUR_*)
    echo "ERROR: REDIS_PASSWORD cannot use a placeholder value." >&2
    exit 1
    ;;
esac

CONF="/tmp/redis-prod.conf"
ESCAPED_PW=$(printf '%s' "$REDIS_PASSWORD" | sed 's/\\/\\\\/g; s/"/\\"/g')
umask 077
cat > "$CONF" <<EOF
bind 0.0.0.0
port 6379
protected-mode yes
appendonly yes
appendfsync everysec
dir /data
maxmemory ${REDIS_MAXMEMORY:-192mb}
maxmemory-policy noeviction
requirepass "$ESCAPED_PW"
EOF

exec redis-server "$CONF"
