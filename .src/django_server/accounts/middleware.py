"""
JWT 쿠키 기반 인증 + 역할(request.role) 미들웨어.

쿠키 3개를 사용합니다.
  readme_access  — Access token  (단명, 기본 60분) — Discord 사용자
  readme_refresh — Refresh token (장명, 기본 7일)  — Discord 사용자
  readme_admin   — 관리자 로그인 토큰 (Access token과 같은 수명, 슬라이딩)
                   = 이 브라우저의 Discord 사용자 + 관리자(is_staff) 계정을 묶은 서명 토큰

인증 순서:
  1. Access/Refresh token → Discord 사용자 (SocialAccount가 있는 사용자만 인정)
     └ 슬라이딩 갱신은 기존과 동일
  2. readme_admin 이 유효하고, 같은 Discord 사용자에게 발급됐고, 그 Discord username이
     ADMIN_DISCORD_USERNAMES 에 있고, 관리자 계정이 활성 is_staff 이면 → role = admin
  3. 아니면 role = SocialAccount.role (manager / student), 비로그인은 None

request 속성:
  request.user            Discord 사용자 (없으면 AnonymousUser). /admin/ 에서만 관리자 계정으로 교체
  request.discord_account SocialAccount 또는 None
  request.admin_user      관리자 로그인한 is_staff 계정 또는 None
  request.role            "admin" / "manager" / "student" / None

Django 세션 로그인(/admin/login/)은 쓰지 않습니다 — 세션 인증 결과는 무시하고 위 규칙으로 덮어씁니다.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.shortcuts import redirect
from django.urls import reverse

from . import roles, services
from .models import SocialAccount

User = get_user_model()

ACCESS_COOKIE  = "readme_access"
REFRESH_COOKIE = "readme_refresh"
ADMIN_COOKIE   = "readme_admin"

# Access token 슬라이딩 갱신 임계값: 남은 수명이 전체 수명의 이 비율 미만이면 재발급
_ACCESS_REFRESH_THRESHOLD_RATIO = 1 / 3
# Refresh token 슬라이딩 갱신 임계값(초): 남은 수명이 이 값 미만이면 재발급 (1일)
_REFRESH_REFRESH_THRESHOLD_SECONDS = 86400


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
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS256")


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
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS256")


# ── 토큰 디코드 ──────────────────────────────────────────────

def _decode(token: str, expected_type: str) -> dict | None:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != expected_type:
            return None
        return payload
    except jwt.InvalidTokenError:
        return None


# ── 쿠키 세터 / 삭제 헬퍼 ────────────────────────────────────
# set_access_cookie / set_refresh_cookie는 로그인 뷰(accounts/views.py)와
# 이 미들웨어의 슬라이딩 갱신 양쪽에서 쓰이는 공개 API입니다.

def _set_cookie(response, name: str, token: str, lifetime) -> None:
    # max_age/expires 없이 발급 → 브라우저 세션 쿠키: 브라우저를 닫으면 삭제되어 로그아웃됩니다.
    # 토큰 자체의 만료(lifetime)는 JWT exp로 그대로 검증합니다.
    response.set_cookie(
        name,
        token,
        httponly=True,
        samesite="Lax",
        secure=not settings.DEBUG,
        path="/",
    )


def set_access_cookie(response, token: str) -> None:
    _set_cookie(response, ACCESS_COOKIE, token, settings.JWT_ACCESS_TOKEN_LIFETIME)


def set_refresh_cookie(response, token: str) -> None:
    _set_cookie(response, REFRESH_COOKIE, token, settings.JWT_REFRESH_TOKEN_LIFETIME)


def set_admin_cookie(response, token: str) -> None:
    _set_cookie(response, ADMIN_COOKIE, token, settings.JWT_ACCESS_TOKEN_LIFETIME)


def clear_admin_cookie(response) -> None:
    _clear_cookies(response, (ADMIN_COOKIE,))


def clear_jwt_cookies(response) -> None:
    """전체 로그아웃: Discord 로그인 + 관리자 로그인 쿠키 모두 삭제."""
    _clear_cookies(response, (ACCESS_COOKIE, REFRESH_COOKIE, ADMIN_COOKIE))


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


def _is_clearing_cookies(response) -> bool:
    """응답이 JWT 쿠키를 삭제하는 중인지 확인 (로그아웃 감지용)."""
    cookie = response.cookies.get(ACCESS_COOKIE)
    return cookie is not None and not cookie.value


# ── 미들웨어 ─────────────────────────────────────────────────

# 교육과정 선택 전에도 열려야 하는 경로 (선택 화면 자체, 로그아웃, Discord 콜백, 정적 파일)
_ONBOARDING_EXEMPT_PREFIXES = (
    "/accounts/onboarding/",
    "/accounts/logout/",
    "/accounts/discord/",
    "/static/",
    "/media/",
)

def _discord_account_for(user_id) -> SocialAccount | None:
    return (
        SocialAccount.objects.select_related("user")
        .filter(user_id=user_id, provider=SocialAccount.Provider.DISCORD, user__is_active=True)
        .first()
    )


def _resolve_admin_user(request, account: SocialAccount | None):
    """readme_admin 토큰이 이 Discord 사용자에게 유효하면 관리자 계정을, 아니면 None."""
    token = request.COOKIES.get(ADMIN_COOKIE)
    if not token or account is None:
        return None, None
    payload = _decode(token, "admin")
    if not payload or payload.get("user_id") != account.user_id:
        return None, None
    # .env 변경이 즉시 반영되도록 매 요청 확인
    if not roles.is_admin_discord_username(account.username):
        return None, None
    admin_user = User.objects.filter(pk=payload.get("admin_user_id"), is_active=True, is_staff=True).first()
    return admin_user, (payload if admin_user else None)


def _remaining_ratio(payload: dict, lifetime, now: datetime) -> float:
    return (payload["exp"] - now.timestamp()) / lifetime.total_seconds()


class JWTAuthMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        account         = None
        refresh_ok      = False   # refresh token으로 인증됐는지 여부
        access_payload  = None    # 1단계에서 디코딩한 access token payload (재사용용)
        refresh_payload = None    # 2단계에서 디코딩한 refresh token payload (재사용용)

        access_token  = request.COOKIES.get(ACCESS_COOKIE)
        refresh_token = request.COOKIES.get(REFRESH_COOKIE)

        # 1단계: Access token 검증
        if access_token:
            payload = _decode(access_token, "access")
            if payload:
                account = _discord_account_for(payload["user_id"])
                if account:
                    access_payload = payload

        # 2단계: Access token 실패 → Refresh token으로 재발급 시도
        if account is None and refresh_token:
            payload = _decode(refresh_token, "refresh")
            if payload:
                account = _discord_account_for(payload["user_id"])
                if account:
                    refresh_payload = payload
                    refresh_ok = True

        jwt_user = account.user if account else None
        admin_user, admin_payload = _resolve_admin_user(request, account)

        # 세션 인증 결과와 무관하게 항상 덮어씀 (Discord 사용자만 로그인으로 인정)
        request.user = jwt_user or AnonymousUser()
        request.discord_account = account
        request.admin_user = admin_user
        request.role = roles.ADMIN if admin_user else (account.role if account else None)

        # Django Admin(/admin/): 관리자만, 그리고 그 안에서는 관리자 계정으로 동작
        if request.path.startswith(reverse("admin:index")):
            if admin_user is None:
                if account and roles.is_admin_discord_username(account.username):
                    return redirect(f"{reverse('accounts:login')}?next={request.path}")
                return redirect("books:list")
            request.user = admin_user

        # 처음 가입한 수강생: 교육과정을 고르기 전까지 선택 화면으로
        if (account is not None and admin_user is None
                and not request.path.startswith(_ONBOARDING_EXEMPT_PREFIXES)
                and services.needs_onboarding(account)):
            return redirect(f"{reverse('accounts:onboarding')}?next={quote(request.get_full_path())}")

        response = self.get_response(request)

        # 인증된 사용자가 없거나, 로그아웃 응답이면 토큰 갱신 생략
        if jwt_user is None or _is_clearing_cookies(response):
            return response

        now = datetime.now(tz=timezone.utc)

        # Access token 슬라이딩 갱신: 남은 수명이 임계 비율 미만이거나 refresh로 인증된 경우
        needs_new_access = refresh_ok or (
            access_payload is not None
            and _remaining_ratio(access_payload, settings.JWT_ACCESS_TOKEN_LIFETIME, now) < _ACCESS_REFRESH_THRESHOLD_RATIO
        )
        if needs_new_access:
            set_access_cookie(response, create_access_token(jwt_user))

        # Refresh token 슬라이딩 갱신: 남은 수명이 임계값 미만이면 재발급
        if refresh_token:
            payload = refresh_payload if refresh_payload is not None else _decode(refresh_token, "refresh")
            if payload and payload["exp"] - now.timestamp() < _REFRESH_REFRESH_THRESHOLD_SECONDS:
                set_refresh_cookie(response, create_refresh_token(jwt_user))

        # 관리자 토큰 슬라이딩 갱신 (관리자 로그아웃 응답이면 생략)
        admin_cookie = response.cookies.get(ADMIN_COOKIE)
        admin_cleared = admin_cookie is not None and not admin_cookie.value
        if admin_payload and not admin_cleared and (
            _remaining_ratio(admin_payload, settings.JWT_ACCESS_TOKEN_LIFETIME, now) < _ACCESS_REFRESH_THRESHOLD_RATIO
        ):
            set_admin_cookie(response, create_admin_token(jwt_user, admin_user))

        return response
