"""intent/format별 후보 도서 검색 — docs/chatbot-design.md §1 ②.

결과는 항상 book_list_id 기준으로 중복 제거되며, LLM에 넘길 컨텍스트(소개 앞부분·카테고리·
비치 권수·목차 일치 줄)를 함께 담습니다.
"""

import re
from dataclasses import dataclass, field

from chains import broad
from chains.concepts import concept_terms
from chains.editions import latest_editions, strip_edition, year_of
from chains.keywords import expand_terms, mentions, title_token_groups
from chains.ranking import core_terms, topic_keywords
from chains.retriever import (
    THRESHOLD_MAP,
    extract_exam_type,
    exam_of,
    extract_search_keyword,
    filter_by_exam,
    filter_by_exam_type,
    is_certification_query,
)
from chains.toc import match_toc, toc_outline
from config import settings
from constants import CATEGORIES, LEVELS
from db import category_book_ids, fetch_book_context, find_by_codes, find_by_title, keyword_search, toc_candidates, vector_search
from formats.registry import FORMATS
from llm import get_embeddings
from schemas.analysis import QueryAnalysis

BOOK_CODE_RE = re.compile(r"\b([A-Za-z]{1,4}-\d{1,4})\b")
KEYWORD_TABLE_LIMIT = 30


@dataclass
class SearchResult:
    format: str
    candidates: list[dict] = field(default_factory=list)   # fetch_book_context 결과 + score (+toc_matches)
    notices: list[str] = field(default_factory=list)       # 작성기에 전달할 서버 판단 (예: 난이도 대체)
    clarify_options: list[str] = field(default_factory=list)  # 제목이 모호할 때 되물을 후보 제목
    keyword: str = ""
    table_ids: list[int] = field(default_factory=list)   # 챗봇에 보일 도서 (앞 KEYWORD_TABLE_LIMIT개)
    table_all_ids: list[int] = field(default_factory=list)  # 일치한 전체 도서 — 도서 목록 링크 필터용
    table_total: int = 0
    hidden_old: int = 0          # 목록에서 숨긴 이전 연도판 수
    followups: list[str] = field(default_factory=list)  # 서버 양식(book_table) 후속 질문 (없으면 기본값)


# ── 벡터 검색 헬퍼 ────────────────────────────────────────────

async def _vector(
    text: str, threshold: float, limit: int, *, difficulty: str | None = None,
    category: str | None = None, is_cert: bool = False, embedding: list[float] | None = None,
) -> list[dict]:
    """벡터 검색 + 시리즈별 최신판만 유지.

    같은 책의 연도판들이 유사도 상위를 차지해 최신판이 LIMIT에서 잘리지 않도록 넉넉히 가져온 뒤
    옛 판을 지우고 limit개로 자릅니다.
    """
    emb = embedding or await get_embeddings(text, input_type="query")
    found = await vector_search(emb, threshold, limit * 4, difficulty, is_cert, category)
    kept, _ = latest_editions(found)
    return kept[:limit]


def _merge(*groups: list[dict], exclude: set[int] = frozenset()) -> list[tuple[int, float]]:
    """여러 검색 결과를 book_list_id 기준 최고 점수로 합침 (먼저 나온 순서 유지)."""
    best: dict[int, float] = {}
    for g in groups:
        for b in g:
            i = b["book_list_id"]
            if i in exclude:
                continue
            best[i] = max(best.get(i, 0.0), b["score"])
    return list(best.items())


async def _with_context(scored: list[tuple[int, float]], limit: int, **ctx_kw) -> list[dict]:
    scored = scored[:limit]
    ctx = await fetch_book_context([i for i, _ in scored], **ctx_kw)
    out = []
    for i, score in scored:
        if i in ctx:
            out.append({**ctx[i], "score": round(float(score), 4)})
    return out


RANK_ALL = 2000        # 전체 순위를 한 번에 가져올 때의 상한 (도서는 수백 종)


