"""JWT 토큰 발급·검증과 인증 쿠키 설정·삭제.

쿠키 3개를 사용합니다.
  readme_access  — Access token  (단명, 기본 60분) — Discord 사용자
  readme_refresh — Refresh token (장명, 기본 7일)  — Discord 사용자
  readme_admin   — 관리자 로그인 토큰 (Access token과 같은 수명, 슬라이딩)
                   = 이 브라우저의 Discord 사용자 + 관리자(is_staff) 계정을 묶은 서명 토큰

쿠키는 max_age 없이 발급하는 브라우저 세션 쿠키입니다 → 브라우저를 닫으면 로그아웃.
토큰 자체의 만료는 JWT exp로 검증합니다.

사용처: 로그인 뷰(accounts/views.py), 슬라이딩 갱신(accounts/middleware.py)
"""

from __future__ import annotations

from datetime import datetime, timezone

import jwt
from django.conf import settings

ACCESS_COOKIE  = "readme_access"
REFRESH_COOKIE = "readme_refresh"
ADMIN_COOKIE   = "readme_admin"

_ALGORITHM = "HS256"


# ── 토큰 생성 ────────────────────────────────────────────────

def _create_token(user, token_type: str, lifetime) -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "type":    token_type,
        "user_id": user.pk,
        "iat": int(now.timestamp()),
        "exp": int((now + lifetime).timestamp()),
    }
    if token_type == "access":
        payload["username"] = user.username
        payload["is_staff"] = user.is_staff
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=_ALGORITHM)


def create_access_token(user) -> str:
    return _create_token(user, "access", settings.JWT_ACCESS_TOKEN_LIFETIME)


def create_refresh_token(user) -> str:
    return _create_token(user, "refresh", settings.JWT_REFRESH_TOKEN_LIFETIME)


def create_admin_token(discord_user, admin_user) -> str:
    """관리자 로그인 토큰: Discord 사용자와 관리자 계정을 묶어 서명."""
    now = datetime.now(tz=timezone.utc)
    payload = {
        "type": "admin",
        "user_id": discord_user.pk,
        "admin_user_id": admin_user.pk,
        "iat": int(now.timestamp()),
        "exp": int((now + settings.JWT_ACCESS_TOKEN_LIFETIME).timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=_ALGORITHM)


# ── 토큰 검증 ────────────────────────────────────────────────

def decode_token(token: str, expected_type: str) -> dict | None:
    """서명·만료·type이 모두 맞으면 payload, 아니면 None."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[_ALGORITHM])
    except jwt.InvalidTokenError:
        return None
    return payload if payload.get("type") == expected_type else None


# ── 쿠키 설정 / 삭제 ─────────────────────────────────────────

def _set_cookie(response, name: str, token: str) -> None:
    response.set_cookie(
        name,
        token,
        httponly=True,
        samesite="Lax",
        secure=not settings.DEBUG,
        path="/",
    )


def set_access_cookie(response, token: str) -> None:
    _set_cookie(response, ACCESS_COOKIE, token)


def set_refresh_cookie(response, token: str) -> None:
    _set_cookie(response, REFRESH_COOKIE, token)


def set_admin_cookie(response, token: str) -> None:
    _set_cookie(response, ADMIN_COOKIE, token)


def _clear_cookies(response, names) -> None:
    """로그인 시와 동일한 속성으로 쿠키를 삭제해야 브라우저가 확실히 제거합니다."""
    for name in names:
        response.set_cookie(
            name,
            value="",
            max_age=0,
            expires="Thu, 01 Jan 1970 00:00:00 GMT",
            path="/",
            httponly=True,
            samesite="Lax",
            secure=not settings.DEBUG,
        )


def clear_admin_cookie(response) -> None:
    """관리자 로그아웃: 관리자 쿠키만 삭제 (Discord 로그인 유지)."""
    _clear_cookies(response, (ADMIN_COOKIE,))


def clear_jwt_cookies(response) -> None:
    """전체 로그아웃: Discord 로그인 + 관리자 로그인 쿠키 모두 삭제."""
    _clear_cookies(response, (ACCESS_COOKIE, REFRESH_COOKIE, ADMIN_COOKIE))


def is_clearing_cookie(response, name: str) -> bool:
    """응답이 이 쿠키를 삭제하는 중인지 (로그아웃 응답 감지용)."""
    cookie = response.cookies.get(name)
    return cookie is not None and not cookie.value
