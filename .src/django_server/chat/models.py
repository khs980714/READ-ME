import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from books.models import Book


class ChatSession(models.Model):
    """채팅 세션. 소유자는 로그인 사용자(user) 또는 비로그인 익명 키(anon_key) 중 하나.

    보존 정책 (docs/accounts-chat.md §4):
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
        """FastAPI 질문 분석기(chains/query_analyzer.py)의 intent 값 (docs/chatbot-design.md §2)."""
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


class ChatUsage(models.Model):
    """챗봇 LLM 토큰 사용량 — 사용자·날짜별 누적 (계정 관리 > 사용량 화면).

    세션·메시지는 삭제·만료되므로 사용량은 따로 쌓습니다. user가 NULL인 행은 비로그인 사용자 합계.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chat_usages",
        verbose_name="사용자",
    )
    date = models.DateField(verbose_name="날짜")
    requests = models.PositiveIntegerField(default=0, verbose_name="질문 수")
    input_tokens = models.PositiveBigIntegerField(default=0, verbose_name="입력 토큰")
    output_tokens = models.PositiveBigIntegerField(default=0, verbose_name="출력 토큰")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="마지막 사용")

    class Meta:
        db_table = "chat_usage"
        verbose_name = "챗봇 사용량"
        verbose_name_plural = "챗봇 사용량"
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(fields=["user", "date"], name="uq_chat_usage_user_date"),
        ]
        indexes = [models.Index(fields=["date"], name="idx_chat_usage_date")]

    def __str__(self):
        return f"{self.user_id or 'anon'} {self.date}"


class ChatQueryStat(models.Model):
    """질문 1건의 분석 결과 — AI 챗봇 통계(도서 통계 > AI 챗봇 통계)용.

    세션·메시지와 연결하지 않아 채팅을 지우거나 세션이 만료돼도 남습니다.
    질문 원문과 사용자는 저장하지 않고 분석된 값(유형·주제·카테고리·난이도·추천 도서)과
    질문 당시의 그룹(역할·교육과정·기수)만 둡니다 — 그룹별 필터용.
    """

    class Group(models.TextChoices):
        MANAGER = "manager", "매니저"
        STUDENT = "student", "수강생"
        ANONYMOUS = "anon", "비로그인"

    created_at = models.DateTimeField(auto_now_add=True)
    date = models.DateField(verbose_name="날짜")
    intent = models.CharField(max_length=30, blank=True, verbose_name="질문 유형")
    topics = models.JSONField(default=list, verbose_name="주제 키워드",
                              help_text="분석기 keywords를 검색 동의어 대표 표기로 맞춘 값 (예: 파이썬 → Python)")
    domains = models.JSONField(default=list, verbose_name="카테고리")
    level = models.CharField(max_length=10, blank=True, verbose_name="난이도")
    book_ids = models.JSONField(default=list, verbose_name="추천 도서(book_list_id)")
    is_followup = models.BooleanField(default=False, verbose_name="후속 질문")
    role = models.CharField(max_length=10, choices=Group.choices, default=Group.ANONYMOUS,
                            verbose_name="역할", help_text="질문 당시 역할")
    course = models.ForeignKey("accounts.Course", on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="+", verbose_name="교육과정", help_text="질문 당시 교육과정")
    cohort = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="기수",
                                              help_text="질문 당시 기수 (매니저는 0)")

    class Meta:
        db_table = "chat_query_stats"
        verbose_name = "챗봇 질문 통계"
        verbose_name_plural = "챗봇 질문 통계"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["date"], name="idx_chat_qstat_date"),
            models.Index(fields=["course", "cohort", "date"], name="idx_chat_qstat_group"),
        ]

    def __str__(self):
        return f"{self.date} {self.intent} {', '.join(self.topics)}"