def _query_text(question: str, a: QueryAnalysis) -> str:
    extra = " ".join(a.keywords + ([a.goal] if a.goal else []))
    return f"{question} {extra}".strip()


# ── intent별 전략 ─────────────────────────────────────────────

def _mentions(book: dict, word: str, description: bool = True) -> bool:
    """제목·부제·카테고리(·소개)에 word가 낱말로 있는가 (CSS ≠ CS, 자바스크립트 ≠ 자바)."""
    hay = [book.get("title", ""), book.get("subtitle", ""), *book.get("categories", [])]
    if description:
        hay.append(book.get("description", ""))
    return any(mentions(h, word) for h in hay)


async def _title_books(terms: list[str], skip: set[int] = frozenset()) -> list[dict]:
    """제목·부제·카테고리에 terms 중 하나가 낱말로 있는 책 (먼저 나온 낱말 → 난이도·최신순).

    keyword_search(ILIKE)는 "자바"로 자바스크립트 책까지 넓게 가져오므로 낱말 단위로 한 번 더 거름.
    """
    ids: list[int] = []
    for term in terms:
        ids += [i for i in await keyword_search(term) if i not in ids and i not in skip]
    ctx = await fetch_book_context(ids, desc_len=0)
    return [ctx[i] for i in ids if i in ctx and any(_mentions(ctx[i], t, description=False) for t in terms)]


async def _topic_books(keywords: list[str]) -> list[dict]:
    """질문 주제가 제목에 있는 책 (최신판만). 키워드가 여럿이면 책이 가장 적은(= 가장 구체적인) 키워드 기준.

    부제는 보지 않음: 부제에 여러 기술을 늘어놓은 책이 많아 "JavaScript"에 코틀린 책이 섞임.
    """
    found = []
    for k in topic_keywords(keywords)[:3]:
        terms = expand_terms([k])[:4]
        books = [b for b in await _title_books(terms) if any(mentions(b["title"], t) for t in terms)]
        if books:
            found.append(latest_editions(books)[0])
    return min(found, key=len, default=[])


async def _fill(books: list[dict], titled: list[dict], emb: list[float], exclude: set[int], limit: int) -> list[dict]:
    """후보가 limit보다 적으면, 제목이 맞는데 유사도 기준에 못 미친 책을 유사도순으로 뒤에 채움.

    『Do it! 점프 투 장고』처럼 소개글이 기술보다 입문·후기 위주면 "장고 책 추천"에도 기준(0.34)을 못 넘음.
    제목만 맞고 질문과는 먼 책("자바 문법 처음" → 이펙티브 자바)이 섞이지 않게 RELAXED_THRESHOLD는 넘어야 함.
    이미 찾은 책의 순서와 점수는 바꾸지 않음.
    """
    have = {b["book_list_id"] for b in books}
    room = limit - len(have - exclude)
    left = {b["book_list_id"] for b in titled} - have - exclude
    if room <= 0 or not left:
        return books
    ranked = await vector_search(emb, RELAXED_THRESHOLD, RANK_ALL, None, False, None)
    return books + [b for b in ranked if b["book_list_id"] in left][:room]


async def _keyword_table(question: str, a: QueryAnalysis) -> SearchResult:
    keyword = a.keywords[0] if a.keywords else extract_search_keyword(question)
    found = await _title_books(expand_terms([keyword])[:4])
    if not found:
        # 제목·카테고리에 없으면 목차에서 찾아보고, 그래도 없으면 비슷한 책 추천 (문서 §8 "도커 컴포즈")
        res = await _toc(question, a.model_copy(update={"keywords": a.keywords or [keyword]}), set(),
                         FORMATS["toc_match"].candidates)
        res.notices.insert(0, f"제목·카테고리에 '{keyword}'가 들어간 도서는 없습니다.")
        return res
    kept, dropped = latest_editions(found)
    ids = [b["book_list_id"] for b in kept]
    res = SearchResult(format="book_table", keyword=keyword, table_ids=ids[:KEYWORD_TABLE_LIMIT],
                       table_all_ids=ids, table_total=len(ids))
    res.hidden_old = dropped
    return res


