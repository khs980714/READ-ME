"""응답 블록 스키마 (docs/chatbot-design.md §3, §4-1).

양식 = Pydantic 모델 = 프롬프트 파일(prompts/composer/formats/*.md) = 프런트 렌더러(chatbot.js)
를 1:1로 맞춥니다.

설계 문서와 다른 점
  - 글자 수·개수 제한을 넘으면 검증 실패 대신 **잘라냅니다** (LLM이 조금 넘겨도 응답 전체가
    버려지지 않도록). 잘라낸 문자열은 프런트에서 항상 textContent로만 렌더링합니다.
  - 봉투 전체가 아니라 **블록 단위로 검증**해 잘못된 블록만 버립니다 (chains/composer.py).
  - LLM 출력의 intent·format은 신뢰하지 않고 서버 값으로 덮어씁니다.
"""

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, BeforeValidator, Field, TypeAdapter, model_validator, field_validator

from constants import LEVELS

SCHEMA_VERSION = "rf-1"


def _clip(n: int):
    def f(v: Any) -> Any:
        if v is None:
            return v
        if not isinstance(v, str):
            v = str(v)
        v = " ".join(v.split())
        return v if len(v) <= n else v[: n - 1] + "…"
    return BeforeValidator(f)


def _cap(n: int):
    """리스트 길이 상한 — 넘치면 앞에서부터 n개만."""
    return BeforeValidator(lambda v: v[:n] if isinstance(v, list) else v)


Text = lambda n: Annotated[str, _clip(n)]  # noqa: E731
OptText = lambda n: Annotated[str | None, _clip(n)]  # noqa: E731


class BookRef(BaseModel):
    book_list_id: int
    reason: Text(140) = ""


def _refs(n: int):
    return Annotated[list[BookRef], _cap(n), Field(min_length=1)]


class TextBlock(BaseModel):
    type: Literal["text"] = "text"
    content: Text(400)


class BookCardsBlock(BaseModel):
    type: Literal["book_cards"] = "book_cards"
    title: OptText(40) = None
    items: _refs(6)


class TableRow(BaseModel):
    book_list_id: int


class BookTableBlock(BaseModel):
    """keyword_search 결과표 — 서버가 직접 생성. 행의 표시 값은 Django가 book_list_id로 채움."""
    type: Literal["book_table"] = "book_table"
    keyword: Text(40) = ""
    total: int = 0
    rows: Annotated[list[TableRow], _cap(30)]
    more_ids: Annotated[list[int], _cap(300)] = []   # "도서 목록에서 더 보기" 대상 — 링크는 Django가 도서 코드로 만듦
    more_url: OptText(200) = None   # 예전 저장본 호환 (/?q=키워드)


class BookGroup(BaseModel):
    label: Text(40)
    total: int = 0                                  # 제목이 같은 분권은 1종으로 셈
    rows: Annotated[list[TableRow], _cap(5), Field(min_length=1)]
    more_ids: Annotated[list[int], _cap(300)] = []


class BookGroupsBlock(BaseModel):
    """넓은 질문의 갈래별 도서 묶음 — 서버가 직접 생성 (chains/broad.py)."""
    type: Literal["book_groups"] = "book_groups"
    topic: Text(40) = ""
    axis: Text(40) = ""
    groups: Annotated[list[BookGroup], _cap(20), Field(min_length=1)]


class LadderStep(BaseModel):
    level: Literal[LEVELS]
    tip: Text(120) = ""
    items: _refs(3)


class LevelLadderBlock(BaseModel):
    type: Literal["level_ladder"] = "level_ladder"
    topic: Text(40) = ""
    steps: Annotated[list[LadderStep], _cap(4), Field(min_length=1)]


class RoadmapStage(BaseModel):
    order: int = 0
    title: Text(30)
    goal: Text(100) = ""
    # 빈 단계도 일단 받음 — LLM이 책 없는 단계를 하나 섞어도 로드맵 전체가 버려지지 않게.
    # 빈 단계는 composer._sanitize_block이 지우고, 단계가 하나도 안 남으면 블록을 버림
    items: Annotated[list[BookRef], _cap(3)] = []


class RoadmapBlock(BaseModel):
    type: Literal["roadmap"] = "roadmap"
    target: Text(40) = ""
    stages: Annotated[list[RoadmapStage], _cap(4), Field(min_length=1)]


class CertSection(BaseModel):
    name: Literal["필기", "실기", "기출·모의고사", "개념 보강"]
    items: _refs(4)


class CertSet(BaseModel):
    label: Text(50)
    book_list_ids: Annotated[list[int], _cap(4), Field(min_length=2)]
    note: OptText(80) = None


