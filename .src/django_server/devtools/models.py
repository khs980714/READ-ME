"""개발자 페이지 데이터 — 모델 설정 · 모델 상태 점검 기록 · 벤치마크."""

from django.conf import settings
from django.db import models
from django.utils import timezone


class Role(models.TextChoices):
    """모델을 쓰는 곳. FastAPI model_config.ROLES 와 같은 값."""
    ANSWER = "answer", "답변 작성 (LLM)"
    ANALYZER = "analyzer", "질문 분석 (LLM)"
    CLASSIFIER = "classifier", "도서 분류 (LLM)"
    EMBEDDING = "embedding", "임베딩"


class Area(models.TextChoices):
    """벤치마크 분야 — 모델 역할별 평가 + 질문 하나가 끝까지 가는 전체 흐름."""
    FLOW = "flow", "전체 흐름"
    ANSWER = Role.ANSWER.value, Role.ANSWER.label
    ANALYZER = Role.ANALYZER.value, Role.ANALYZER.label
    CLASSIFIER = Role.CLASSIFIER.value, Role.CLASSIFIER.label
    EMBEDDING = Role.EMBEDDING.value, Role.EMBEDDING.label
    # 모델 평가 화면: 문항(정답표)은 EVAL 하나, 실행 기록은 분석·임베딩으로 나뉨. 채점은 evaluation.py
    EVAL = "eval", "모델 평가"
    EVAL_ANALYZER = "eval_analyzer", "질문 분석 평가"
    EVAL_EMBEDDING = "eval_embedding", "임베딩 검색 평가"


class DevSetting(models.Model):
    """실행 중에 바꾸는 설정 (키-값). FastAPI model_config.py도 이 테이블을 직접 읽습니다.

    model.<role>    {"provider": "nvidia", "model": "..."}  없으면 .env 기본값
    chat.streaming  true / false                            없으면 false
    eval.columns    ["intent", "keywords", ...]             모델 평가에서 채점할 항목
    eval.rules      {"intent": "any"}                       any = 하나만 맞으면 됨, 없으면 all (모두)
    """

    key = models.CharField(max_length=50, primary_key=True)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")

    class Meta:
        db_table = "dev_settings"
        verbose_name = "개발자 설정"
        verbose_name_plural = "개발자 설정"

    def __str__(self):
        return self.key


class ModelHealth(models.Model):
    """모델 점검 1건. 역할마다 가장 최근 행이 현재 상태 (health.KEEP_DAYS 지나면 삭제)."""

    class Trigger(models.TextChoices):
        AUTO = "auto", "자동"
        MANUAL = "manual", "직접 실행"

    role = models.CharField(max_length=20, choices=Role.choices)
    provider = models.CharField(max_length=20)
    model = models.CharField(max_length=200)
    ok = models.BooleanField()
    error_code = models.CharField(max_length=60, blank=True)
    error_message = models.CharField(max_length=500, blank=True)
    latency_ms = models.PositiveIntegerField(default=0)
    trigger = models.CharField(max_length=10, choices=Trigger.choices, default=Trigger.AUTO)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "dev_model_health"
        verbose_name = "모델 점검 기록"
        verbose_name_plural = "모델 점검 기록"
        ordering = ["-checked_at"]
        indexes = [models.Index(fields=["role", "-checked_at"], name="idx_dev_health_role_time")]

    def __str__(self):
        return f"{self.role} {'OK' if self.ok else self.error_code}"


class BenchmarkCase(models.Model):
    """테스트 문항 — 이 입력에는 이 결과가 나와야 한다.

    expected 형식
      flow        {"format": "roadmap", "intent"?: ..., "book_codes"?: [...], "contains"?: [...]}  ?는 없으면 채점 안 함
      embedding   {"book_codes": ["D-001", ...]}   검색 결과에 나와야 할 도서
      analyzer    {"intent": "level_based"}
      classifier  {"difficulty": "입문"}            input은 "제목\\n소개"
      answer      {"contains": ["정보처리기사"]}     응답에 모두 들어 있어야 할 말
      eval        {"answers"?: {"keywords": [["Colab", "코랩"], ["머신러닝"]], ...}, "book_codes"?: [...], "holdout"?: true}
                  answers의 안쪽 목록은 같은 말. 정답이 없는 항목은 키를 넣지 않음
    """

    role = models.CharField(max_length=20, choices=Area.choices)
    input = models.TextField()
    expected = models.JSONField()
    note = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "dev_benchmark_cases"
        verbose_name = "벤치마크 문항"
        verbose_name_plural = "벤치마크 문항"
        ordering = ["role", "id"]
        constraints = [models.UniqueConstraint(fields=["role", "input"], name="uq_dev_case_role_input")]

    def __str__(self):
        return f"[{self.role}] {self.input[:40]}"