RELAXED_THRESHOLD = 0.28      # 보완 검색 기준 (THRESHOLD_MAP의 goal_oriented와 같은 수준)
DOMAIN_THRESHOLD = 0.2        # 분야(카테고리) 안에서 가장 가까운 책을 고를 때 최소 유사도
RELAXED_NOTICE = ("질문과 정확히 일치하는 도서가 적어 관련 분야 도서에서 골랐습니다. "
                  "후보 중 질문에 도움이 되는 책만 고르고, '딱 맞는 책'이라고 과장하지 마세요.")


async def _relaxed(question: str, a: QueryAnalysis, difficulty: str | None, exclude: set[int], limit: int) -> list[dict]:
    """기본 검색이 비었을 때의 보완 검색.

    "프론트엔드", "백엔드", "인프라" 같은 상위 개념어는 제목에도 없고, 질문 문장 전체로 임베딩하면
    React·Vue 책도 기준(0.34)에 조금 못 미침 → ① 키워드만으로 낮춘 기준 ② 제목 검색(한·영 동의어)
    ③ 분석기가 고른 분야(카테고리) 안에서 가장 가까운 책 순서로 넓혀 찾음.
    """
    n = limit + len(exclude)
    groups: list[list[dict]] = []
    terms = a.keywords[:3] or ([a.goal] if a.goal else [])
    for t in terms:
        groups.append(await _vector(t, RELAXED_THRESHOLD, n, difficulty=difficulty))
    if not _merge(*groups, exclude=exclude):
        found = await _title_books([*expand_terms(a.keywords[:3])[:6], *concept_terms(question)])
        if found:
            kept, _ = latest_editions([b for b in found if not difficulty or b.get("difficulty") == difficulty])
            groups.append([{"book_list_id": b["book_list_id"], "score": RELAXED_THRESHOLD} for b in kept[:n]])
    if not _merge(*groups, exclude=exclude) and a.domains:
        emb = await get_embeddings(_query_text(question, a), input_type="query")
        for d in a.domains[:2]:
            groups.append(await _vector("", DOMAIN_THRESHOLD, n, difficulty=difficulty, category=d, embedding=emb))
    return [b for g in groups for b in g]


async def _specific(question: str, a: QueryAnalysis, exclude: set[int], limit: int) -> SearchResult:
    th = THRESHOLD_MAP["specific_search"]
    emb = await get_embeddings(_query_text(question, a), input_type="query")
    books = await _vector("", th, limit + len(exclude), embedding=emb)
    notices: list[str] = []
    if not _merge(books, exclude=exclude):
        books = await _relaxed(question, a, None, exclude, limit)
        if books:
            notices.append(RELAXED_NOTICE)
    books = await _fill(books, await _topic_books(a.keywords), emb, exclude, limit)
    return SearchResult(format="book_cards", candidates=await _with_context(_merge(books, exclude=exclude), limit),
                        notices=notices)


