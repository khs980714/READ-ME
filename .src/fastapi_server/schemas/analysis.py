"""질문 분석기 출력 스키마 (docs/chatbot-design.md §5-1)."""

import logging
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from constants import CATEGORIES, INTENTS, LEVELS

logger = logging.getLogger(__name__)

# Literal[tuple]은 Literal[*항목]과 같습니다 — 값 목록은 constants.py 한 곳에서만 관리
Intent = Literal[INTENTS]
Level = Literal[LEVELS]


def _str_list(v, limit: int, max_len: int = 40) -> list[str]:
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for x in v:
        if isinstance(x, str) and x.strip():
            s = x.strip()[:max_len]
            if s not in out:
                out.append(s)
    return out[:limit]


class QueryAnalysis(BaseModel):
    intent: Intent = "specific_search"
    domains: list[str] = Field(default_factory=list)
    level: Level | None = None
    level_range: list[Level] | None = None
    keywords: list[str] = Field(default_factory=list)
    mentioned_books: list[str] = Field(default_factory=list)
    goal: str | None = None
    exam_type: Literal["필기", "실기"] | None = None
    missing_info: list[str] = Field(default_factory=list)
    must_ask: bool = False                                     # 묻지 않으면 답할 수 없는가 (물을 것은 missing_info[0])
    wants_order: bool = False                                  # 순서를 묻는 질문인가 ("뭐부터", "순서대로")
    stage_queries: list[str] = Field(default_factory=list)     # 단계별 검색어 (쉬운 것부터, 최대 4)
    is_followup: bool = False
    is_rephrase: bool = False
    dissatisfaction_signal: bool = False
    confidence: float = 0.5

    @field_validator("intent", mode="before")
    @classmethod
    def _intent(cls, v):
        return v if v in INTENTS else "specific_search"

    @field_validator("must_ask", mode="before")
    @classmethod
    def _must_ask(cls, v):
        return v is True    # 헷갈리는 값은 묻지 않는 쪽으로

    @field_validator("level", "exam_type", mode="before")
    @classmethod
    def _nullable_enum(cls, v):
        return None if v in ("", "null", "None") else v

    @field_validator("level", mode="before")
    @classmethod
    def _level(cls, v):
        return v if v in LEVELS else None

    @field_validator("exam_type", mode="before")
    @classmethod
    def _exam(cls, v):
        return v if v in ("필기", "실기") else None

    @field_validator("level_range", mode="before")
    @classmethod
    def _level_range(cls, v):
        if not isinstance(v, list) or len(v) != 2 or not all(x in LEVELS for x in v):
            return None
        a, b = sorted(v, key=LEVELS.index)
        return [a, b]

    @field_validator("domains", mode="before")
    @classmethod
    def _domains(cls, v):
        return [d for d in _str_list(v, 3) if d in CATEGORIES]

    @field_validator("keywords", mode="before")
    @classmethod
    def _keywords(cls, v):
        return _str_list(v, 6)

    @field_validator("mentioned_books", mode="before")
    @classmethod
    def _mentioned(cls, v):
        return _str_list(v, 3, max_len=100)

    @field_validator("missing_info", mode="before")
    @classmethod
    def _missing(cls, v):
        return _str_list(v, 3)

    @field_validator("stage_queries", mode="before")
    @classmethod
    def _stage_queries(cls, v):
        return _str_list(v, 4)

    @field_validator("goal", mode="before")
    @classmethod
    def _goal(cls, v):
        return v.strip()[:60] if isinstance(v, str) and v.strip() and v != "null" else None

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, v):
        try:
            return min(1.0, max(0.0, float(v)))
        except (TypeError, ValueError):
            return 0.5


class PendingClarify(BaseModel):
    """되물은 응답에 남겨 둔 값 (envelope["pending"]) — 다음 메시지에서 Django가 돌려줌. chains/clarify.py"""

    topic: str = Field(default="", max_length=40)       # broad_topics.json의 항목. 분석기 판단으로 되물었으면 ""
    need: str = Field(min_length=1, max_length=40)
    asked: list[str] = Field(default_factory=list, max_length=5)
    question: str = Field(min_length=1, max_length=2500)
    options: list[str] = Field(default_factory=list, max_length=6)
    analysis: QueryAnalysis


def parse_pending(value) -> PendingClarify | None:
    """저장된 값이 깨져 있어도 대화가 계속되게 없는 것으로 처리."""
    try:
        return PendingClarify.model_validate(value) if value else None
    except ValidationError:
        logger.warning("되묻기 정보(pending)를 읽을 수 없어 무시")
        return None
