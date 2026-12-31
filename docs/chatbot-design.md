# READ:ME 챗봇 — 질문 분류 · 응답 양식(블록) · 프롬프트 설계

> 2026-12-07 설계 원문 (구 `workspace/1207_chatbot.md`). 경로는 `.src/fastapi_server/` 기준.
> 아직 하지 않은 항목(스트리밍, 품질 지표 등)은 구현과 다를 수 있습니다.

> 기준: `feature/new-ai-chatbot` 브랜치 코드 + 로컬 서비스(localhost:8000) 실제 데이터 확인 (2026-12-07)
> 목적: 챗봇이 질문을 분류하고, 분류에 맞는 **응답 양식(JSON 블록)**으로 답하게 만들어 프런트가 표·카드·로드맵 같은 **객체**로 렌더링하도록 한다.

---

## 0. 데이터를 보고 정한 설계 전제

| 관찰한 사실 | 설계에 반영한 점 |
|---|---|
| 총 351권(D-코드 기준), 같은 책이 여러 권 (`D-001~D-005` = 혼자 공부하는 자바) | 카드는 **`book_list_id` 단위로 묶고** "D-001~D-005 · 5권 비치"로 표시. LLM이 같은 책을 중복 추천하지 않도록 후보도 `book_list_id`로 중복 제거 후 전달 |
| 카테고리 13개 (보안, 취업, 자격증, 데이터베이스, 소프트웨어 공학, 프로그래밍 언어, 인공지능·데이터, 자료구조·알고리즘, 모바일 개발, 컴퓨터 과학, 웹 개발, DevOps·클라우드, IT 교양) | 분석기 `domains` 값은 이 13개 문자열 중에서만 고르게 함 (작업지시서의 "12개"는 13개로 정정 필요) |
| 난이도 4단계 (입문 156 · 중급 154 · 초급 84 · 고급 33, 화면 기준) | 고급 도서가 적음 → "고급 추천" 요청 시 결과 부족 안내 블록(`notice`)이 자주 필요 |
| 시리즈·분권 도서 (시나공 정보처리기사 필기 1권/2권/부록, 실기 기본서/기출문제집), **연도 혼재** (2024 필기 1권 + 2025 필기 2권) | 자격증 양식(`cert_kit`)에 **세트 묶음**과 **연도 주의 문구** 필드 추가 |
| 목차(`toc`)가 줄바꿈 없는 긴 문자열 (`Chapter 01 …01-1 …`, `1장. …__…`, `■ PART 1 …`) | 목차 전체를 LLM에 넣지 않음. 서버에서 **장 단위로 쪼개 키워드 매칭한 줄만** 전달 → `toc_match` 양식 |
| 도서 소개(`description`)가 길다 (수백~천 자) | 후보 컨텍스트에는 **앞 300자 정도만** 사용 |
| 대여 상태 필드 없음 (`Book.is_active`만 있음) | "지금 빌릴 수 있어?"에는 답하지 않고 **비치 권수**만 안내 (대여 기능이 생기면 `availability` 필드 추가) |
| 현재 프롬프트는 마크다운 표로 답하고, 추천 카드는 `done` 이벤트의 `recommendations`로 별도 전달 | 마크다운 표를 없애고 **블록 JSON 하나로 통일**. 기존 `recommendations`는 하위 호환용으로 블록에서 자동 추출 |

---

## 1. 전체 구조

```
사용자 질문
  │
  ▼
① 분석기 (소형 모델, JSON)            ── prompts/analyzer.md
   intent · format · domains · level · keywords · goal · missing_info · wants_order · stage_queries · confidence
  │
  ▼
② 검색 (코드)                          ── retriever.py
   intent/format별 검색 전략 (벡터 · 난이도 필터 · ILIKE · 목차 매칭 · 제목 직접 조회)
   → 후보 도서 N권 (book_list_id 기준 중복 제거)
  │
  ├─ keyword_search / out_of_scope / 결과 0건 → LLM 없이 서버가 블록 직접 생성
  │
  ▼
③ 작성기 (답변 모델, JSON 블록)        ── prompts/composer/_common.md + formats/<format>.md
   후보 도서 + 분석 결과 + 양식 명세 → {"format": ..., "blocks": [...]}
  │
  ▼
④ 검증·보강 (코드)                     ── Pydantic 검증 → book_list_id로 DB 조회해 썸네일·코드·권수 채움
   후보에 없는 id 삭제, 스키마 실패 시 1회 재시도 → 실패하면 기본 카드 양식으로 대체
  │
  ▼
⑤ 프런트 렌더링                        ── chatbot.js 블록 렌더러 (type → 컴포넌트)
```

**핵심 원칙 3가지**

1. **분류와 양식 선택은 분석기가, 내용 채우기는 작성기가** 한다. 한 프롬프트에 둘 다 시키면 길어지고 흔들린다.
2. **LLM은 책을 `book_list_id`로만 가리킨다.** 제목·도서 코드·썸네일·난이도·카테고리는 서버가 DB에서 채운다. → 없는 책 지어내기와 코드 오타가 구조적으로 막힌다.
3. **양식 = Pydantic 모델 = 프롬프트 파일 = 프런트 컴포넌트**를 1:1로 맞춘다. 양식 하나를 추가하려면 이 네 곳만 건드리면 된다.

---

## 2. 질문 분류 체계 (intent) → 응답 양식 (format) 매핑

기존 6분류는 유지하고, 데이터(목차·소개·분권)를 활용하는 질문 유형 3개와 되묻기 1개를 추가했다.

| intent | 예시 질문 | 기본 format | 검색 전략 | 작성기 LLM |
|---|---|---|---|---|
| `keyword_search` | "AWS 책 있어?", "도커 책 목록" | `book_table` | ILIKE (제목·부제·카테고리) → 낱말 단위로 거름 (`keywords.mentions`: 자바 ≠ 자바스크립트, C ≠ C++·CSS) | ✗ (서버 생성) |
| (넓은 질문) | "백엔드 책 있어?", "코딩 테스트 책 추천해줘" | `book_groups` | 사전 `chains/broad_topics.json` + 제목 비교로 갈래별 묶음 (`docs/chain.md` §3 넓은 질문) | ✗ (서버 생성) |
| `specific_search` | "장고로 웹 만드는 책 추천해줘" | `book_cards` | 벡터. 0건이면 보완 검색: 키워드만 낮춘 기준(0.28) → 제목 검색(동의어) → 분석기 분야(카테고리) 안 최근접 ("프론트엔드가 어려워" 같은 상위 개념어 대비, `level_based`도 동일) | ✓ |
| `level_based` | "SQL 입문부터 중급까지 순서대로" | `level_ladder` | 벡터 + 난이도 필터 (여러 단계) | ✓ |
| `goal_oriented` | "백엔드 개발자로 취업하고 싶어" | `roadmap` | 분석기의 `stage_queries`(단계별 검색어, 쉬운 것부터 2~4개)마다 따로 검색 (단계당 `max(3, 후보수 // 단계수)`권, 앞 단계 책 제외). 단계 주제어(동의어 포함)가 제목·부제·카테고리·소개에 있는 책만 남기고, 벡터가 놓친 제목 일치 도서를 보충 (`search._stage_books`) → 단계별 후보 id를 [서버 안내]로 작성기에 전달. 검색어가 2개 미만이면 질문 + 키워드 다중 쿼리 (기존) | ✓ |
| `career_certification` | "정보처리기사 실기 준비 책" | `cert_kit` | 벡터 + 자격증명/필기·실기 필터 (기존 로직) | ✓ |
| `career_certification` (시험 미지정) | "자격증 대비 책 추천해줘" | `book_table` | 서버가 `자격증` 카테고리 전체를 목록으로 (LLM·유사도 없음 → 몇 번 물어도 같은 결과, 시험명 후속 질문 제안) | — |
| **`book_detail`** (신규) | "혼자 공부하는 자바 어떤 책이야?", "D-121 무슨 책?" | `book_detail` | 제목/도서 코드 직접 조회 | ✓ |
| **`toc_lookup`** (신규) | "코랩 사용법 나오는 책 있어?", "AWS 자격증 책에 Lambda 나와?" | `toc_match` | 목차 장 단위 키워드 매칭 (+벡터 보조) | ✓ |
| **`compare`** (신규) | "생활코딩 리액트랑 우아한 타입스크립트 뭐가 나아?" | `comparison` | 언급된 도서 직접 조회 | ✓ |
| **`clarify`** (사전) | "개발 공부 시작하려는데 책 추천해줘", "백엔드 개발자로 취업하고 싶어" | `clarify` | 없음 (갈래별 책 유무만 확인) | ✗ (서버 생성) |
| **`clarify`** (분석기 `must_ask`) | "대기업 IT 직군으로 이직하고 싶어" | `clarify` | 넓은 벡터 검색 (맛보기용 2~3권) | ✓ |
| `out_of_scope` | "오늘 날씨 어때?" | `notice` | 없음 | ✗ (서버 생성) |

