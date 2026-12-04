from django.conf import settings
from django.db import models


class Course(models.Model):
    """교육과정. 계정 관리에서 관리자가 추가하며, 소속 인원이 없을 때만 삭제할 수 있습니다.

    is_system=True 인 '매니저' 과정은 매니저 역할 전용(기수 0)으로 자동 관리되며
    삭제·직접 배정·가입 시 선택 대상에서 제외됩니다.
    """

    MANAGER_NAME = "매니저"

    name = models.CharField(max_length=50, unique=True, verbose_name="교육과정명")
    is_system = models.BooleanField(default=False, verbose_name="시스템 과정")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "courses"
        verbose_name = "교육과정"
        verbose_name_plural = "교육과정"
        ordering = ["-is_system", "name"]

    def __str__(self):
        return self.name

    @classmethod
    def manager_course(cls) -> "Course":
        course, _ = cls.objects.get_or_create(name=cls.MANAGER_NAME, defaults={"is_system": True})
        return course


class SocialAccount(models.Model):
    """외부 OAuth 계정(Discord) ↔ auth_user 연결.

    Discord 사용자는 최초 로그인 시 auth_user(username="discord_{id}", 비밀번호 사용 불가)가
    생성되고 이 테이블로 연결됩니다. 이메일·Discord 토큰은 저장하지 않습니다.
    """

    class Provider(models.TextChoices):
        DISCORD = "discord", "Discord"

    class Role(models.TextChoices):
        """Discord 사용자에게 부여하는 역할. 관리자(admin)는 관리자 로그인으로만 얻으므로 여기 없음."""
        MANAGER = "manager", "매니저"
        STUDENT = "student", "수강생"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="social_accounts",
        verbose_name="사용자",
    )
    provider = models.CharField(max_length=20, choices=Provider.choices, verbose_name="제공자")
    provider_user_id = models.CharField(max_length=32, verbose_name="제공자 사용자 ID",
                                        help_text="Discord snowflake ID")
    username = models.CharField(max_length=64, blank=True, verbose_name="계정명")
    display_name = models.CharField(max_length=64, blank=True, verbose_name="표시 이름",
                                    help_text="Discord global_name")
    avatar_hash = models.CharField(max_length=64, blank=True, verbose_name="아바타 해시")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.STUDENT, verbose_name="역할")
    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,          # 소속 인원이 있는 교육과정은 삭제 불가
        null=True,
        blank=True,
        related_name="members",
        verbose_name="교육과정",
    )
    cohort = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="기수",
                                              help_text="매니저는 0")
    onboarding_done = models.BooleanField(default=False, verbose_name="교육과정 선택 완료",
                                          help_text="최초 로그인 시 교육과정 선택(미지정 포함)을 마쳤는지")
    last_login_at = models.DateTimeField(null=True, blank=True, verbose_name="마지막 로그인")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_social_accounts"
        verbose_name = "소셜 계정"
        verbose_name_plural = "소셜 계정"
        constraints = [
            models.UniqueConstraint(fields=["provider", "provider_user_id"], name="uq_social_provider_uid"),
            models.UniqueConstraint(fields=["user", "provider"], name="uq_social_user_provider"),
        ]

    def __str__(self):
        return f"{self.get_provider_display()}:{self.username or self.provider_user_id}"

    @property
    def cohort_label(self) -> str:
        return f"{self.cohort}기" if self.cohort is not None else ""

    @property
    def course_label(self) -> str:
        """계정 관리 표시용: 미지정 / 매니저 / '과정명 n기'."""
        if self.course is None:
            return "미지정"
        if self.course.is_system or self.cohort is None:
            return self.course.name
        return f"{self.course.name} {self.cohort}기"

    @property
    def name(self) -> str:
        """화면 표시용 이름 (global_name → username 순)."""
        return self.display_name or self.username

    @property
    def avatar_url(self) -> str:
        if self.avatar_hash:
            return f"https://cdn.discordapp.com/avatars/{self.provider_user_id}/{self.avatar_hash}.png?size=64"
        # 아바타 미설정 사용자: Discord 기본 아바타 (신규 사용자명 체계 기준 인덱스)
        try:
            index = (int(self.provider_user_id) >> 22) % 6
        except ValueError:
            index = 0
        return f"https://cdn.discordapp.com/embed/avatars/{index}.png"
