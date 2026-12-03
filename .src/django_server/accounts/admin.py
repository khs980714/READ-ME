from django.contrib import admin

from .models import Course, SocialAccount


@admin.register(SocialAccount)
class SocialAccountAdmin(admin.ModelAdmin):
    """역할·교육과정 변경은 계정 관리 페이지(/accounts/manage/)에서 합니다 (매니저 ↔ 교육과정 규칙 적용)."""

    list_display = ("provider", "username", "display_name", "role", "course", "cohort", "user", "last_login_at", "created_at")
    list_filter = ("provider", "role", "course")
    search_fields = ("username", "display_name", "provider_user_id", "user__username")
    readonly_fields = ("user", "provider", "provider_user_id", "avatar_hash", "role", "course", "cohort",
                       "last_login_at", "created_at", "updated_at")


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ("name", "is_system", "created_at")
    readonly_fields = ("is_system", "created_at")