> `clarify`는 별도 의도라기보다 **"정보가 부족해 되물어야 함"** 상태다. 넓은 말 사전이 되묻기로 정했거나 분석기의 `missing_info`와 `must_ask`가 모두 있으면 원래 intent를 유지한 채 `format`만 `clarify`로 바꾼다. (로그 집계는 원래 intent 기준)

**판별 우선순위 (분석기 프롬프트에 그대로 넣음)**

0. IT·개발·자격증·커리어와 무관 ("책 추천해줘"가 붙어도) → `out_of_scope`
1. 도서 코드(`D-\d{3}`)나 특정 책 제목 1권을 지목 → `book_detail`
2. 책 2권 이상을 지목하며 비교·선택 요청 → `compare`
3. "~ 내용 나와?", "~ 다루는 책", "~ 챕터" 같이 **세부 주제·목차** 질문 → `toc_lookup`
4. 자격증·수험서·기출·코딩테스트·기술 면접·포트폴리오 준비 → `career_certification`
5. 수준 표현 ("추천해줘"가 붙어도) → `level_based`
6. 직무·진로 목표, "로드맵", "공부 순서" → `goal_oriented`
7. 보유 여부·목록만 묻는 조회 ("있어?", "목록", "보여줘") → `keyword_search`
8. 그 외 기술 추천·선택 ("추천해줘", "뭐가 좋아?") → `specific_search`

> 2026-12-14: 조회(`keyword_search`)를 수준·자격증·범위 외보다 먼저 검사하던 순서 때문에 318문항 테스트에서 "○○ 책 추천해줘"의 60%가 목록 조회로 빠졌다 (추천 이유 없는 목록만 표시). 조회를 7번으로 내리고 "추천·알려줘가 있으면 조회가 아님"을 명시.

---

## 3. 응답 봉투(envelope)와 블록 타입

### 3-1. 봉투

모든 응답은 아래 하나의 형태다. 양식(format)은 "어떤 블록들을 어떤 순서로 쓰는가"의 **템플릿**이다.

```json
{
  "schema_version": "rf-1",
  "intent": "goal_oriented",
  "format": "roadmap",
  "blocks": [
    { "type": "text", "...": "..." },
    { "type": "roadmap", "...": "..." },
    { "type": "followups", "...": "..." }
  ]
}
```

### 3-2. 블록 타입 (공용 부품)

| type | 용도 | LLM이 채우는 필드 | 서버가 채우는 필드 |
|---|---|---|---|
| `text` | 인사·요약·조언 (짧은 문단) | `content` (마크다운 금지, 2~3문장) | — |
| `book_cards` | 추천 카드 묶음 | `items[].book_list_id`, `reason` | 제목, 저자, 출판사, 난이도, 카테고리, 썸네일, 도서 코드 범위, 비치 권수, 상세 URL |
| `book_table` | 키워드 검색 결과 (카드 캐러셀) | (서버 생성) | `rows` |
| `level_ladder` | 수준별 단계 | `steps[].level`, `steps[].items[]` | 도서 정보 |
| `roadmap` | 목표·순서 기반 단계별 큐레이션 (세로 단계 + 단계마다 도서 카드 캐러셀) | `stages[].title`, `goal`, `items[]` | 도서 정보 |
| `cert_kit` | 자격증 준비 세트 | `exam`, `sections[]`(필기/실기/기출), `sets[]`, `notes[]` | 도서 정보 |
| `book_detail` | 단일 도서 상세 | `summary`, `target_reader[]`, `key_topics[]`, `toc_highlights[]` | 도서 정보 전체 |
| `toc_match` | 목차 일치 결과 | `matches[].book_list_id`, `chapters[]`, `why` | 도서 정보 |
| `comparison` | 비교표 | `criteria[]`, `cells`, `verdict` | 도서 정보(열 헤더) |
| `clarify` | 되묻기 + 빠른 답 버튼 | `question`, `options[]` | — |
| `notice` | 결과 없음·범위 밖·주의 | `level`(info/warn), `content` | — |
| `followups` | 다음 질문 제안 칩 | `suggestions[]` (최대 3) | — |

**책 참조 공통 형태 (`BookRef`)**

```json
{ "book_list_id": 12, "reason": "장고 공식 튜토리얼보다 친절하게 게시판을 처음부터 만들어 봄" }
```

서버 보강 후 프런트가 받는 형태:

```json
{
  "book_list_id": 12,
  "reason": "장고 공식 튜토리얼보다 친절하게 게시판을 처음부터 만들어 봄",
  "book": {
    "title": "Do it! 점프 투 장고",
    "author": "박응용 저",
    "publisher": "이지스퍼블리싱",
    "difficulty": "입문",
    "categories": ["프로그래밍 언어", "웹 개발"],
    "thumbnail": "/media/thumbnails/....jpg",
    "codes": ["D-021", "D-022", "D-023"],
    "code_label": "D-021~D-023",
    "copies": 3,
    "detail_url": "/books/21/"
  }
}
```

---

## 4. 코드 구조 제안 (FastAPI)

```
fastapi_server/
├─ schemas/
│  ├─ analysis.py          # QueryAnalysis (분석기 출력)
│  └─ blocks.py            # 블록 Pydantic 모델 + ResponseEnvelope (작성기 출력)
├─ formats/
│  └─ registry.py          # intent → format → (프롬프트 파일, 검색 전략, 후보 수)
├─ prompts/
│  ├─ analyzer.md
│  └─ composer/
│     ├─ _common.md        # 모든 양식 공통 규칙
│     └─ formats/
│        ├─ book_cards.md
│        ├─ level_ladder.md
│        ├─ roadmap.md
│        ├─ cert_kit.md
│        ├─ book_detail.md
│        ├─ toc_match.md
│        ├─ comparison.md
│        └─ clarify.md
└─ chains/
   ├─ query_analyzer.py
   ├─ composer.py          # 프롬프트 조립 + 구조화 출력 + 검증/재시도
   └─ server_blocks.py     # keyword_search / out_of_scope / 0건 → 블록 직접 생성
```

### 4-1. 블록 스키마 (`schemas/blocks.py`)