class BenchmarkRun(models.Model):
    """평가 1회 = 기록 1줄 (분야 | 모델 | 일자 | 평가지표). 질문별 응답은 BenchmarkResult.

    비교표에는 모델별 최근 완료 1건을, 벤치마크 기록 탭에는 전부 보여 줍니다.
    전체 흐름은 역할마다 모델이 있어 role_models에 {"analyzer": {"provider", "model"}, ...}로 넣고, model에는 합친 이름을 둡니다.
    """

    # 모델 평가(eval_analyzer·eval_embedding)의 metrics: reps 응답 횟수, prompt_version, ms 중앙값, errors 못 받은 응답 수,
    # dead=True면 이어서 실행할 수 없음. failed인데 dead가 없으면 중지했거나 끊긴 것이라 이어서 실행할 수 있음
    class Status(models.TextChoices):
        QUEUED = "queued", "대기"
        RUNNING = "running", "진행 중"
        DONE = "done", "완료"
        FAILED = "failed", "실패"

    role = models.CharField(max_length=20, choices=Area.choices)
    provider = models.CharField(max_length=20, blank=True)
    model = models.CharField(max_length=700)
    role_models = models.JSONField(default=dict, blank=True, help_text="전체 흐름: 역할별 모델")
    question = models.TextField(blank=True, help_text="문항 대신 직접 입력한 질문 1개 (채점·비교표 제외)")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    progress = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    metrics = models.JSONField(default=dict)
    error = models.CharField(max_length=600, blank=True)
    note = models.CharField(max_length=200, blank=True, help_text="측정 환경 등")
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "dev_benchmark_runs"
        verbose_name = "벤치마크 결과"
        verbose_name_plural = "벤치마크 결과"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["role", "status", "-finished_at"], name="idx_dev_run_role_status")]

    def __str__(self):
        return f"[{self.role}] {self.model} {self.status}"


class BenchmarkResult(models.Model):
    """기록 1줄에 이어지는 질문 1개의 응답. 문항을 나중에 고치거나 지워도 그대로 남게 입력·기대 결과를 복사해 둠.

    모델 평가는 점수(ok)를 저장하지 않고, 응답만 아래 형식으로 둡니다 (채점은 evaluation.py).
      eval_analyzer   {"nth": 1, "analysis": {...}, "raw": {모델이 낸 그대로}}   형식 오류면 {"nth": 1, "format_error": true}
      eval_embedding  {"nth": 1, "ranked": [[book_list_id, 유사도], ...], "rules": [book_list_id, ...], "keywords": [...]}
    """

    run = models.ForeignKey(BenchmarkRun, on_delete=models.CASCADE, related_name="results")
    case = models.ForeignKey(BenchmarkCase, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    seq = models.PositiveIntegerField()
    input = models.TextField()
    expected = models.JSONField(default=dict)
    output = models.JSONField(default=dict, help_text="모델의 응답")
    ok = models.BooleanField(null=True, help_text="null = 채점하지 않음")
    ms = models.PositiveIntegerField(null=True)
    error = models.CharField(max_length=600, blank=True)

    class Meta:
        db_table = "dev_benchmark_results"
        verbose_name = "벤치마크 질문별 응답"
        verbose_name_plural = "벤치마크 질문별 응답"
        ordering = ["run", "seq"]
        constraints = [models.UniqueConstraint(fields=["run", "seq"], name="uq_dev_result_run_seq")]

    def __str__(self):
        return f"{self.run_id}-{self.seq} {self.input[:40]}"


class BenchmarkNode(models.Model):
    """전체 흐름에서 질문 1개가 거친 노드 1개 (FastAPI chains/trace.py)."""

    result = models.ForeignKey(BenchmarkResult, on_delete=models.CASCADE, related_name="nodes")
    seq = models.PositiveIntegerField()
    node = models.CharField(max_length=20)
    provider = models.CharField(max_length=20, blank=True)
    model = models.CharField(max_length=200, blank=True, help_text="모델을 쓰지 않은 노드는 빈 값")
    output = models.JSONField(default=dict)
    next_node = models.CharField(max_length=20, blank=True, help_text="빈 값 = 여기서 끝남")
    ok = models.BooleanField(null=True, help_text="null = 채점하지 않음")
    ms = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=600, blank=True)

    class Meta:
        db_table = "dev_benchmark_nodes"
        verbose_name = "벤치마크 노드 기록"
        verbose_name_plural = "벤치마크 노드 기록"
        ordering = ["result", "seq"]
        constraints = [models.UniqueConstraint(fields=["result", "seq"], name="uq_dev_node_result_seq")]

    def __str__(self):
        return f"{self.result_id}-{self.seq} {self.node}"


class BenchmarkVector(models.Model):
    """벤치마크용 도서 벡터 캐시 — 문항만 바꿔 다시 돌릴 때 도서를 다시 임베딩하지 않게 함.

    서비스가 쓰는 book_embeddings와는 별개입니다 (벤치마크가 서비스 벡터를 덮어쓰지 않음).
    """

    provider = models.CharField(max_length=20)
    model = models.CharField(max_length=200)
    book_list = models.ForeignKey("books.BookList", on_delete=models.CASCADE, related_name="+")
    text_hash = models.CharField(max_length=64)
    vector = models.BinaryField(help_text="정규화한 float32 배열")

    class Meta:
        db_table = "dev_benchmark_vectors"
        verbose_name = "벤치마크 도서 벡터"
        verbose_name_plural = "벤치마크 도서 벡터"
        constraints = [
            models.UniqueConstraint(fields=["provider", "model", "book_list"], name="uq_dev_vector_model_book"),
        ]
