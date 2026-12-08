"""챗봇 사용량 제한 (소유자 기준 + IP 기준 3배). 고정 창 카운터, 캐시(Redis) 사용."""

import hashlib

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone


class RateLimited(Exception):
    """사용자별 챗봇 사용량 한도 초과."""

    def __init__(self, retry_after: int, daily: bool):
        super().__init__()
        self.retry_after = retry_after
        self.daily = daily


def _hit(key: str, limit: int, window: int) -> int | None:
    """고정 창 카운터. 한도를 넘으면 남은 초를 반환, 아니면 None."""
    bucket = int(timezone.now().timestamp()) // window
    full = f"chat:rl:{key}:{window}:{bucket}"
    try:
        if cache.add(full, 1, timeout=window + 5):
            count = 1
        else:
            count = cache.incr(full)
    except ValueError:  # 키가 만료 직후 사라진 경우
        cache.set(full, 1, timeout=window + 5)
        count = 1
    if count is None:   # Redis 장애(IGNORE_EXCEPTIONS) → 제한하지 않음 (서비스 유지 우선)
        return None
    if count > limit:
        return window - int(timezone.now().timestamp()) % window
    return None


def check_rate_limit(owner, client_ip: str = "") -> None:
    per_min, per_day = settings.CHAT_RATE_PER_MINUTE, settings.CHAT_RATE_PER_DAY
    checks = [(owner.hashed_key, per_min, 60, False), (owner.hashed_key, per_day, 86400, True)]
    if client_ip:
        # 익명 쿠키를 지워 가며 우회하는 경우 대비. 같은 공유기(학원 와이파이) 사용자가 많아 넉넉히
        ip_key = "ip:" + hashlib.sha256(client_ip.encode()).hexdigest()[:24]
        checks += [(ip_key, per_min * 3, 60, False), (ip_key, per_day * 3, 86400, True)]
    for key, limit, window, daily in checks:
        if limit <= 0:
            continue
        wait = _hit(key, limit, window)
        if wait is not None:
            raise RateLimited(retry_after=wait, daily=daily)