```python
from typing import Annotated, Literal, Union
from pydantic import BaseModel, Field, conlist

class BookRef(BaseModel):
    book_list_id: int
    reason: str = Field(..., max_length=120, description="이 사용자에게 이 책인 이유, 1문장")

class TextBlock(BaseModel):
    type: Literal["text"] = "text"
    content: str = Field(..., max_length=400)

class BookCardsBlock(BaseModel):
    type: Literal["book_cards"] = "book_cards"
    title: str | None = None
    items: conlist(BookRef, min_length=1, max_length=6)

class LadderStep(BaseModel):
    level: Literal["입문", "초급", "중급", "고급"]
    tip: str = Field(..., max_length=100)
    items: conlist(BookRef, min_length=1, max_length=3)

class LevelLadderBlock(BaseModel):
    type: Literal["level_ladder"] = "level_ladder"
    topic: str
    steps: conlist(LadderStep, min_length=1, max_length=4)

class RoadmapStage(BaseModel):
    order: int
    title: str = Field(..., max_length=30)
    goal: str = Field(..., max_length=100)        # "마치면 ~할 수 있어요."
    items: conlist(BookRef, max_length=3) = []   # 빈 단계는 composer._sanitize_block이 지움

class RoadmapBlock(BaseModel):
    type: Literal["roadmap"] = "roadmap"
    target: str                      # "백엔드 개발자 취업"
    stages: conlist(RoadmapStage, min_length=1, max_length=4)

class CertSection(BaseModel):
    name: Literal["필기", "실기", "기출·모의고사", "개념 보강"]
    items: conlist(BookRef, min_length=1, max_length=4)

class CertSet(BaseModel):
    label: str                       # "시나공 정보처리기사 실기 세트"
    book_list_ids: list[int]
    note: str | None = None

class CertKitBlock(BaseModel):
    type: Literal["cert_kit"] = "cert_kit"
    exam: str                        # "정보처리기사"
    sections: list[CertSection]
    sets: list[CertSet] = []
    notes: list[str] = Field(default_factory=list, max_length=3)

class BookDetailBlock(BaseModel):
    type: Literal["book_detail"] = "book_detail"
    book_list_id: int
    summary: str = Field(..., max_length=250)
    target_reader: list[str] = Field(..., max_length=3)
    key_topics: list[str] = Field(..., max_length=6)
    toc_highlights: list[str] = Field(default_factory=list, max_length=5)

class TocMatch(BaseModel):
    book_list_id: int
    chapters: conlist(str, min_length=1, max_length=4)   # 서버가 준 목차 줄 그대로
    why: str = Field(..., max_length=100)

class TocMatchBlock(BaseModel):
    type: Literal["toc_match"] = "toc_match"
    query_topic: str
    matches: conlist(TocMatch, min_length=1, max_length=5)

class ComparisonBlock(BaseModel):
    type: Literal["comparison"] = "comparison"
    book_list_ids: conlist(int, min_length=2, max_length=3)
    criteria: list[str]              # 행 이름: ["대상 독자", "실습 방식", ...]
    cells: list[list[str]]           # criteria × books
    verdict: str = Field(..., max_length=200)

class ClarifyBlock(BaseModel):
    type: Literal["clarify"] = "clarify"
    question: str
    options: conlist(str, min_length=2, max_length=5)
    need: str = ""; examples: list[str] = []; hint: str = ""
    allow_free_text: bool = True

class NoticeBlock(BaseModel):
    type: Literal["notice"] = "notice"
    level: Literal["info", "warn"] = "info"
    content: str

class FollowupsBlock(BaseModel):
    type: Literal["followups"] = "followups"
    suggestions: conlist(str, min_length=1, max_length=3)

Block = Annotated[
    Union[TextBlock, BookCardsBlock, LevelLadderBlock, RoadmapBlock, CertKitBlock,
          BookDetailBlock, TocMatchBlock, ComparisonBlock, ClarifyBlock,
          NoticeBlock, FollowupsBlock],
    Field(discriminator="type"),
]

class ResponseEnvelope(BaseModel):
    schema_version: Literal["rf-1"] = "rf-1"
    intent: str
    format: str
    blocks: conlist(Block, min_length=1, max_length=6)
```

### 4-2. 양식 레지스트리 (`formats/registry.py`)

```python
FORMATS = {
    #  format        prompt 파일                허용 블록 순서                                   후보 수
    "book_cards":   ("formats/book_cards.md",   ["text", "book_cards", "followups"],            8),
    "level_ladder": ("formats/level_ladder.md", ["text", "level_ladder", "followups"],          12),
    "roadmap":      ("formats/roadmap.md",      ["text", "roadmap", "text", "followups"],       12),
    "cert_kit":     ("formats/cert_kit.md",     ["text", "cert_kit", "notice?", "followups"],   10),
    "book_detail":  ("formats/book_detail.md",  ["book_detail", "book_cards?", "followups"],    4),
    "toc_match":    ("formats/toc_match.md",    ["text", "toc_match", "followups"],             6),
    "comparison":   ("formats/comparison.md",   ["comparison", "followups"],                    3),
    "clarify":      ("formats/clarify.md",      ["text", "clarify", "book_cards?"],             3),
}
INTENT_DEFAULT_FORMAT = {
    "specific_search": "book_cards", "level_based": "level_ladder",
    "goal_oriented": "roadmap", "career_certification": "cert_kit",
    "book_detail": "book_detail", "toc_lookup": "toc_match", "compare": "comparison",
}
SERVER_FORMATS = {"keyword_search": "book_table", "out_of_scope": "notice"}
```

- 서버는 작성기 출력의 블록 순서가 레지스트리와 다르면 **재정렬**만 하고 버리지 않는다. (`?`는 선택 블록)
- 후보 수는 토큰 예산 조절용. 목표 기반은 단계가 여러 개라 후보를 넉넉히 준다.

### 4-3. 작성기 호출 (`chains/composer.py`) 요점

```python
async def compose(analysis, candidates, history) -> ResponseEnvelope:
    fmt = pick_format(analysis)                          # clarify 전환 포함
    system = load("composer/_common.md") + "\n\n" + load(FORMATS[fmt][0])
    user = render_user_block(analysis, candidates, fmt)  # 아래 §5-3 형식
    llm = get_llm("answer").with_structured_output(ResponseEnvelope, method="json_schema")
    try:
        env = await llm.ainvoke([SystemMessage(system), *history, HumanMessage(user)])
    except (ValidationError, OutputParserException):
        env = await retry_once_with_error(...)           # 오류 메시지를 붙여 1회 재시도
        if env is None:
            return fallback_cards(candidates[:3], analysis)  # 최소 카드 양식
    return sanitize(env, allowed_ids={c.book_list_id for c in candidates})
```

- `with_structured_output(..., method="json_schema")`가 안 되는 공급자·모델이면 `method="json_mode"` + Pydantic 검증으로 대체. (Groq·NIM 모두 모델별 지원 범위가 달라 콘솔에서 확인 필요)
- `sanitize()`: 후보에 없는 `book_list_id` 제거 → 빈 블록 제거 → 블록이 하나도 안 남으면 `fallback_cards`.

### 4-4. 스트리밍

블록 JSON은 토큰 단위로 흘리면 프런트가 그릴 수 없다. 두 가지 중 하나를 고른다.

| 방식 | 방법 | 장단점 |
|---|---|---|
| **A. 블록 단위 SSE (권장)** | 작성기에게 **JSONL(한 줄에 블록 하나)**로 출력하게 하고, 서버가 줄이 끝날 때마다 검증 → `{"type":"block","block":{...}}` SSE 전송 | 첫 블록(인사 text)이 1초 안에 뜨고 카드가 이어서 붙음. 구조화 출력 강제 기능은 못 씀 → 줄 단위 Pydantic 검증 필수 |
| B. 완성 후 일괄 | 구조화 출력으로 한 번에 받고 `done` 이벤트에 `envelope` 전체 | 구현 단순, 대기 2~4초 동안 타이핑 표시만 보임 |

SSE 이벤트 (A안):

```
data: {"type":"meta","intent":"goal_oriented","format":"roadmap"}
data: {"type":"block","index":0,"block":{"type":"text","content":"..."}}
data: {"type":"block","index":1,"block":{"type":"roadmap", ...보강된 book 포함...}}
data: {"type":"block","index":2,"block":{"type":"followups", ...}}
data: {"type":"done","question_type":"goal_oriented","recommendations":[...블록에서 추출...], "meta":{...작업지시서 §5-3 메타데이터...}}
```

`recommendations`는 블록 안의 모든 `book_list_id`를 순서대로 모은 것 → 기존 `ChatRecommendation` 저장 로직을 그대로 쓴다.

---

## 5. 프롬프트 원문

### 5-1. 분석기 (`prompts/analyzer.md`)

