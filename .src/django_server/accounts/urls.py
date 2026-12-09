from django.urls import path
from django.views.generic import RedirectView

from . import views

app_name = "accounts"

# config/urls.py 에서 루트("")로 include → 경로 앞부분(accounts/, members/)을 여기서 직접 지정합니다.
urlpatterns = [
    # ── 로그인·가입 (/accounts/...) ──
    path("accounts/login/", views.login_page, name="login"),            # 관리자 로그인 (Discord 로그인 선행 필수)
    path("accounts/logout/", views.logout_view, name="logout"),         # 전체 로그아웃
    path("accounts/admin-logout/", views.admin_logout_view, name="admin_logout"),  # 관리자 로그인만 해제
    path("accounts/onboarding/", views.onboarding, name="onboarding"),  # 최초 가입 시 교육과정 선택
    path("accounts/discord/login/", views.discord_login, name="discord_login"),
    path("accounts/discord/callback/", views.discord_callback, name="discord_callback"),

    # ── 계정 관리 (/members/..., 관리자 전용) ──
    path("members/", views.account_manage, name="manage"),              # 계정 관리
    path("members/courses/", views.course_manage, name="courses"),      # 교육과정 편집
    path("members/usage/", views.usage_manage, name="usage"),           # 개인별 AI 챗봇 사용량(토큰)

    # 예전 주소 → 새 주소 (쿼리스트링 유지)
    path("accounts/manage/", RedirectView.as_view(pattern_name="accounts:manage", query_string=True)),
    path("accounts/courses/", RedirectView.as_view(pattern_name="accounts:courses", query_string=True)),
]
