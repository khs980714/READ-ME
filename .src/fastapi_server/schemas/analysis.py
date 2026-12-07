"""질문 분석기 출력 스키마 (workspace/1207_chatbot.md §5-1)."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

INTENTS = (
    "keyword_search", "specific_search", "level_based", "goal_oriented",
    "career_certification", "book_detail", "toc_lookup", "compare", "out_of_scope",
)
Intent = Literal[
    "keyword_search", "specific_search", "level_based", "goal_oriented",
    "career_certification", "book_detail", "toc_lookup", "compare", "out_of_scope",
]
Level = Literal["입문", "초급", "중급", "고급"]
LEVELS: tuple[str, ...] = ("입문", "초급", "중급", "고급")

# 라운지 도서 카테고리 13개 (DB categories 테이블 기준)
CATEGORIES: tuple[str, ...] = (
    "보안", "취업", "자격증", "데이터베이스", "소프트웨어 공학", "프로그래밍 언어",
    "인공지능·데이터", "자료구조·알고리즘", "모바일 개발", "컴퓨터 과학", "웹 개발",
    "DevOps·클라우드", "IT 교양",
)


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
    is_followup: bool = False
    is_rephrase: bool = False
    dissatisfaction_signal: bool = False
    confidence: float = 0.5

    @field_validator("intent", mode="before")
    @classmethod
    def _intent(cls, v):
        return v if v in INTENTS else "specific_search"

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
