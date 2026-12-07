import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from books.models import Book


class ChatSession(models.Model):
    """채팅 세션. 소유자는 로그인 사용자(user) 또는 비로그인 익명 키(anon_key) 중 하나.

    보존 정책 (workspace/chat-server-storage-db-design.md 5-5절):
      - 소유자당 최대 5개
      - 비로그인: 마지막 대화 후 24시간, 로그인: 마지막 대화 후 6개월 지나면 삭제
    둘 다 NULL인 행은 구 /chat/old 쿠키 세션이며 자동 삭제 대상에서 제외됩니다.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chat_sessions",
        verbose_name="사용자",
    )
    anon_key = models.UUIDField(null=True, blank=True, verbose_name="익명 키",
                                help_text="비로그인 사용자 식별 쿠키(readme_anon) 값")
    title = models.CharField(max_length=100, blank=True, default="", verbose_name="제목")
    created_at = models.DateTimeField(auto_now_add=True)
    # auto_now 미사용: 메시지 저장 시에만 갱신해야 목록 순서·만료 시각이 "마지막 대화" 기준이 됨
    last_active_at = models.DateTimeField(default=timezone.now, verbose_name="마지막 대화")

    class Meta:
        db_table = "chat_sessions"
        verbose_name = "챗봇 세션"
        verbose_name_plural = "챗봇 세션"
        ordering = ["-last_active_at"]
        indexes = [
            models.Index(fields=["user", "-last_active_at"], name="idx_chat_session_user_active"),
            models.Index(fields=["anon_key", "-last_active_at"], name="idx_chat_session_anon_active"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~(models.Q(user__isnull=False) & models.Q(anon_key__isnull=False)),
                name="ck_chat_session_single_owner",
            ),
        ]

    def touch(self) -> None:
        """메시지 저장 시 호출: 마지막 대화 시각 갱신."""
        self.last_active_at = timezone.now()
        ChatSession.objects.filter(pk=self.pk).update(last_active_at=self.last_active_at)

    def __str__(self):
        return str(self.id)


class ChatMessage(models.Model):
    class Role(models.TextChoices):
        USER = "user", "사용자"
        ASSISTANT = "assistant", "AI"

    class QuestionType(models.TextChoices):
        """FastAPI 질문 분석기(chains/query_analyzer.py)의 intent 값 (workspace/1207_chatbot.md §2)."""
        KEYWORD_SEARCH        = "keyword_search",        "도서 목록 조회"
        SPECIFIC_SEARCH       = "specific_search",        "특정 기술·키워드 탐색"
        GOAL_ORIENTED         = "goal_oriented",           "진로·목적 큐레이션"
        CAREER_CERTIFICATION  = "career_certification",    "자격증·포트폴리오"
        LEVEL_BASED           = "level_based",             "수준별 추천"
        BOOK_DETAIL           = "book_detail",             "특정 도서 설명"
        TOC_LOOKUP            = "toc_lookup",              "목차·세부 주제 검색"
        COMPARE               = "compare",                 "도서 비교"
        OUT_OF_SCOPE          = "out_of_scope",             "도서 무관"

    session = models.ForeignKey(ChatSession, on_delete=models.CASCADE, related_name="messages", verbose_name="세션")
    role = models.CharField(max_length=20, choices=Role.choices, verbose_name="역할")
    content = models.TextField(verbose_name="내용")
    question_type = models.CharField(
        max_length=20, choices=QuestionType.choices, blank=True, verbose_name="질문 유형",
        help_text="assistant 메시지에만 설정"
    )
    blocks = models.JSONField(
        null=True, blank=True, verbose_name="응답 블록",
        help_text="assistant 응답 봉투 {schema_version, intent, format, blocks}. 도서 정보는 조회 시 채움",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "chat_messages"
        verbose_name = "챗봇 메시지"
        verbose_name_plural = "챗봇 메시지"
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["session", "created_at"], name="idx_chat_msg_session_created"),
        ]

    def __str__(self):
        return f"[{self.role}] {self.content[:40]}"


class ChatRecommendation(models.Model):
    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="recommendations", verbose_name="메시지")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="recommendations", verbose_name="도서")
    similarity_score = models.FloatField(verbose_name="유사도 점수")
    rank = models.PositiveSmallIntegerField(verbose_name="추천 순위")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "chat_recommendations"
        unique_together = ("message", "book")
        ordering = ["rank"]
        verbose_name = "추천 도서"
        verbose_name_plural = "추천 도서"

    def __str__(self):
        return f"Rank{self.rank} {self.book.title}"
