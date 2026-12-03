from django.urls import path
from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_page, name="login"),            # 관리자 로그인 (Discord 로그인 선행 필수)
    path("logout/", views.logout_view, name="logout"),         # 전체 로그아웃
    path("admin-logout/", views.admin_logout_view, name="admin_logout"),  # 관리자 로그인만 해제
    path("manage/", views.account_manage, name="manage"),      # 계정 관리 (관리자 전용)
    path("courses/", views.course_manage, name="courses"),     # 교육과정 편집 (관리자 전용)
    path("onboarding/", views.onboarding, name="onboarding"),  # 최초 가입 시 교육과정 선택
    path("discord/login/", views.discord_login, name="discord_login"),
    path("discord/callback/", views.discord_callback, name="discord_callback"),
]