async def _level(question: str, a: QueryAnalysis, exclude: set[int], limit: int) -> SearchResult:
    th = THRESHOLD_MAP["level_based"]
    if a.level_range:
        lo, hi = (LEVELS.index(x) for x in a.level_range)
        levels = LEVELS[lo:hi + 1]
    elif a.level:
        i = LEVELS.index(a.level)
        levels = LEVELS[i:i + 2]
    else:
        levels = []
    emb = await get_embeddings(_query_text(question, a), input_type="query")
    notices: list[str] = []
    if not levels:
        books = await _vector("", th, limit, embedding=emb)
        notices = []
        if not _merge(books, exclude=exclude):
            books = await _relaxed(question, a, None, exclude, limit)
            notices = [RELAXED_NOTICE] if books else []
        books = await _fill(books, await _topic_books(a.keywords), emb, exclude, limit)
        return SearchResult(format="level_ladder", candidates=await _with_context(_merge(books, exclude=exclude), limit),
                            notices=notices)

    per = max(3, limit // len(levels))
    groups, missing = [], []
    titled = await _topic_books(a.keywords)
    for lv in levels:
        found = await _vector("", th, per, difficulty=lv, embedding=emb)
        found = await _fill(found, [b for b in titled if b.get("difficulty") == lv], emb, exclude, per)
        if not [b for b in found if b["book_list_id"] not in exclude]:
            missing.append(lv)
        groups.append(found)
    if missing:
        notices.append(f"라운지에 이 주제의 {'·'.join(missing)} 수준 도서가 없습니다. 해당 단계는 빼고, text에 그 사실을 알리세요.")
    scored = _merge(*groups, exclude=exclude)
    if not scored:  # 요청 수준 전부 없음 → 난이도 무관 검색
        scored = _merge(await _vector("", th, limit, embedding=emb), exclude=exclude)
    if not scored:  # 그래도 없음 → 보완 검색 (상위 개념어 등)
        scored = _merge(await _relaxed(question, a, None, exclude, limit), exclude=exclude)
        if scored:
            notices.append(RELAXED_NOTICE)
    return SearchResult(format="level_ladder", candidates=await _with_context(scored, limit), notices=notices)


async def _stage_books(query: str, th: float, n: int, used: set[int]) -> list[dict]:
    """로드맵 한 단계의 도서.

    짧은 검색어는 벡터 점수만으로는 엉뚱한 책이 섞임 ('SQL 중급 튜닝' → 유니티 책, 'Python 기초' → 네트워크 기초)
    → 단계 주제어(동의어 포함)가 제목·부제·카테고리·소개에 있는 책만 남기고, 벡터가 놓친 제목 일치 도서를 보충.
    주제어가 없거나 아무 책도 맞지 않으면 그 단계는 비움 (작성기가 단계를 만들지 않음).
    """
    pool = [b for b in await _vector(query, th, n * 3 + len(used)) if b["book_list_id"] not in used]
    terms = core_terms(query)
    if not terms:
        return pool[:n]
    main = expand_terms(terms[:1])
    have = {b["book_list_id"] for b in pool}
    extra = await _title_books(main[:4], used | have)
    ctx = await fetch_book_context(list(have), desc_len=400)
    kept, _ = latest_editions(extra)
    ctx |= {b["book_list_id"]: b for b in kept}
    rows = [(b["book_list_id"], b["score"]) for b in pool] + [(b["book_list_id"], th) for b in kept]
    for words in (main, expand_terms(terms)):   # 대표 주제어 → 없으면 나머지 주제어
        picked = [(i, sc) for i, sc in rows if i in ctx and any(_mentions(ctx[i], w) for w in words)]
        if picked:
            return [{"book_list_id": i, "score": sc} for i, sc in picked[:n]]
    return []


async def _goal(question: str, a: QueryAnalysis, exclude: set[int], limit: int) -> SearchResult:
    """로드맵 후보. 분석기가 만든 단계별 검색어(stage_queries)가 있으면 단계마다 따로 검색.

    질문 문장 하나로 한꺼번에 찾으면 앞 단계(입문·개요) 책이 후보를 독차지해
    뒤 단계 책이 후보에 없을 수 있음 → 단계마다 per권씩 나눠 담음.
    """
    th = THRESHOLD_MAP["goal_oriented"]
    if len(a.stage_queries) < 2:   # 단계 검색어가 없으면 기존 방식
        queries = [_query_text(question, a)] + [k for k in a.keywords[:3]]
        groups = [await _vector(q, th, limit) for q in queries]
        return SearchResult(format="roadmap", candidates=await _with_context(_merge(*groups, exclude=exclude), limit))

    per = max(3, limit // len(a.stage_queries))
    used, groups = set(exclude), []
    for q in a.stage_queries:
        found = await _stage_books(q, th, per, used)
        used |= {b["book_list_id"] for b in found}
        groups.append(found)
    cands = await _with_context(_merge(*groups), per * len(groups))
    if a.level_range:
        lo, hi = (LEVELS.index(x) for x in a.level_range)
        cands = [c for c in cands if c["difficulty"] in LEVELS[lo:hi + 1]] or cands
    kept = {c["book_list_id"] for c in cands}
    hint = " / ".join(
        f"{n}단계 '{q}': id {[b['book_list_id'] for b in g if b['book_list_id'] in kept] or '없음'}"
        for n, (q, g) in enumerate(zip(a.stage_queries, groups), 1)
    )
    return SearchResult(format="roadmap", candidates=cands,
                        notices=[f"단계별로 찾은 후보입니다. 이 순서를 기본으로 하되 맞지 않으면 바꾸세요. {hint}",
                             "후보가 2권 이상인 단계는 주제에 맞는 책을 2~3권 담으세요. '없음'인 단계는 만들지 마세요."])


CERT_CATEGORY = "자격증"


async def _cert_category() -> SearchResult:
    """특정 시험을 말하지 않은 자격증 질문 ("자격증 대비 책 추천") → '자격증' 카테고리 도서 목록.

    LLM·유사도를 쓰지 않으므로 몇 번을 물어도 같은 결과입니다 (난이도 → 최신 연도 → 제목 순,
    시리즈별 최신판만). 키워드 검색과 같은 book_table 양식으로 보여줍니다.
    """
    ids = await category_book_ids(CERT_CATEGORY)
    if not ids:
        return SearchResult(format="cert_kit")
    ctx = await fetch_book_context(ids, desc_len=0)
    kept, dropped = latest_editions([ctx[i] for i in ids if i in ctx])
    ids = [b["book_list_id"] for b in kept]
    exams: list[str] = []
    for b in kept:
        e = exam_of(f"{b['title']} {b.get('edition') or ''}")
        if e and e not in exams:
            exams.append(e)
    res = SearchResult(format="book_table", keyword=CERT_CATEGORY, table_ids=ids[:KEYWORD_TABLE_LIMIT],
                       table_all_ids=ids, table_total=len(ids))
    res.hidden_old = dropped
    res.followups = [f"{e} 책 추천" for e in exams[:3]]
    return res


async def _no_exam_books(exam: str, emb: list[float], exclude: set[int], limit: int) -> SearchResult:
    """그 시험 책이 없을 때: 다른 시험 책으로 채우지 않고, 시험과 무관한 관련 도서만 안내와 함께."""
    related = await _vector("", THRESHOLD_MAP["career_certification"], limit, embedding=emb)
    related = [b for b in related if not exam_of(b["title"])]
    return SearchResult(format="book_cards", candidates=await _with_context(_merge(related, exclude=exclude), 4), notices=[
        f"라운지에 {exam} 수험서가 없습니다. 첫 text에서 그 사실을 먼저 알리고, 후보는 개념 공부에 도움이 되는 일반 도서로만 소개하세요. "
        "다른 시험 책을 권하지 마세요."])


async def _cert(question: str, a: QueryAnalysis, exclude: set[int], limit: int) -> SearchResult:
    th = THRESHOLD_MAP["career_certification"]
    text = _query_text(question, a)
    exam = exam_of(text)
    if not exam:            # 특정 시험 없음 → 자격증 카테고리 목록 (항상 같은 결과)
        res = await _cert_category()
        if res.table_ids:
            return res
    emb = await get_embeddings(text, input_type="query")
    category = "자격증" if is_certification_query(text) else None
    books = await _vector("", th, limit, category=category, is_cert=True, embedding=emb)
    if category and not books:
        books = await _vector("", th, limit, is_cert=True, embedding=emb)
    if exam:
        books = filter_by_exam(exam, books)
        # 다른 시험 책이 상위를 차지해 잘렸거나 기준에 못 미친 그 시험 책까지 모두 담음 (그래도 없으면 없다고 안내)
        have = {b["book_list_id"] for b in books}
        books += [b for b in await _vector("", -1.0, RANK_ALL, embedding=emb)
                  if exam_of(b["title"]) == exam and b["book_list_id"] not in have][:max(0, limit - len(books))]
        if not books:
            return await _no_exam_books(exam, emb, exclude, limit)
    exam_type = a.exam_type or extract_exam_type(text)
    if exam_type:
        books = filter_by_exam_type(exam_type, books)
    # 수험서는 최신 연도가 우선: 연도 내림차순 → 같은 연도 안에서 유사도순 (옛 판은 _vector에서 이미 제외)
    books.sort(key=lambda b: (year_of(b), b["score"]), reverse=True)
    notices = ["같은 수험서 시리즈는 가장 최신 연도판만 후보로 드렸습니다. 최신판을 우선 추천하세요."]
    return SearchResult(format="cert_kit", candidates=await _with_context(_merge(books, exclude=exclude), limit),
                        notices=notices)


async def resolve_books(question: str, mentioned: list[str]) -> tuple[list[int], list[list[int]]]:
    """도서 코드·제목 → book_list_id.

    Returns: (확정된 id 목록, 모호한 제목별 후보 id 목록)
    """
    codes = [m.group(1) for m in BOOK_CODE_RE.finditer(question)]
    codes += [m for m in mentioned if BOOK_CODE_RE.fullmatch(m)]
    resolved = await find_by_codes(list(dict.fromkeys(codes)))
    ambiguous: list[list[int]] = []
    for title in mentioned:
        if BOOK_CODE_RE.fullmatch(title):
            continue
        hits = await find_by_title(title_token_groups(title))
        if len(hits) == 1:
            if hits[0] not in resolved:
                resolved.append(hits[0])
        elif len(hits) > 1:
            ambiguous.append(hits)
    return resolved, ambiguous


# "목차 알려줘 / 보여줘 / 목차가 어떻게 돼?" — 특정 주제를 찾는 "목차에 ~ 나와?"와 구분
_FULL_TOC_RE = re.compile(
    r"목차\s*(?:전체|전부|좀|를|을|가|는|만)?\s*(?:좀\s*)?"
    r"(?:알려|보여|궁금|뭐|무엇|어떻게|어때|확인|볼\s*수|있어|줘|정리)"
    r"|목차\s*[?.!]*$"
)
_TOC_WORDS_RE = re.compile(r"\s*(?:의\s*)?(?:전체\s*)?목차.*$")
_EDITION_WORDS = ("개정", "최신", "증보", "2판", "3판", "4판", "5판")


def wants_full_toc(question: str) -> bool:
    return bool(_FULL_TOC_RE.search(question))


async def book_toc_target(question: str, a: QueryAnalysis) -> tuple[int | None, list[str]]:
    """질문이 지목한 도서 1권 (목차 보기·책 안의 주제 찾기용). Returns: (book_list_id, 다른 판 제목들)"""
    mentioned = list(a.mentioned_books)
    if "목차" in question:  # 분석기가 책 이름을 못 뽑은 경우 대비: "○○ 목차 …" 앞부분
        title_part = _TOC_WORDS_RE.sub("", question).strip(" ?")
        if title_part:
            mentioned.append(title_part)
    mentioned = list(dict.fromkeys(
        t for t in (strip_edition(m) for m in mentioned) if t
    ))
    resolved, ambiguous = await resolve_books(question, mentioned)
    if resolved:
        return resolved[0], []
    if not ambiguous:
        return None, []
    hits = ambiguous[0]
    ctx = await fetch_book_context(hits, desc_len=0)
    # 질문에 "개정판"처럼 판 표시가 있으면 그 판, 없으면 최신 연도
    def rank(i):
        c = ctx.get(i, {})
        label = f"{c.get('title', '')} {c.get('edition', '')}"
        hit = any(w in question and w in label for w in _EDITION_WORDS)
        return (hit, c.get("publication_year") or 0)
    hits = sorted(hits, key=rank, reverse=True)
    others = [ctx[i]["title"] + (f" {ctx[i]['edition']}" if ctx[i].get("edition") else "") for i in hits[1:4] if i in ctx]
    return hits[0], others


def topic_terms(a: QueryAnalysis, title: str) -> list[str]:
    """분석 키워드 중 책 제목을 가리키는 말(예: 혼공 '파이썬'의 Python)을 뺀 주제어 + 동의어."""
    compact = "".join(title.lower().split())
    topics = [k for k in a.keywords if not any("".join(t.lower().split()) in compact for t in expand_terms([k], 6))]
    return expand_terms(topics, 8)


async def book_toc(book_list_id: int) -> dict | None:
    ctx = await fetch_book_context([book_list_id], desc_len=0, with_toc=True)
    return ctx.get(book_list_id)


async def _titles(ids: list[int]) -> list[str]:
    ctx = await fetch_book_context(ids, desc_len=0)
    return [ctx[i]["title"] for i in ids if i in ctx]


async def _detail(question: str, a: QueryAnalysis, limit: int) -> SearchResult:
    resolved, ambiguous = await resolve_books(question, a.mentioned_books)
    if not resolved and ambiguous:
        # 같은 제목 후보가 여럿 → 첫 후보를 보여주되 다른 판도 고를 수 있게 되묻기 옵션 제공
        first = ambiguous[0]
        resolved = [first[0]]
        others = await _titles(first[1:5])
        if others:
            return SearchResult(format="book_detail", clarify_options=others,
                                candidates=await _detail_candidates(resolved[0], limit))
    if not resolved:
        res = await _specific(question, a, set(), FORMATS["book_cards"].candidates)
        res.notices.append("질문한 책을 라운지 도서에서 정확히 찾지 못했습니다. notice로 알리고 비슷한 책을 추천하세요.")
        return res
    return SearchResult(format="book_detail", candidates=await _detail_candidates(resolved[0], limit))


async def _detail_candidates(book_list_id: int, limit: int) -> list[dict]:
    main = await fetch_book_context([book_list_id], desc_len=800, with_toc=True)
    if book_list_id not in main:
        return []
    m = main[book_list_id]
    m["toc_outline"] = toc_outline(m.pop("toc"))
    m["score"] = 1.0
    related = await _vector(f"{m['title']} {m['description'][:200]}", THRESHOLD_MAP["specific_search"], limit)
    rel = await _with_context(_merge(related, exclude={book_list_id}), limit - 1)
    return [m, *rel]


async def _compare(question: str, a: QueryAnalysis) -> SearchResult:
    resolved, ambiguous = await resolve_books(question, a.mentioned_books)
    for hits in ambiguous:  # 모호하면 가장 짧은(대표) 제목 선택
        if hits[0] not in resolved:
            resolved.append(hits[0])
    resolved = resolved[:3]
    if len(resolved) < 2:
        res = await _specific(question, a, set(), FORMATS["book_cards"].candidates)
        res.notices.append("비교할 책 두 권을 라운지 도서에서 모두 찾지 못했습니다. notice로 알리고 관련 책을 추천하세요.")
        return res
    ctx = await fetch_book_context(resolved, desc_len=600, with_toc=True)
    cands = []
    for i in resolved:
        if i in ctx:
            c = ctx[i]
            c["toc_outline"] = toc_outline(c.pop("toc"), 8)
            c["score"] = 1.0
            cands.append(c)
    return SearchResult(format="comparison", candidates=cands)


async def _toc(question: str, a: QueryAnalysis, exclude: set[int], limit: int) -> SearchResult:
    # 키워드별 동의어 묶음. "AWS + Lambda"처럼 넓은 말과 구체적인 말이 섞이면
    # 일치하는 책이 가장 적은(=구체적인) 묶음을 주제로 삼아 그 줄을 보여줌
    groups = [expand_terms([k], max_terms=4) for k in a.keywords[:4]]
    groups = [g for g in groups if g]
    rows = [(i, toc) for i, toc in await toc_candidates([t for g in groups for t in g], limit=80) if i not in exclude]
    per_group = [{i: match_toc(toc, g) for i, toc in rows} for g in groups]
    per_group = [{i: lines for i, lines in m.items() if lines} for m in per_group]
    per_group = [m for m in per_group if m]
    if not per_group:
        res = await _specific(question, a, exclude, FORMATS["book_cards"].candidates)
        res.notices.append("목차에서 질문한 주제를 직접 찾지는 못했습니다. notice로 그 사실을 알리고, 관련 있어 보이는 책을 추천하세요.")
        return res
    per_group.sort(key=len)
    primary = per_group[0]
    # 질문 의미와 가까운 책을 앞으로 (벡터 점수), 다른 키워드도 함께 맞으면 보조 가점
    emb = await get_embeddings(_query_text(question, a), input_type="query")
    vec = {b["book_list_id"]: b["score"] for b in await vector_search(emb, 0.0, 80)}
    also = {i: sum(i in m for m in per_group[1:]) for i in primary}
    ranked = sorted(primary, key=lambda i: (also[i], vec.get(i, 0.0)), reverse=True)[:limit]
    cands = await _with_context([(i, vec.get(i, 0.0)) for i in ranked], limit)
    for c in cands:
        c["toc_matches"] = primary[c["book_list_id"]]
    return SearchResult(format="toc_match", candidates=cands)


async def _clarify(question: str, a: QueryAnalysis, limit: int) -> SearchResult:
    books = await _vector(_query_text(question, a), THRESHOLD_MAP["goal_oriented"], 10)
    ctx = await _with_context(_merge(books), 10)
    # 맛보기 추천은 쉬운 책 위주
    ctx.sort(key=lambda c: LEVELS.index(c["difficulty"]) if c["difficulty"] in LEVELS else 9)
    names = list(dict.fromkeys([*(t for t in broad.TOPICS if t != broad.GENERAL), *CATEGORIES]))
    return SearchResult(format="clarify", candidates=ctx[:limit], notices=[
        f"clarify.need는 '{a.missing_info[0]}'입니다. options는 라운지에 있는 분야 중에서만 고르세요: {', '.join(names)}"])


async def gather_candidates(question: str, a: QueryAnalysis, fmt: str, exclude: set[int]) -> SearchResult:
    """format에 맞는 검색 전략을 실행합니다. 결과에 따라 format이 바뀔 수 있습니다 (예: toc 0건 → book_cards)."""
    limit = FORMATS[fmt].candidates if fmt in FORMATS else settings.RECOMMENDATION_MAX
    if fmt == "book_table":
        return await _keyword_table(question, a)
    if fmt == "clarify":
        return await _clarify(question, a, limit)
    if fmt == "level_ladder":
        return await _level(question, a, exclude, limit)
    if fmt == "roadmap":
        return await _goal(question, a, exclude, limit)
    if fmt == "cert_kit":
        return await _cert(question, a, exclude, limit)
    if fmt == "book_detail":
        return await _detail(question, a, limit)
    if fmt == "comparison":
        return await _compare(question, a)
    if fmt == "toc_match":
        return await _toc(question, a, exclude, limit)
    return await _specific(question, a, exclude, limit)