class CertKitBlock(BaseModel):
    type: Literal["cert_kit"] = "cert_kit"
    exam: Text(40)
    sections: Annotated[list[CertSection], _cap(4), Field(min_length=1)]
    sets: Annotated[list[CertSet], _cap(3)] = []
    notes: Annotated[list[Text(120)], _cap(3)] = []

    @field_validator("sets", mode="before")
    @classmethod
    def _drop_single_sets(cls, v):
        """LLM이 책 1권짜리 세트를 만들면 그 세트만 버림 (양식 전체가 실패해 기본 카드로 바뀌지 않게)."""
        if not isinstance(v, list):
            return v
        return [s for s in v if not (isinstance(s, dict) and isinstance(s.get("book_list_ids"), list) and len(s["book_list_ids"]) < 2)]


class BookDetailBlock(BaseModel):
    type: Literal["book_detail"] = "book_detail"
    book_list_id: int
    summary: Text(300)
    target_reader: Annotated[list[Text(60)], _cap(3)] = []
    key_topics: Annotated[list[Text(30)], _cap(6)] = []
    toc_highlights: Annotated[list[Text(120)], _cap(5)] = []


def _split_chapters(v):
    """LLM이 목차일치 줄들을 " ; "로 이어 한 문자열로 쓰는 경우 다시 나눔."""
    if not isinstance(v, list):
        return v
    out: list[str] = []
    for x in v:
        for part in str(x).split(" ; "):
            part = part.strip(" ;")
            if part and part not in out:
                out.append(part)
    return out[:4]


class TocMatch(BaseModel):
    book_list_id: int
    chapters: Annotated[list[Text(160)], BeforeValidator(_split_chapters), Field(min_length=1)]
    why: Text(120) = ""


class TocMatchBlock(BaseModel):
    type: Literal["toc_match"] = "toc_match"
    query_topic: Text(40) = ""
    matches: Annotated[list[TocMatch], _cap(5), Field(min_length=1)]


class ComparisonBlock(BaseModel):
    type: Literal["comparison"] = "comparison"
    book_list_ids: Annotated[list[int], Field(min_length=2, max_length=3)]
    criteria: Annotated[list[Text(20)], _cap(6), Field(min_length=1)]
    cells: list[list[Text(60)]]
    verdict: Text(250) = ""

    @model_validator(mode="after")
    def _shape(self):
        # 행 = criteria, 열 = 책. 모자란 칸은 "정보 부족"으로 채우고 넘치는 칸은 버림
        cols = len(self.book_list_ids)
        rows = []
        for i in range(len(self.criteria)):
            row = self.cells[i] if i < len(self.cells) else []
            row = (list(row) + ["정보 부족"] * cols)[:cols]
            rows.append(row)
        self.cells = rows
        return self


class ClarifyBlock(BaseModel):
    type: Literal["clarify"] = "clarify"
    question: Text(100)
    options: Annotated[list[Text(30)], _cap(5), Field(min_length=2)]
    need: Text(20) = ""                                         # 필요한 정보 이름 ("사용 언어")
    examples: Annotated[list[Text(50)], _cap(3)] = []
    hint: Text(60) = ""
    allow_free_text: bool = True


class NoticeBlock(BaseModel):
    type: Literal["notice"] = "notice"
    level: Literal["info", "warn"] = "info"
    content: Text(300)


class FollowupsBlock(BaseModel):
    type: Literal["followups"] = "followups"
    suggestions: Annotated[list[Text(30)], _cap(3), Field(min_length=1)]


class TocSection(BaseModel):
    title: Text(120) = ""
    items: Annotated[list[Text(120)], _cap(61)] = []


class TocChapter(BaseModel):
    title: Text(120) = ""
    kind: Literal["chapter", "part"] = "chapter"
    sections: Annotated[list[TocSection], _cap(60)] = []


class TocFullBlock(BaseModel):
    """특정 도서의 전체 목차 (서버가 DB 목차로 직접 생성, LLM 미사용)."""
    type: Literal["toc_full"] = "toc_full"
    book_list_id: int
    chapters: Annotated[list[TocChapter], _cap(80), Field(min_length=1)]
    highlight: Annotated[list[Text(30)], _cap(6)] = []   # 강조할 주제어 (해당 장만 펼침)


Block = Annotated[
    Union[
        TextBlock, BookCardsBlock, BookTableBlock, BookGroupsBlock, LevelLadderBlock, RoadmapBlock,
        CertKitBlock, BookDetailBlock, TocMatchBlock, ComparisonBlock, ClarifyBlock,
        NoticeBlock, FollowupsBlock, TocFullBlock,
    ],
    Field(discriminator="type"),
]
BlockAdapter: TypeAdapter = TypeAdapter(Block)


class ResponseEnvelope(BaseModel):
    schema_version: Literal["rf-1"] = SCHEMA_VERSION
    intent: str
    format: str
    blocks: Annotated[list[Block], Field(min_length=1, max_length=6)]