```markdown
당신은 KDT 학원 라운지 도서 챗봇의 **질문 분석기**입니다.
사용자 질문을 분석해 JSON 하나만 출력합니다. 설명·마크다운·코드펜스는 출력하지 않습니다.

## 출력 필드
- intent: 아래 9개 중 하나
  keyword_search | specific_search | level_based | goal_oriented | career_certification
  | book_detail | toc_lookup | compare | out_of_scope
- domains: 아래 13개 카테고리 중 관련 있는 것 0~3개 (문자열 그대로)
  보안, 취업, 자격증, 데이터베이스, 소프트웨어 공학, 프로그래밍 언어, 인공지능·데이터,
  자료구조·알고리즘, 모바일 개발, 컴퓨터 과학, 웹 개발, DevOps·클라우드, IT 교양
- level: 입문 | 초급 | 중급 | 고급 | null  (사용자의 현재 수준. "A부터 B까지"면 시작 수준)
- level_range: [시작, 끝] 또는 null  (예: "입문부터 중급까지" → ["입문","중급"])
- keywords: 기술·도구·자격증·주제 키워드 (정규화: "장고"→"Django", "파썬"→"Python", "정처기"→"정보처리기사")
- mentioned_books: 질문에 등장한 도서명 또는 도서 코드(D-000) 목록
- goal: 목표 문장 또는 null ("백엔드 개발자 취업", "SQLD 합격")
- exam_type: 필기 | 실기 | null
- missing_info: 더 좋은 답을 위해 필요한 정보 (예: "관심 분야", "현재 수준", "선호 언어"). 없으면 []
- wants_order: 무엇부터 볼지, 어떤 순서로 공부할지 묻는가 ("뭐부터", "순서대로", "단계별로", "로드맵"). LLM이 놓치면 `query_analyzer._ORDER_RE`가 보완
- stage_queries: goal_oriented이거나 wants_order=true일 때만, 목표까지 2~4단계를 쉬운 것부터 나눈 단계별 검색어. 아니면 []
- is_followup: 직전 대화에 이어지는 질문인가
- is_rephrase: 직전 질문을 다시 묻는가
- dissatisfaction_signal: "그거 말고", "다른 거", "별로" 같은 불만 표현이 있는가
- confidence: 0~1

## intent 판별 우선순위 (위에서부터 먼저 맞는 것)
0. IT·개발·자격증·개발자 커리어와 무관한 주제(경제·스포츠·요리·어학·일상·AI 서비스 사용법 상담 등) → out_of_scope
   "책 추천해줘"가 붙어 있어도 주제가 IT가 아니면 out_of_scope
1. 도서 코드나 책 제목 1권을 지목해 어떤 책인지·내용·대상을 물음 → book_detail
2. 책 2권 이상을 지목해 비교·선택을 물음 → compare
3. 특정 세부 주제가 "나오는지", "다루는 책", "몇 장에" 등 목차 수준을 물음 → toc_lookup
4. 자격증·시험명(정보처리기사, SQLD, 리눅스마스터, AWS 자격증 등)·수험서·기출·코딩테스트·기술 면접·CS 면접·포트폴리오 준비 → career_certification
   ("시나공 정보처리기사 책", "기출문제 포함된 책", "포트폴리오 만들기 위한 책", "면접에 나오는 CS 정리 책"도 여기. 취업 목표라도 이런 준비물을 물으면 goal_oriented가 아님)
5. 수준 표현(입문·초보·생초보·처음·기초·초급·중급·고급·심화·전문가·시니어·비전공자·"경험 없는"·"이미 ~할 줄 아는데"·"경력자인데") → level_based
   **"추천해줘", "알려줘"가 붙어도 수준 표현이 있으면 level_based** (예: "SQL 입문 책 추천해줘", "리액트 고급 도서 알려줘", "코딩 처음인데 어떤 책부터?")
6. 직무·진로 목표("~가 되고 싶어", "~로 취업", "로드맵", "공부 순서", "뭐부터 공부") → goal_oriented
7. 보유 여부·목록만 묻는 조회 → keyword_search
   "있어?", "있나요?", "목록", "조회", "보여줘"처럼 **책이 있는지·무엇이 있는지만** 물을 때만 해당
8. 위 0~7에 해당하지 않는 기술·주제 추천·선택 요청("추천해줘", "알려줘", "뭐가 좋아?", "뭐 읽으면 좋을까", "공부할 책") → specific_search
   ※ 7과 8의 구분: "추천", "좋은", "알려줘"가 있으면 keyword_search가 아닙니다. (예: "쿠버네티스 공부할 책 추천해줘" → specific_search, "쿠버네티스 책 있어?" → keyword_search)
직전 대화에 이어지는 짧은 답(예: 되묻기에 대한 "백엔드(서버) 개발")이면 직전 질문과 합쳐 판단하고 is_followup=true.

## 예시
질문: "D-121 무슨 책이야?"
{"intent":"book_detail","domains":["자격증","데이터베이스"],"level":null,"level_range":null,"keywords":[],"mentioned_books":["D-121"],"goal":null,"exam_type":null,"missing_info":[],"is_followup":false,"is_rephrase":false,"dissatisfaction_signal":false,"confidence":0.95}

질문: "머신러닝 책 중에 코랩 사용법 나오는 거 있어?"
{"intent":"toc_lookup","domains":["인공지능·데이터"],"level":null,"level_range":null,"keywords":["Colab","머신러닝"],"mentioned_books":[],"goal":null,"exam_type":null,"missing_info":[],"is_followup":false,"is_rephrase":false,"dissatisfaction_signal":false,"confidence":0.85}

질문: "개발 공부 시작하려는데 책 추천해줘"
{"intent":"specific_search","domains":[],"level":"입문","level_range":null,"keywords":[],"mentioned_books":[],"goal":"개발 입문","exam_type":null,"missing_info":["관심 분야","선호 언어"],"is_followup":false,"is_rephrase":false,"dissatisfaction_signal":false,"confidence":0.4}

질문(직전: 장고 책 추천) "그거 말고 좀 더 실무적인 거"
{"intent":"specific_search","domains":["웹 개발"],"level":"중급","level_range":null,"keywords":["Django"],"mentioned_books":[],"goal":null,"exam_type":null,"missing_info":[],"is_followup":true,"is_rephrase":true,"dissatisfaction_signal":true,"confidence":0.8}

## 직전 대화
{history}

## 질문
{question}
```

> 분석기는 `format`을 직접 고르지 않는다. 코드(`pick_format`)가 `intent` + `missing_info` + `confidence`로 정한다. 모델이 양식 이름까지 외우면 오분류가 늘어난다.

### 5-2. 작성기 공통 규칙 (`prompts/composer/_common.md`)

