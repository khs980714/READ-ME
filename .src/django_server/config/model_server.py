"""FastAPI 모델 서버 호출 공통 (내부 인증 토큰 헤더 포함).

FastAPI는 INTERNAL_API_TOKEN 이 설정돼 있으면 X-Internal-Token 이 일치하지 않는 요청을 401로 거부합니다.
"""

import httpx
from django.conf import settings


def headers(owner_key: str | None = None) -> dict[str, str]:
    h = {}
    if settings.INTERNAL_API_TOKEN:
        h["X-Internal-Token"] = settings.INTERNAL_API_TOKEN
    if owner_key:
        h["X-Owner-Key"] = owner_key
    return h


def post(path: str, payload: dict, timeout: float | httpx.Timeout = 30, owner_key: str | None = None) -> httpx.Response:
    return httpx.post(
        f"{settings.MODEL_SERVER_URL}{path}", json=payload, headers=headers(owner_key), timeout=timeout,
    )


def stream(path: str, payload: dict, timeout: float | httpx.Timeout = 30, owner_key: str | None = None):
    """응답을 나눠 받는 POST — with 문으로 사용."""
    return httpx.stream(
        "POST", f"{settings.MODEL_SERVER_URL}{path}", json=payload, headers=headers(owner_key), timeout=timeout,
    )
