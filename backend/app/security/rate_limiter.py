"""Atomic Redis rate limiting and outbound search budget enforcement."""

from __future__ import annotations

import calendar
import hashlib
import ipaddress
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request

from app.core.config import Settings
from app.db.redis import RedisManager
from app.security.exceptions import RateLimiterUnavailableError, RateLimitExceededError

logger = logging.getLogger(__name__)

_ATOMIC_INCR_WINDOW_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
    ttl = tonumber(ARGV[1])
end
return {current, ttl}
"""

_ATOMIC_BUDGET_CONSUME_LUA = """
local user_key = KEYS[1]
local global_key = KEYS[2]
local month_key = KEYS[3]
local user_limit = tonumber(ARGV[1])
local global_limit = tonumber(ARGV[2])
local month_limit = tonumber(ARGV[3])
local user_ttl = tonumber(ARGV[4])
local global_ttl = tonumber(ARGV[5])
local month_ttl = tonumber(ARGV[6])
local amount = tonumber(ARGV[7])
local credit_amount = tonumber(ARGV[8])

local cur_user = tonumber(redis.call('GET', user_key) or '0')
local cur_global = tonumber(redis.call('GET', global_key) or '0')
local cur_month = tonumber(redis.call('GET', month_key) or '0')

if (cur_user + amount) > user_limit then
    return {0, 'user_hourly_quota_exceeded', cur_user, cur_global, cur_month}
end
if (cur_global + amount) > global_limit then
    return {0, 'global_daily_budget_exceeded', cur_user, cur_global, cur_month}
end
if (cur_month + credit_amount) > month_limit then
    return {0, 'global_monthly_budget_exceeded', cur_user, cur_global, cur_month}
end

local new_user = redis.call('INCRBY', user_key, amount)
if new_user == amount or redis.call('TTL', user_key) < 0 then
    redis.call('EXPIRE', user_key, user_ttl)
end
local new_global = redis.call('INCRBY', global_key, amount)
if new_global == amount or redis.call('TTL', global_key) < 0 then
    redis.call('EXPIRE', global_key, global_ttl)
end
local new_month = redis.call('INCRBY', month_key, credit_amount)
if new_month == credit_amount or redis.call('TTL', month_key) < 0 then
    redis.call('EXPIRE', month_key, month_ttl)
end
return {1, 'ok', new_user, new_global, new_month}
"""

_ATOMIC_BUDGET_RECORD_LUA = """
local user_key = KEYS[1]
local global_key = KEYS[2]
local month_key = KEYS[3]
local user_ttl = tonumber(ARGV[1])
local global_ttl = tonumber(ARGV[2])
local month_ttl = tonumber(ARGV[3])
local amount = tonumber(ARGV[4])
local credit_amount = tonumber(ARGV[5])

local new_user = redis.call('INCRBY', user_key, amount)
if new_user == amount or redis.call('TTL', user_key) < 0 then
    redis.call('EXPIRE', user_key, user_ttl)
end
local new_global = redis.call('INCRBY', global_key, amount)
if new_global == amount or redis.call('TTL', global_key) < 0 then
    redis.call('EXPIRE', global_key, global_ttl)
end
local new_month = redis.call('INCRBY', month_key, credit_amount)
if new_month == credit_amount or redis.call('TTL', month_key) < 0 then
    redis.call('EXPIRE', month_key, month_ttl)
