"""
JWT 쿠키 기반 인증 + 역할(request.role) 미들웨어.

쿠키·토큰 발급과 검증은 accounts/tokens.py에 있습니다 (readme_access / readme_refresh / readme_admin).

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

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.shortcuts import redirect
from django.urls import reverse

from . import roles, services
from .models import SocialAccount
from .tokens import (
    ACCESS_COOKIE,
    ADMIN_COOKIE,
    REFRESH_COOKIE,
    create_access_token,
    create_admin_token,
    create_refresh_token,
    decode_token,
    is_clearing_cookie,
    set_access_cookie,
    set_admin_cookie,
    set_refresh_cookie,
)

User = get_user_model()

# Access token 슬라이딩 갱신 임계값: 남은 수명이 전체 수명의 이 비율 미만이면 재발급
_ACCESS_REFRESH_THRESHOLD_RATIO = 1 / 3
# Refresh token 슬라이딩 갱신 임계값(초): 남은 수명이 이 값 미만이면 재발급 (1일)
_REFRESH_REFRESH_THRESHOLD_SECONDS = 86400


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
    payload = decode_token(token, "admin")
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
            payload = decode_token(access_token, "access")
            if payload:
                account = _discord_account_for(payload["user_id"])
                if account:
                    access_payload = payload

        # 2단계: Access token 실패 → Refresh token으로 재발급 시도
        if account is None and refresh_token:
            payload = decode_token(refresh_token, "refresh")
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
        if jwt_user is None or is_clearing_cookie(response, ACCESS_COOKIE):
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
            payload = refresh_payload if refresh_payload is not None else decode_token(refresh_token, "refresh")
            if payload and payload["exp"] - now.timestamp() < _REFRESH_REFRESH_THRESHOLD_SECONDS:
                set_refresh_cookie(response, create_refresh_token(jwt_user))

        # 관리자 토큰 슬라이딩 갱신 (관리자 로그아웃 응답이면 생략)
        if admin_payload and not is_clearing_cookie(response, ADMIN_COOKIE) and (
            _remaining_ratio(admin_payload, settings.JWT_ACCESS_TOKEN_LIFETIME, now) < _ACCESS_REFRESH_THRESHOLD_RATIO
        ):
            set_admin_cookie(response, create_admin_token(jwt_user, admin_user))

        return response
