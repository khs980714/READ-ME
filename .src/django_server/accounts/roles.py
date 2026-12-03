"""역할(Role)과 접근 권한.

  admin    관리자 — .env ADMIN_DISCORD_USERNAMES에 등록된 Discord 계정으로 로그인한 뒤
                    관리자 로그인(/accounts/login/)까지 마친 상태. 모든 페이지 + 계정 관리.
  manager  매니저 — Discord 사용자. 계정 관리를 제외한 모든 페이지.
  student  수강생 — Discord 사용자(기본값). 도서 목록·상세, AI 챗봇만.

비로그인 사용자는 수강생과 같은 페이지(도서 목록·상세, AI 챗봇)만 볼 수 있습니다.
request.role 은 accounts.middleware.JWTAuthMiddleware 가 설정합니다.
"""

from __future__ import annotations

from functools import wraps

from django.conf import settings
from django.shortcuts import redirect

ADMIN = "admin"
MANAGER = "manager"
STUDENT = "student"

ROLE_LABELS = {ADMIN: "관리자", MANAGER: "매니저", STUDENT: "수강생"}
_RANK = {None: 0, STUDENT: 1, MANAGER: 2, ADMIN: 3}


def has_role(request, minimum: str) -> bool:
    """request의 역할이 minimum 이상인지 (admin > manager > student)."""
    return _RANK.get(getattr(request, "role", None), 0) >= _RANK[minimum]


def is_admin_discord_username(username: str | None) -> bool:
    """관리자 로그인이 허용된 Discord username인지 (.env ADMIN_DISCORD_USERNAMES)."""
    return bool(username) and username.lower() in settings.ADMIN_DISCORD_USERNAMES


def role_required(minimum: str):
    """minimum 역할 미만이면 도서 목록으로 리다이렉트."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not has_role(request, minimum):
                return redirect("books:list")
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator


manager_required = role_required(MANAGER)
admin_required = role_required(ADMIN)