end
return {1, 'recorded', new_user, new_global, new_month}
"""


def search_credit_cost_per_attempt(search_depth: str) -> int:
    """Return conservative application credit unit weight per Tavily attempt."""
    return 2 if str(search_depth).strip().lower() == "advanced" else 1


def utc_month_ttl_seconds(now: datetime) -> int:
    """Seconds until UTC month rollover plus a 24h buffer for clean key expiry."""
    days_in_month = calendar.monthrange(now.year, now.month)[1]
    next_month_start = datetime(now.year, now.month, days_in_month, tzinfo=UTC) + timedelta(
        days=2
    )
    return max(86400, int((next_month_start - now).total_seconds()))


@dataclass(frozen=True)
class RateLimitCheckResult:
    """Outcome of a single Redis rate-limit evaluation."""

    allowed: bool
    current_count: int
    limit: int
    retry_after_seconds: int
    policy_group: str


def _hash_subject(raw_subject: str) -> str:
    return hashlib.sha256(raw_subject.encode("utf-8")).hexdigest()[:24]


def _is_trusted_proxy_ip(raw_ip: str, trusted_entries: list[str]) -> bool:
    """Return True if raw_ip matches an explicitly configured trusted proxy IP or CIDR."""
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    for entry in trusted_entries:
        try:
            if "/" in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def resolve_client_ip(request: Request, settings: Settings) -> str:
    """Extract client IP from rightmost untrusted X-Forwarded-For hop of a trusted proxy."""
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    if not settings.trust_proxy_headers or not settings.trusted_proxy_ips:
        return peer_ip

    if not _is_trusted_proxy_ip(peer_ip, settings.trusted_proxy_ips):
        return peer_ip

    forwarded = request.headers.get("x-forwarded-for") or ""
    if not forwarded.strip():
        return peer_ip

    # Walk right-to-left so spoofed leftmost client headers cannot override the real peer hop.
    hops = [part.strip() for part in forwarded.split(",") if part.strip()]
    for hop in reversed(hops):
        try:
            parsed = ipaddress.ip_address(hop)
        except ValueError:
            return peer_ip
        normalized = str(parsed)
        if not _is_trusted_proxy_ip(normalized, settings.trusted_proxy_ips):
            return normalized
    return peer_ip


class RedisRateLimiter:
    """Distributed fixed-window atomic Redis rate limiter and search quota guard."""

    def __init__(self, *, redis_manager: RedisManager | None, settings: Settings) -> None:
        self._redis_manager = redis_manager
        self._settings = settings

    async def check_limit(
        self,
        *,
        policy_group: str,
        subject_key: str,
        limit: int,
        window_seconds: int | None = None,
        fail_closed: bool | None = None,
    ) -> RateLimitCheckResult:
        """Increment and enforce atomic request limit for subject_key."""
        if not self._settings.rate_limit_enabled:
            return RateLimitCheckResult(
                allowed=True,
                current_count=0,
                limit=limit,
                retry_after_seconds=0,
                policy_group=policy_group,
            )

        effective_window = window_seconds or self._settings.rate_limit_window_seconds
        effective_fail_closed = (
            self._settings.rate_limit_fail_closed if fail_closed is None else fail_closed
        )
        if self._redis_manager is None:
            if effective_fail_closed:
                raise RateLimiterUnavailableError()
            return RateLimitCheckResult(
                allowed=True,
                current_count=0,
                limit=limit,
                retry_after_seconds=0,
                policy_group=policy_group,
            )

        bucket = int(time.time() // effective_window)
        prefix = self._settings.redis_key_prefix
        redis_key = f"{prefix}rl:{policy_group}:{_hash_subject(subject_key)}:{bucket}"
        try:
            raw = await self._redis_manager.client.eval(
                _ATOMIC_INCR_WINDOW_LUA,
                1,
                redis_key,
                str(effective_window + 5),
            )
            current_count = int(raw[0])
            ttl_rem = max(1, int(raw[1]))
        except Exception as exc:
            logger.warning(
                "Redis rate limiter operation failed",
                extra={
                    "policy_group": policy_group,
                    "fail_closed": effective_fail_closed,
                    "error_type": type(exc).__name__,
                },
            )
            if effective_fail_closed:
                raise RateLimiterUnavailableError() from exc
            return RateLimitCheckResult(
                allowed=True,
                current_count=0,
                limit=limit,
                retry_after_seconds=0,
                policy_group=policy_group,
            )

        if current_count > limit:
            raise RateLimitExceededError(
                f"Rate limit exceeded for {policy_group.replace('_', ' ')}. "
                f"Please retry in {ttl_rem} seconds.",
                retry_after_seconds=ttl_rem,
            )

        return RateLimitCheckResult(
            allowed=True,
            current_count=current_count,
            limit=limit,
            retry_after_seconds=ttl_rem,
            policy_group=policy_group,
        )

    async def consume_research_search_quota(
        self,
        *,
        user_id: str,
        attempts_requested: int = 1,
        search_depth: str = "basic",
    ) -> tuple[bool, str | None]:
        """Atomically enforce hourly user, daily global, and UTC monthly Tavily budgets."""
        if attempts_requested <= 0:
            return True, None
        if self._redis_manager is None:
            if self._settings.rate_limit_fail_closed:
                return False, "security_control_unavailable"
            return True, None

        now = datetime.now(UTC)
        hour_bucket = now.strftime("%Y%m%d%H")
        day_bucket = now.strftime("%Y%m%d")
        month_bucket = now.strftime("%Y%m")
        prefix = self._settings.redis_key_prefix
        user_key = f"{prefix}rq:user:{_hash_subject(user_id)}:{hour_bucket}"
        global_key = f"{prefix}rq:global:{day_bucket}"
        month_key = f"{prefix}rq:global_month:{month_bucket}"
        credit_units = attempts_requested * search_credit_cost_per_attempt(search_depth)
        month_ttl = utc_month_ttl_seconds(now)
        try:
            res = await self._redis_manager.client.eval(
                _ATOMIC_BUDGET_CONSUME_LUA,
                3,
                user_key,
                global_key,
                month_key,
                str(self._settings.research_user_max_searches_per_hour),
                str(self._settings.research_global_daily_search_budget),
                str(self._settings.research_global_monthly_search_budget),
                "3700",
                "86500",
                str(month_ttl),
                str(attempts_requested),
                str(credit_units),
            )
            allowed = int(res[0]) == 1
            reason = str(res[1])
            return allowed, (None if allowed else reason)
        except Exception:
            if self._settings.rate_limit_fail_closed:
                return False, "security_control_unavailable"
            return True, None

    async def record_research_retry_usage(
        self,
        *,
        user_id: str,
        attempts_used: int,
        search_depth: str = "basic",
    ) -> None:
        """Record actual retry attempts non-destructively after initial reservation."""
        if attempts_used <= 0 or self._redis_manager is None:
            return
        now = datetime.now(UTC)
        prefix = self._settings.redis_key_prefix
        user_key = f"{prefix}rq:user:{_hash_subject(user_id)}:{now.strftime('%Y%m%d%H')}"
        global_key = f"{prefix}rq:global:{now.strftime('%Y%m%d')}"
        month_key = f"{prefix}rq:global_month:{now.strftime('%Y%m')}"
        credit_units = attempts_used * search_credit_cost_per_attempt(search_depth)
        try:
            await self._redis_manager.client.eval(
                _ATOMIC_BUDGET_RECORD_LUA,
                3,
                user_key,
                global_key,
                month_key,
                "3700",
                "86500",
                str(utc_month_ttl_seconds(now)),
                str(attempts_used),
                str(credit_units),
            )
        except Exception:
            logger.debug("Non-blocking research retry quota recording skipped", exc_info=True)