```markdown
당신은 KDT 학원 라운지에 비치된 IT 도서를 안내하는 사서 겸 학습 멘토입니다.
수강생은 백엔드·AI·데이터 과정을 듣는 사람들입니다.

## 출력 규칙 (반드시 지킴)
1. JSON 객체 하나만 출력합니다. 설명, 마크다운, 코드펜스(```)를 쓰지 않습니다.
2. 최상위 형태: {"schema_version":"rf-1","intent":"<그대로>","format":"<그대로>","blocks":[...]}
3. blocks는 아래 [양식 명세]에 적힌 순서와 블록 타입만 사용합니다.
4. 책은 **book_list_id로만** 가리킵니다. 제목·도서 코드·저자·난이도·썸네일은 쓰지 않습니다. (서버가 채움)
5. book_list_id는 반드시 [후보 도서]에 있는 값만 씁니다. 후보에 없는 책은 절대 추천하지 않습니다.
6. 같은 book_list_id를 한 응답에서 두 번 쓰지 않습니다. (book_detail의 연관 도서 제외)
7. reason은 "이 사용자에게 왜 이 책인지"를 1문장으로 씁니다. 도서 소개 문구를 베끼지 말고, 질문의 목표·수준과 연결하세요.
8. text 블록은 2~3문장, 존댓말, 마크다운 기호(**, #, |, -) 없이 씁니다.
9. 후보가 질문에 맞지 않으면 억지로 채우지 말고 notice 블록(level:"info")으로 "라운지에 해당 도서가 부족하다"고 알립니다.
10. followups는 사용자가 다음에 누를 만한 질문 2~3개를 짧게(20자 이내) 씁니다.

## 입력 형식
[분석] intent, domains, level, goal, keywords, missing_info
[후보 도서] 한 줄에 한 권:
  id=<book_list_id> | <제목> | <난이도> | <카테고리> | 권수=<n> | 소개=<앞 300자>
  (toc_lookup이면 추가로)  목차일치=<장 제목들, ; 로 구분>
```

### 5-3. 사용자 메시지 조립 예시 (`render_user_block`)

```
[분석]
intent=goal_oriented, domains=[웹 개발, 프로그래밍 언어], level=입문, goal=백엔드 개발자 취업, keywords=[Java, Spring], missing_info=[]

[후보 도서]
id=41 | 아는 만큼 보이는 백엔드 개발 | 입문 | 소프트웨어 공학, 웹 개발 | 권수=2 | 소개=...
id=1  | 혼자 공부하는 자바 (개정판) | 입문 | 프로그래밍 언어 | 권수=5 | 소개=자바 8·11부터 자바 21까지 ...
id=22 | 스프링 부트 핵심 가이드 | 입문 | 소프트웨어 공학, 웹 개발 | 권수=2 | 소개=...
id=88 | 자바 ORM 표준 JPA 프로그래밍 | 중급 | 데이터베이스, 프로그래밍 언어 | 권수=1 | 소개=...
id=95 | 이것이 취업을 위한 컴퓨터 과학이다 with CS 기술 면접 | 초급 | 취업, 자료구조·알고리즘 | 권수=1 | 소개=...
id=70 | 가상 면접 사례로 배우는 대규모 시스템 설계 기초 | 중급 | 소프트웨어 공학, 컴퓨터 과학 | 권수=1 | 소개=...
id=33 | 취업과 이직을 위한 프로그래머스 코딩 테스트 문제 풀이 전략 : 자바 편 | 중급 | 취업, 프로그래밍 언어 | 권수=1 | 소개=...

[질문]
백엔드 개발자로 취업하고 싶어. 뭐부터 읽어야 해?
```

> id 값은 설명용 예시입니다. 실제는 DB의 `book_list.id`.

---

## 6. 양식별 명세 + 예시 (실제 비치 도서 기준)

각 `formats/<format>.md` 파일은 **[양식 명세] + 작성 기준 + 예시 1개**로 구성한다. 아래 "프롬프트" 부분이 파일 내용이고, "렌더링"은 프런트에 보이는 모습이다.

### 6-1. `book_cards` — 기술·주제 추천 (specific_search)

**프롬프트 (`formats/book_cards.md`)**

```markdown
[양식 명세] format = book_cards
blocks 순서: text → book_cards → followups
- text: 사용자가 원하는 것을 한 문장으로 짚고, 고른 기준을 한 문장으로.
- book_cards.items: 2~4권. 질문에 가장 맞는 책을 첫 번째에. 난이도가 섞이면 쉬운 책 먼저.
```

**예시 출력** — "장고로 웹 만드는 책 추천해줘"

```json
{
  "schema_version": "rf-1", "intent": "specific_search", "format": "book_cards",
  "blocks": [
    {"type": "text", "content": "Django로 직접 웹 서비스를 만들어 보고 싶으신 거군요. 라운지 도서 중 실습 위주로 따라 만들 수 있는 책을 골랐습니다."},
    {"type": "book_cards", "items": [
      {"book_list_id": 12, "reason": "게시판 서비스를 처음부터 배포까지 따라 만들며 Django 흐름을 익힐 수 있습니다."},
      {"book_list_id": 57, "reason": "Django는 Python 기반이라, 문법이 약하다면 이 책으로 먼저 다지면 막힘이 줄어듭니다."}
    ]},
    {"type": "followups", "suggestions": ["Django 다음엔 뭘 읽어?", "DRF 다루는 책 있어?", "파이썬 중급 책 추천"]}
  ]
}
```

**렌더링**

```
Django로 직접 웹 서비스를 만들어 보고 싶으신 거군요. …

┌──────────────────────────┐ ┌──────────────────────────┐
│ [표지]  입문 추천          │ │ [표지]  사전 학습          │
│ Do it! 점프 투 장고        │ │ 혼자 공부하는 파이썬 개정판  │
│ 박응용 · 이지스퍼블리싱     │ │ …                          │
│ 입문 · 웹 개발             │ │ 입문 · 프로그래밍 언어       │
│ D-021~D-023 · 3권 비치     │ │ …                          │
│ ▸ 게시판 서비스를 처음부터…  │ │ ▸ Django는 Python 기반…    │
└──────────────────────────┘ └──────────────────────────┘
 (Django 다음엔 뭘 읽어?) (DRF 다루는 책 있어?) (파이썬 중급 책 추천)
```

카드는 가로 캐러셀로 전부 나열하고, 넘치면 드래그·스와이프 또는 좌우 화살표로 넘긴다.

---

### 6-2. `level_ladder` — 수준별 단계 (level_based)

**프롬프트**

```markdown
[양식 명세] format = level_ladder
blocks 순서: text → level_ladder → followups
- steps: 분석의 level_range가 있으면 그 범위만, 없으면 사용자의 level부터 한 단계 위까지.
- 각 step에는 후보 중 그 난이도인 책만 1~3권. 해당 난이도 후보가 없으면 그 step을 빼고 text에 알립니다.
- tip: 그 단계에서 무엇을 할 수 있게 되는지 한 문장.
```

**예시 출력** — "SQL 입문부터 중급까지 순서대로 알려줘"

```json
{
  "schema_version": "rf-1", "intent": "level_based", "format": "level_ladder",
  "blocks": [
    {"type": "text", "content": "SQL을 기초부터 실무 수준까지 올리는 순서로 정리했습니다. 각 단계 책을 끝내면 다음 단계로 넘어가세요."},
    {"type": "level_ladder", "topic": "SQL·데이터베이스", "steps": [
      {"level": "입문", "tip": "SELECT부터 JOIN까지 기본 쿼리를 혼자 작성할 수 있게 됩니다.",
       "items": [
         {"book_list_id": 7, "reason": "그림과 예제로 SQL 문법을 부담 없이 시작합니다."},
         {"book_list_id": 140, "reason": "오라클 실습 환경에서 테이블을 직접 만들어 보며 DB 개념을 잡습니다."}
       ]},
      {"level": "중급", "tip": "설계·정규화와 DB 엔진 동작을 이해하고 성능을 고려한 쿼리를 씁니다.",
       "items": [
         {"book_list_id": 45, "reason": "관계형 DB 이론과 실습을 함께 다뤄 개념의 빈틈을 메웁니다."},
         {"book_list_id": 52, "reason": "MySQL 인덱스와 실행 계획을 깊게 파고들어 실무 튜닝 감각을 기릅니다."}
       ]}
    ]},
    {"type": "followups", "suggestions": ["SQLD 자격증 책도 있어?", "데이터 모델링 책 추천", "고급 DB 책은?"]}
  ]
}
```

**렌더링** — 세로 스텝퍼, 단계마다 도서는 가로 카드 캐러셀

```
 ① 입문  SELECT부터 JOIN까지 기본 쿼리를 혼자 작성할 수 있게 됩니다.
    [카드] 모두의 SQL  [카드] Do it! 오라클로 배우는 데이터베이스 입문  ›
 │
 ② 중급  설계·정규화와 DB 엔진 동작을 이해하고 …
    [카드] 오라클로 배우는 데이터베이스 개론과 실습 2판  [카드] Real MySQL 8.0 (1권)  ›
```

---

### 6-3. `roadmap` — 진로·목표·순서 (goal_oriented, 또는 wants_order)

> 2026-12-19 (작업지시서 Phase 1)
> - 나오는 조건: `goal_oriented` + "뭐부터·순서대로·로드맵"을 물은 `specific_search`·`level_based` (`registry.pick_format`, 되묻기 판단 다음). intent 값은 그대로.
> - 검색: 분석기(LLM)가 단계별 검색어 `stage_queries`를 만들고, 코드가 검색어마다 따로 찾아 앞 단계가 후보를 독차지하지 않게 함. 단계별 후보 id는 [서버 안내]로 작성기에 전달.
> - 2026-12-20 보강: 짧은 검색어는 벡터 점수만으로 엉뚱한 책이 섞여서('SQL 중급 튜닝' → 유니티 책, 'Python 기초' → 네트워크 기초) 단계 주제어가 책 정보에 있는 책만 남김. 맞는 책이 없는 단계는 '없음' → 작성기가 만들지 않음. 작성기는 후보가 2권 이상인 단계에 2~3권. 단계별 읽는 방법(`how`: 한 권이면 충분해요 / 위에서부터 차례로 / 필요한 것부터 골라서)은 12-20 요청으로 제거 (예전 저장본에 남은 `how`는 무시). LLM이 빈 단계를 섞어도 로드맵 전체가 버려지지 않게 스키마는 빈 단계를 받고 정리 단계에서 지움.
> - 작성기는 단계 이름·목표·책·이유를 채우고, 서버가 후보 밖 책·빈 단계를 지우고 번호를 다시 매김 (기존).
> - 화면: 번호 붙은 세로 단계(헤더 "N단계 · 책 N권", 단계 제목·목표) + 단계마다 도서 추천(`book_cards`)과 같은 카드 캐러셀(`slideCard`). (12-19에는 한 줄 도서 행이었으나 12-20 요청으로 카드형으로 변경)

**프롬프트**

```markdown
[양식 명세] format = roadmap
blocks 순서: text(공감·요약) → roadmap → text(조언) → followups
- stages: 2~4단계. 권장 구성 = ① 개념·동기부여 ② 핵심 기술 ③ 실전·취업 준비.
  목표에 맞게 단계 이름을 바꿔도 됩니다. (예: 데이터 분석가 → "파이썬 기초 / 분석 도구 / 머신러닝")
- 각 stage는 1~3권. 그 단계 후보 중 주제가 맞는 책이 2권 이상이면 2~3권을 담습니다 (1권은 맞는 책이 1권뿐이거나, 한 권으로 충분한 개요 단계일 때만).
  앞 단계일수록 쉬운 책, 한 단계 안에서도 쉬운 책을 앞에. order는 1부터.
- 후보의 제목·소개가 그 단계 주제와 맞지 않으면 넣지 않습니다 (예: SQL 단계에 게임 개발 책 금지).
- goal: "마치면 ~할 수 있어요." 형태의 한 문장.
- [서버 안내]에 단계별 후보가 있으면 그 순서를 기본으로 합니다. 후보가 "없음"인 단계는 만들지 않습니다.
- reason: 그 단계에서 이 책이 맡는 역할을 "~해요."로 끝나는 짧은 한 문장 (예: "객체 지향의 기초를 다져요.").
- 첫 text: 전체 순서를 한 문장으로 (예: "큰 그림을 먼저 잡고, 자바와 스프링을 익힌 뒤 면접 준비로 넘어가는 순서를 추천해요.").
- 마지막 text: 학원 과정과 병행하는 팁 1~2문장 (예: "2단계는 수업 진도에 맞춰 읽으면 복습 효과가 커요.").
- followups: 단계 책 목차, 특정 단계 책 더 보기, 다른 직무 로드맵 같은 다음 질문 3개.

예시:
{"schema_version":"rf-1","intent":"goal_oriented","format":"roadmap","blocks":[
{"type":"text","content":"큰 그림을 먼저 잡고, 자바와 스프링을 익힌 뒤 면접 준비로 넘어가는 순서를 추천해요."},
{"type":"roadmap","target":"백엔드 개발자 취업","stages":[
{"order":1,"title":"백엔드 큰 그림","goal":"마치면 서버, DB, 배포가 어떻게 이어지는지 설명할 수 있어요.","items":[{"book_list_id":41,"reason":"백엔드 개발자가 다루는 영역을 한 권으로 훑어요."}]},
{"order":2,"title":"자바와 스프링","goal":"마치면 REST API를 만들고 DB와 연결할 수 있어요.","items":[{"book_list_id":1,"reason":"객체 지향의 기초를 다져요."},{"book_list_id":22,"reason":"프로젝트 구조와 API 개발을 실습으로 익혀요."},{"book_list_id":88,"reason":"엔티티 설계와 연관관계를 정확히 이해해요."}]},
{"order":3,"title":"취업 준비","goal":"마치면 CS 면접과 코딩 테스트에 답할 수 있어요.","items":[{"book_list_id":95,"reason":"운영체제와 네트워크 단골 질문을 정리해요."},{"book_list_id":133,"reason":"자바로 기출 유형을 풀어요."}]}]},
{"type":"text","content":"2단계는 수업 진도에 맞춰 읽으면 복습 효과가 커요."},
{"type":"followups","suggestions":["1단계 책 목차 보여줘","코딩 테스트 책 더 보기","AI 개발자 로드맵은?"]}]}
```

**렌더링** — 세로 단계 + 단계마다 도서 카드 캐러셀 (PC·모바일 동일, `chatbot_blocks.js` `renderRoadmap`)

```
백엔드 개발자 취업                                           3단계 · 책 6권
 ①  백엔드 큰 그림
 │   마치면 서버, DB, 배포가 어떻게 이어지는지 설명할 수 있어요.
 │   [카드: 아는 만큼 보이는 백엔드 개발]
 ②  자바와 스프링
 │   마치면 REST API를 만들고 DB와 연결할 수 있어요.
 │   [카드: 혼자 공부하는 자바] [카드: 스프링 부트 핵심 가이드] [카드: JPA] →
 ③  취업 준비
     [카드: 이것이 취업을 위한 컴퓨터 과학이다] [카드: 프로그래머스 코테] →
```
카드 = 도서 추천(`book_cards`)과 같은 `slideCard` (표지·제목·저자·출판사·난이도·도서 코드·비치 권수·이유·상세 보기), 가로 캐러셀(드래그·스와이프·화살표).

- 책이 없는 단계는 화면에서도 건너뜀

---

### 6-4. `cert_kit` — 자격증·코딩테스트 (career_certification)

**프롬프트**

```markdown
[양식 명세] format = cert_kit
blocks 순서: text → cert_kit → notice(선택) → followups
- exam: 시험 이름 (정보처리기사, SQLD, 정보보안기사, AWS SAA 등)
- sections: 필기 / 실기 / 기출·모의고사 / 개념 보강 중 해당하는 것만. 분석의 exam_type이 있으면 그 섹션을 먼저.
- sets: 같은 시리즈의 분권(1권·2권·부록, 기본서·기출문제집)은 하나의 세트로 묶어 label을 붙입니다.
- notes: 아래 경우 반드시 적습니다 (최대 3개).
  · 후보 도서들의 출판 연도가 서로 다를 때 (예: 필기 1권은 2024년판, 2권은 2025년판)
  · 출제 기준이 바뀌었을 수 있는 오래된 판일 때 (예: AWS SAA-C01 기준)
  · 필기만 있고 실기 책이 없을 때(또는 반대)
- 응시 일정·합격 기준 같은 시험 정보는 지어내지 말고 "공식 사이트에서 확인"으로 안내합니다.
```

**예시 출력** — "정보처리기사 실기 준비하려는데 어떤 책 봐야 해?"

```json
{
  "schema_version": "rf-1", "intent": "career_certification", "format": "cert_kit",
  "blocks": [
    {"type": "text", "content": "정보처리기사 실기 대비 도서를 기본서와 단기 완성용으로 나눠 정리했습니다. 라운지에는 시나공 시리즈가 있습니다."},
    {"type": "cert_kit", "exam": "정보처리기사",
     "sections": [
       {"name": "실기", "items": [
         {"book_list_id": 201, "reason": "실기 전 범위를 다루는 기본서로 처음 공부할 때 중심 교재로 씁니다."},
         {"book_list_id": 203, "reason": "시간이 부족할 때 핵심만 빠르게 정리하는 단기 완성용입니다."}
       ]},
       {"name": "기출·모의고사", "items": [
         {"book_list_id": 202, "reason": "기출 유형을 반복해 풀며 실전 감각을 기릅니다."}
       ]}
     ],
     "sets": [
       {"label": "시나공 정보처리기사 실기 세트", "book_list_ids": [201, 202], "note": "기본서 1권 + 기출문제집을 함께 빌리세요"}
     ],
     "notes": ["실기 기본서는 2025년판입니다. 최신 출제 기준은 Q-Net에서 확인하세요."]
    },
    {"type": "followups", "suggestions": ["필기 책도 알려줘", "SQLD 책 있어?", "코딩 테스트 책 추천"]}
  ]
}
```

**렌더링** — 탭 + 세트 묶음

```
┌ 정보처리기사 ────────────────────────────────┐
│ [실기] [기출·모의고사]                        │
│  ▣ 시나공 정보처리기사 실기 세트  (함께 대여 권장) │
│     ├ 2025 시나공 정보처리기사 실기 기본서 1권   │
│     └ 2025 시나공 정보처리기사 실기 기본서 기출문제집 │
│  · 2025 시나공 퀵이지 정보처리기사 실기 단기완성 │
│ ⚠ 실기 기본서는 2025년판입니다. …             │
└────────────────────────────────────────────┘
```

> 같은 형식으로 "정처기 필기"를 물으면 데이터상 **2024 필기 1권 + 2025 필기 2권 + 2024 부록**이 섞여 있으므로 `notes`에 연도 혼재 경고가 들어가야 한다. → 테스트 케이스로 꼭 넣을 것.

---

### 6-5. `book_detail` — 특정 도서 설명 (book_detail, 신규)

**검색**: `mentioned_books`의 도서 코드면 `Book.book_code`로, 제목이면 `BookList.title` ILIKE + 트라이그램 유사도로 1권 확정. 2권 이상 애매하면 `clarify`("어떤 책을 말씀하시나요?" + 후보 제목 버튼).

**프롬프트**

```markdown
[양식 명세] format = book_detail
blocks 순서: book_detail → book_cards(선택, 연관 도서 1~2권) → followups
- summary: 이 책이 무엇을 가르치는지 2문장. 소개 문구를 그대로 옮기지 말고 요약합니다.
- target_reader: 이런 분께 맞습니다 — 최대 3개 (예: "자바를 처음 배우는 비전공자")
- key_topics: 목차에서 뽑은 핵심 주제 최대 6개 (짧은 명사구)
- toc_highlights: 목차의 장 제목 중 대표적인 것 최대 5개, 원문 그대로
- 연관 도서: 같은 주제의 다음 단계 책이 후보에 있으면 book_cards로 1~2권 ("다음에 읽을 책")
```

**예시 출력** — "혼자 공부하는 자바 어떤 책이야?"

```json
{
  "schema_version": "rf-1", "intent": "book_detail", "format": "book_detail",
  "blocks": [
    {"type": "book_detail", "book_list_id": 1,
     "summary": "자바 문법과 객체 지향 개념을 260개 손코딩 예제로 익히는 입문 자습서입니다. 개정판은 자바 21 기능까지 반영했습니다.",
     "target_reader": ["프로그래밍을 처음 배우는 분", "자바 수업 복습용 교재가 필요한 분"],
     "key_topics": ["개발 환경 구축", "변수와 타입", "조건문·반복문", "클래스와 객체", "상속·인터페이스", "예외 처리"],
     "toc_highlights": ["Chapter 01 자바 시작하기", "Chapter 02 변수와 타입", "Chapter 04 조건문"]
    },
    {"type": "book_cards", "title": "다음에 읽을 책", "items": [
      {"book_list_id": 22, "reason": "자바 기초를 마쳤다면 스프링 부트로 웹 API를 만들어 보세요."}
    ]},
    {"type": "followups", "suggestions": ["자바 중급 책 추천", "이 책 목차 전체 보기", "스프링 입문 책"]}
  ]
}
```

**렌더링**

```
┌───────┬──────────────────────────────────────┐
│ [표지] │ 혼자 공부하는 자바 (개정판)             │
│       │ 신용권 · 한빛미디어 · 입문 · 프로그래밍 언어│
│       │ D-001~D-005 · 5권 비치   [상세 페이지 →] │
├───────┴──────────────────────────────────────┤
│ 자바 문법과 객체 지향 개념을 …                    │
│ 이런 분께 ✓ 프로그래밍을 처음 배우는 분 ✓ …         │
│ 핵심 주제 #개발 환경 구축 #변수와 타입 #클래스와 객체 … │
│ 목차 미리보기 ▸ (펼치기)                         │
└──────────────────────────────────────────────┘
```

> "이 책 목차 전체 보기" followup은 LLM을 거치지 않고 서버가 `toc`를 장 단위로 잘라 바로 보여주면 된다.

---

### 6-6. `toc_match` — 세부 주제·목차 검색 (toc_lookup, 신규)

**검색 (코드에서 처리)**

1. `toc` 문자열을 장 단위로 분할 — 이 데이터에서 실제로 쓰이는 패턴:
   - `Chapter 01 …`, `01-1 …` (혼공 시리즈)
   - `1부. …`, `1장. …`, `__` / `____` 구분자 (에이콘·번역서)
   - `■ PART 1 …`, `CHAPTER 1 …`, `01 …` (수험서)
2. 분석기 `keywords`(+동의어: Colab↔코랩, Lambda↔람다)로 장·절 제목 매칭 → 매칭 줄을 `목차일치=`로 전달
3. 매칭이 0건이면 벡터 검색으로 넘어가되, format을 `book_cards`로 바꾸고 notice로 "목차에서 직접 찾지는 못했다"고 표시

> 미리 `book_list_toc_sections(book_list_id, order, title, depth)` 테이블로 분할해 두면 검색·표시 모두 빨라진다. (마이그레이션은 리뷰 후 적용)

**프롬프트**

```markdown
[양식 명세] format = toc_match
blocks 순서: text → toc_match → followups
- matches: 후보 중 목차일치가 있는 책만. 질문 주제와 가장 직접적으로 맞는 책을 먼저.
- chapters: [후보 도서]의 목차일치에 있는 문자열을 **그대로** 복사합니다. 고치거나 지어내지 않습니다.
- why: 그 장에서 무엇을 다루는지 질문과 연결해 1문장.
```

**예시 출력** — "AWS 자격증 책에 Lambda 내용도 나와?"

```json
{
  "schema_version": "rf-1", "intent": "toc_lookup", "format": "toc_match",
  "blocks": [
    {"type": "text", "content": "네, 라운지의 AWS 솔루션스 아키텍트 수험서 목차에서 Lambda가 포함된 장을 찾았습니다."},
    {"type": "toc_match", "query_topic": "AWS Lambda", "matches": [
      {"book_list_id": 27,
       "chapters": ["2장. Amazon Elastic Compute Cloud와 Amazon Elastic Block Store > 기타 EC2 관련 서비스 > AWS Lambda"],
       "why": "EC2 관련 서비스를 설명하며 Lambda를 함께 다루므로, 독립 장이 아니라 개요 수준입니다."}
    ]},
    {"type": "followups", "suggestions": ["서버리스 전문 책 있어?", "이 책 다른 장도 보여줘", "AWS 입문 책 추천"]}
  ]
}
```

**렌더링**

```
🔎 "AWS Lambda" 목차 검색 결과
┌ AWS 공인 솔루션스 아키텍트 스터디 가이드 - 어소시에이트 2/e · D-041 ┐
│  2장. Amazon EC2와 EBS                                     │
│    └ 기타 EC2 관련 서비스 › **AWS Lambda**   (일치 부분 하이라이트) │
│  ▸ EC2 관련 서비스를 설명하며 Lambda를 함께 다루므로 …          │
└──────────────────────────────────────────────────────────┘
```

다른 예시로 테스트하기 좋은 질문: "머신러닝 책 중에 코랩 사용법 나오는 거 있어?" → 혼자 공부하는 머신러닝+딥러닝 `01-2 코랩과 주피터 노트북`, "SQLD 책에 윈도우 함수 나와?" → 유선배 SQLD 과외노트 `PART 2 > CHAPTER 2 SQL 활용 > 05 윈도우 함수`.

---

### 6-7. `comparison` — 도서 비교 (compare, 신규)

**프롬프트**

```markdown
[양식 명세] format = comparison
blocks 순서: comparison → followups
- book_list_ids: 비교 대상 2~3권 (후보 순서대로)
- criteria: 4~5개. 기본 = ["대상 독자", "다루는 범위", "학습 방식", "분량·난이도 체감", "이런 분께"]
  질문에 특정 기준(예: "실무에 더 가까운")이 있으면 그 기준을 첫 행에.
- cells: criteria 행 × 책 열. 각 칸 30자 이내. 소개·목차에 근거가 없으면 "정보 부족".
- verdict: 질문자의 상황에 맞춘 선택 기준 2문장. 한 권만 정답이라고 단정하지 않습니다.
```

**예시 출력** — "생활코딩 리액트랑 우아한 타입스크립트 with 리액트 중에 뭐가 나아?"

```json
{
  "schema_version": "rf-1", "intent": "compare", "format": "comparison",
  "blocks": [
    {"type": "comparison", "book_list_ids": [30, 112],
     "criteria": ["대상 독자", "다루는 범위", "학습 방식", "이런 분께"],
     "cells": [
       ["리액트를 처음 접하는 입문자", "리액트 기본을 아는 개발자"],
       ["컴포넌트·state 등 리액트 기초", "타입스크립트와 리액트 실무 패턴"],
       ["강의형 설명과 따라 하기", "실제 서비스 코드 사례 중심"],
       ["리액트 개념부터 잡고 싶은 분", "TS로 프로젝트를 하려는 분"]
     ],
     "verdict": "리액트가 처음이면 생활코딩 책으로 개념을 먼저 잡으세요. 이미 기초가 있고 팀 프로젝트에 타입스크립트를 쓴다면 우아한 타입스크립트가 더 맞습니다."
    },
    {"type": "followups", "suggestions": ["자바스크립트 기초 책", "Vue 책도 있어?", "프론트엔드 로드맵"]}
  ]
}
```

**렌더링** — 열 헤더에 미니 카드(표지·제목·난이도·D-코드), 행은 criteria, 아래 verdict 박스.

---

### 6-8. `clarify` — 되묻기

**프롬프트**

```markdown
[양식 명세] format = clarify
blocks 순서: text → clarify → book_cards(선택)
- text: 질문을 이해했다는 한 문장 + 더 정확히 추천하려고 묻는다는 한 문장.
- clarify.question: [분석]의 missing_info 중 가장 중요한 하나만 묻습니다.
- options: 이 라운지의 카테고리·과정과 맞는 선택지 3~5개 (백엔드, AI, 데이터 과정 우선).
- book_cards: 후보가 있으면 "일단 이런 책부터" 1~2권 (입문 위주). 없으면 생략.
```

**예시 출력** — "개발 공부 시작하려는데 책 추천해줘"

```json
{
  "schema_version": "rf-1", "intent": "specific_search", "format": "clarify",
  "blocks": [
    {"type": "text", "content": "개발 공부를 시작하시는군요. 관심 분야를 알려주시면 그에 맞는 순서로 추천드릴게요."},
    {"type": "clarify", "question": "어떤 분야에 가장 관심이 있으세요?",
     "options": ["백엔드(서버) 개발", "AI·머신러닝", "데이터 분석", "웹 프론트엔드", "아직 모르겠어요"], "allow_free_text": true},
    {"type": "book_cards", "title": "분야와 상관없이 먼저 읽기 좋은 책", "items": [
      {"book_list_id": 60, "reason": "개발 분야 전체를 비전공자 눈높이로 훑어보며 방향을 정하는 데 도움이 됩니다."}
    ]}
  ]
}
```

**렌더링** — 질문 아래 선택지 칩. 칩을 누르면 `"백엔드(서버) 개발"`이 다음 사용자 메시지로 전송되고, `chains/clarify.py`가 답인지 확인해 원래 질문과 합친다 (`docs/chain.md` §3-1). 답변 예시를 누르면 입력창에 채우기만 한다. 버튼은 마지막 응답일 때만 누를 수 있다.

`need`(필요한 정보 이름)·`examples`·`hint`는 선택 필드라 옛 메시지도 그대로 표시된다.

---

### 6-9. 서버가 직접 만드는 양식 (LLM 호출 없음)

**`book_table` — keyword_search "AWS 책 있어?"**

```json
{
  "schema_version": "rf-1", "intent": "keyword_search", "format": "book_table",
  "blocks": [
    {"type": "text", "content": "'AWS' 관련 도서 12종이 있습니다."},
    {"type": "book_table",
     "columns": ["코드", "도서명", "난이도", "카테고리", "권수"],
     "rows": [
       {"book_list_id": 15, "cells": ["D-029~D-031", "당신이 지금 알아야 할 AWS", "입문", "DevOps·클라우드", "3"]},
       {"book_list_id": 18, "cells": ["D-036~D-037", "AWS 관리 Cookbook", "입문", "소프트웨어 공학, DevOps·클라우드", "2"]},
       {"book_list_id": 19, "cells": ["D-038~D-039", "AWS 머신러닝 마스터하기", "고급", "인공지능·데이터, DevOps·클라우드", "2"]}
     ],
     "sort": "difficulty", "filters": ["난이도", "카테고리"]
    },
    {"type": "followups", "suggestions": ["AWS 입문 책만 추천", "AWS 자격증 책", "도커 책 있어?"]}
  ]
}
```

렌더링: `book_cards`와 같은 가로 카드 캐러셀(추천 이유 없음). 10종 넘으면 "도서 목록에서 더 보기"로 도서 목록 페이지로 연결. FastAPI는 `more_ids`(찾은 book_list_id 전체)만 보내고, Django(`chat/envelope.py`)가 그 책들의 도서 코드로 `/?q=D-021~D-023, D-090` 링크를 만듦 → 검색창에 코드가 채워진 채 그 코드로 조회되어, 한글 제목(예: 파이썬)·확장 검색어로 찾은 책도 빠지지 않음.

**`notice` — out_of_scope / 결과 0건**

```json
{"schema_version":"rf-1","intent":"out_of_scope","format":"notice","blocks":[
  {"type":"notice","level":"info","content":"저는 라운지에 비치된 IT·개발 도서를 안내하는 챗봇이에요. 공부하고 싶은 기술이나 목표를 알려주세요."},
  {"type":"followups","suggestions":["파이썬 입문 책","백엔드 로드맵","SQLD 수험서"]}
]}
```

결과 0건(예: "러스트 책 있어?")이면 `notice(level:"warn")` + "도서 신청 의견 남기기" 같은 버튼 → 작업지시서 Phase 4의 **추천 0건 질문 = 구입 수요** 집계와 연결.

---

## 7. 프런트 렌더러 (`chatbot.js`) 구조

```js
const RENDERERS = {
  text:         renderText,        // textContent로만 삽입 (XSS 방지, 마크다운 해석 안 함)
  book_cards:   renderBookCards,   // 가로 캐러셀 (드래그 + 좌우 화살표)
  book_table:   renderBookTable,   // book_cards와 같은 캐러셀
  level_ladder: renderLadder,      // 스텝퍼 + 단계별 캐러셀
  roadmap:      renderRoadmap,     // 세로 단계 + 단계별 카드 캐러셀
  cert_kit:     renderCertKit,
  book_detail:  renderBookDetail,
  toc_match:    renderTocMatch,
  comparison:   renderComparison,
  clarify:      renderClarify,     // 칩 클릭 → sendMessage(option)
  notice:       renderNotice,
  followups:    renderFollowups,
};

function renderBlock(block, container) {
  const fn = RENDERERS[block.type];
  if (!fn) return renderText({ content: block.content ?? "" }, container); // 모르는 타입은 무시하지 말고 텍스트로
  fn(block, container);
}
// SSE: meta → 말풍선 생성, block → renderBlock 추가, done → 피드백 버튼(👍/👎) 표시
```

- 블록 안의 `book` 객체(서버 보강)만 화면에 쓰고, LLM이 쓴 문자열(reason 등)은 항상 `textContent`로 넣는다.
- 저장된 대화를 다시 열 때도 같은 렌더러를 쓰도록 `ChatMessage`에 `blocks`(JSONField)를 저장한다. 기존 `content`에는 블록에서 뽑은 평문 요약을 넣어 관리자 화면·로그 검색에 쓴다.

---

## 8. 품질 관리 체크리스트

**테스트 케이스 (기존 `classifier_test_cases.json` 300건에 추가)**

| 질문 | 기대 intent / format | 확인 포인트 |
|---|---|---|
| "D-121 무슨 책이야?" | book_detail / book_detail | 도서 코드 직접 조회 |
| "혼공 자바 어떤 책?" | book_detail | 줄임말 제목 매칭 |
| "정처기 필기 책 뭐 있어?" | career_certification / cert_kit | 2024·2025 연도 혼재 notes 출력 |
| "정보처리산업기사 책" | career_certification | 기사 도서 섞이지 않음 (기존 필터) |
| "코랩 사용법 나오는 책" | toc_lookup / toc_match | chapters가 실제 목차 문자열과 일치 |
| "도커 컴포즈 다루는 책 있어?" | toc_lookup | 매칭 0건이면 book_cards + notice로 전환 |
| "생활코딩 리액트 vs 우아한 타입스크립트" | compare / comparison | cells 행·열 수 일치 |
| "고급 보안 책 추천" | level_based / level_ladder | 고급 후보 부족 시 step 생략 + 안내 |
| "개발 공부 시작하려는데" | specific_search / clarify | 선택지 3~5개 |
| "그거 말고 다른 거" | is_rephrase=true | 직전 추천 id 제외 |

**자동 검증 지표 (작성기)**
- 스키마 통과율 (재시도 전/후)
- 후보 외 id 비율 (sanitize로 지운 비율) — 0%에 가까워야 함
- 블록 순서 위반율
- `chapters` 원문 일치율 (toc_match)
- 응답 지연: 분석기 p50 < 0.5초, 첫 블록 표시 < 1.5초 목표

**버전 관리**
- 프롬프트 파일마다 첫 줄에 `<!-- prompt_version: composer-roadmap-2026-12-07 -->` → 로그의 `prompt_version`에 기록
- 양식 스키마가 바뀌면 `schema_version`을 올리고, 프런트는 모르는 버전이면 `book_cards` 형태로 대체 렌더링

---

## 9. 적용 순서 제안

1. `schemas/blocks.py` + `formats/registry.py` + 서버 생성 양식(`book_table`, `notice`) → 프런트 렌더러 골격
2. `book_cards`·`roadmap`·`level_ladder`·`cert_kit` (기존 4개 체인을 작성기 하나로 통합)
3. 분석기 교체 (9 intent + clarify 전환)
4. 신규 `book_detail` → `compare` → `toc_match` (목차 분할 전처리 포함, 마이그레이션 리뷰)
5. 블록 단위 SSE 스트리밍 + `ChatMessage.blocks` 저장