from django.conf import settings

from . import roles


def discord_account(request):
    """네비게이션 바·템플릿용 로그인/역할 정보.

    discord_account   로그인한 Discord 사용자의 SocialAccount (없으면 None)
    role / role_label 현재 역할 ("admin"/"manager"/"student"/None)
    can_manage        매니저 이상 (통계·도서 관리·데이터 관리)
    is_admin          관리자 (계정 관리·Django Admin)
    """
    account = getattr(request, "discord_account", None)
    role = getattr(request, "role", None)
    return {
        "discord_account": account,
        "role": role,
        "role_label": roles.ROLE_LABELS.get(role, ""),
        "can_manage": roles.has_role(request, roles.MANAGER),
        "is_admin": role == roles.ADMIN,
    }


def jwt_settings(request):
    """유휴 타임아웃 값을 모든 템플릿에 노출."""
    return {
        "idle_timeout_ms": settings.JWT_IDLE_TIMEOUT_MINUTES * 60 * 1000,
    }
