"""넓은 질문("백엔드", "AI", "개발 공부") 처리 — 어떤 넓은 말인지 찾고, 라운지 책을 갈래별로 나눔.

사전은 broad_topics.json 한 곳에서 관리합니다. LLM·임베딩을 쓰지 않으므로 몇 번 물어도 같은 결과입니다.

  terms            이 말이 있으면 이 항목
  bare_terms       이 말과 군말(generic_words)만 있을 때 이 항목
  pass_terms       있으면 이 항목이 아니라고 보고 다음 항목으로 ("아마존 웹 서비스"는 웹 개발이 아님)
  skip_terms       있으면 이미 구체적인 질문 → 바로 답
  recommend        추천 질문의 처리: ask 되묻기 / group 나눠 보기 / answer 바로 답
  lead · question · examples · hint   되묻기 문구 (recommend가 ask인 항목만)
  branches         갈래. strong = 그 갈래에만 쓰는 말, weak = 다른 분야 책에도 나오는 말, topic = 다른 항목을 통째로 씀,
                   answer = 되묻기 답을 질문에 붙일 때 쓰는 말 (없으면 value)
  followup         갈래별 후속 질문 틀 (그 질문이 다시 넓은 질문이 되지 않게 갈래 말을 넣음)
  exclude_terms · exclude_categories · only_categories · always_terms · books_must_have_term ·
  weak_exclude_terms · common_terms   책을 갈래에 넣을 때 쓰는 조건 (_member)
"""

import asyncio
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from chains.editions import latest_editions
from chains.keywords import find_mention, known_terms, mentions
from chains.retriever import EXAM_NAMES, exam_of
from constants import LEVELS
from db import active_book_ids, fetch_book_context
from schemas.analysis import QueryAnalysis

_DATA = json.loads((Path(__file__).parent / "broad_topics.json").read_text(encoding="utf-8"))
TOPICS: dict[str, dict] = {name: _DATA["topics"][name] for name in _DATA["order"]}
ALL_TERMS = {w for t in TOPICS.values() for w in t["terms"]}
GENERAL = "개발 전반"
COMMON = "공통"
CERT_CATEGORY = "자격증"
BOOKS_CACHE_SEC = 600


def squash(text: str) -> str:
    """띄어쓰기와 문장 부호를 뺀 소문자 (C++·C#의 기호는 남김)."""
    return re.sub(r"[^\w+#]+", "", text.lower())


_GENERIC = sorted({squash(w) for w in _DATA["generic_words"]}, key=len, reverse=True)


def _strip_generic(squashed: str) -> str:
    for w in _GENERIC:
        squashed = squashed.replace(w, "")
    return squashed


def _any(text: str, terms) -> bool:
    return any(mentions(text, t) for t in terms)


def _branch_terms(name: str) -> list[str]:
    """갈래를 정해 주는 말 전부. 다른 항목을 쓰는 갈래는 그 항목의 넓은 말과 갈래 말까지."""
    out = []
    for b in TOPICS[name]["branches"]:
        out += b.get("strong", []) + b.get("weak", [])
        if sub := b.get("topic"):
            out += TOPICS[sub]["terms"] + _branch_terms(sub)
    return out


# ── 질문 판단 ─────────────────────────────────────────────────

@dataclass(frozen=True)
class Match:
    topic: str
    specific: bool = False      # 갈래가 이미 정해졌거나 구체적인 주제가 함께 있음 → 바로 답


def find_topic(question: str) -> Match | None:
    """질문에 있는 넓은 말. 넓은 말이 없거나 시험 이름이 있으면 None."""
    rest = _strip_generic(squash(question))
    if not rest:
        return Match(GENERAL)       # "책 추천해줘", "재밌는 책 있어?"
    if exam_of(question):
        return None
    other = False                   # 다른 항목의 말이 있었는가 (개발 전반은 그럴 때 쓰지 않음)
    for name, t in TOPICS.items():
        bare = any(not _strip_generic(squash(question).replace(squash(b), "")) for b in t.get("bare_terms", []))
        if not bare and not _any(question, t["terms"]):
            continue
        if _any(question, t.get("pass_terms", [])):
            other = True
            continue
        if t.get("only_if_no_other_topic") and (
                other or _any(question, _DATA["tech_terms"]) or _any(question, known_terms())):
            return None
        return Match(name, specific=_any(question, t.get("skip_terms", [])) or _any(question, _branch_terms(name)))
    return None


@dataclass(frozen=True)
class Decision:
    topic: str
    action: str     # ask 되묻기 | group 나눠 보기 | answer 넓지만 바로 답


# 수준·형식을 뜻하는 말은 주제어가 아님
_NOT_TOPIC = re.compile(r"입문|기초|기본|초급|중급|고급|심화|초보|개요|실습|실전|실무|활용|준비|취업|이직|전환|공부|학습|커리어|로드맵|순서|개발자?|전문가|엔지니어")
_GROUPABLE = {"keyword_search", "specific_search", "goal_oriented", "level_based", "career_certification"}
_ASKABLE = {"specific_search", "goal_oriented", "level_based"}


def _has_other_subject(question: str, topic: str, keywords: list[str]) -> bool:
    """분석기 키워드 중 넓은 말 말고 질문에 실제로 나온 다른 주제어가 있는가 ("백엔드 API 설계")."""
    terms = sorted((squash(t) for t in TOPICS[topic]["terms"]), key=len, reverse=True)
    q = squash(question)
    for k in keywords:
        rest = squash(k)
        if rest not in q:
            continue
        for t in terms:
            rest = rest.replace(t, "")
        if len(_NOT_TOPIC.sub("", _strip_generic(rest))) > 1:
            return True
    return False


CLARIFY_MAX = 2     # 한 질문에 되묻는 최대 횟수 (관심 분야 → 사용 언어)


def may_ask(question: str) -> bool:
    """사전에 없는 넓은 질문을 분석기 판단(must_ask)으로 되물어도 되는가. 구체적인 말이 있으면 묻지 않음."""
    return not (exam_of(question) or find_topic(question) or _any(question, _DATA["tech_terms"]) or _any(question, known_terms()))


def decide(question: str, a: QueryAnalysis, asked: Sequence[str] = (), answered: str = "") -> Decision | None:
    """넓은 질문이면 어떻게 답할지. 넓지 않거나 이미 구체적이면 None.

    asked: 이 질문에 이미 되물은 항목들. answered: 방금 답을 받은 항목 (사전에 없는 답이어도 정해진 것으로 봄).
    """
    if a.intent not in _GROUPABLE or a.mentioned_books:
        return None
    m = find_topic(question)
    if m is None or m.specific or _has_other_subject(question, m.topic, a.keywords):
        return None
    if m.topic == answered:
        return None
    action = TOPICS[m.topic]["recommend"]
    if a.intent == "keyword_search":
        # "백엔드"처럼 넓은 말 하나만 보냈으면 목록이 아니라 추천 질문으로 봄
        only_term = squash(question) in {squash(t) for t in TOPICS[m.topic]["terms"]}
        action = action if only_term else "group"
    elif action == "ask" and a.intent not in _ASKABLE:
        return None
    if action == "ask" and (m.topic in asked or len(asked) >= CLARIFY_MAX):
        action = "group"        # 더 물을 수 없음
    return Decision(m.topic, action)


# ── 책을 갈래에 넣기 ──────────────────────────────────────────

@dataclass
class Group:
    label: str
    value: str
    books: list[dict] = field(default_factory=list)     # 제목이 같은 분권은 1권만
    all_ids: list[int] = field(default_factory=list)    # 분권까지 전부 (도서 목록 링크용)
    followup: str = ""


@dataclass(frozen=True)
class _Member:
    branch: str     # 갈래 value 또는 COMMON
    strength: int   # 2 핵심 말 · 1 언어 이름 · 0 넓은 말만


def _member(topic: str, book: dict) -> _Member | None:
    """책 한 권이 이 항목의 어느 갈래인지. 속하지 않으면 None.

    부제는 보지 않음: 부제에 "PHP"가 한 번 나온다고 『이것이 MySQL이다』가 PHP 책이 되면 안 됨.
    """
    t = TOPICS[topic]
    text = book["title"]
    cats = set(book.get("categories") or [])
    has_term = _any(text, t["terms"])

    if _any(text, t.get("exclude_terms", [])):
        return None
    if CERT_CATEGORY in t.get("exclude_categories", []) and CERT_CATEGORY in cats:
        return None
    if only := t.get("only_categories"):
        if not cats & set(only) and not _any(text, t.get("always_terms", [])):
            return None
    if t.get("books_must_have_term") and not has_term:
        return None

    if t.get("branches_from") == "exam_of":
        exam = exam_of(f"{text} {book.get('edition') or ''}") if CERT_CATEGORY in cats else None
        return _Member(exam, 2) if exam else None

    def first(kind: str) -> str | None:
        """제목에 가장 먼저 나온 말의 갈래."""
        found = [(pos, n) for n, b in enumerate(t["branches"]) for w in b.get(kind, []) if (pos := find_mention(text, w)) >= 0]
        return t["branches"][min(found)[1]]["value"] if found else None

    if branch := first("strong"):
        return _Member(branch, 2)
    subs = [(m.strength, -n, b["value"]) for n, b in enumerate(t["branches"]) if "topic" in b and (m := _member(b["topic"], book))]
    if subs:
        strength, _, value = max(subs)
        return _Member(value, strength)
    if (has_term or not cats & set(t.get("exclude_categories", []))) and not _any(text, t.get("weak_exclude_terms", [])):
        if branch := first("weak"):
            return _Member(branch, 1)
    if _any(text, t["common_terms"]) if "common_terms" in t else has_term:
        return _Member(COMMON, 0)
    return None


def build_groups(topic: str, books: list[dict]) -> list[Group]:
    """책 목록 → 갈래별 묶음 (공통 → 사전 순서, 빈 갈래 제외). 한 책은 한 갈래에만."""
    t = TOPICS[topic]
    found: dict[str, list[tuple]] = {}
    for b in books:
        if m := _member(topic, b):
            found.setdefault(m.branch, []).append((m.strength, b))
    order = [{"value": COMMON, "label": COMMON}] + (
        t["branches"] or [{"value": e, "label": e} for e in sorted(set(found) - {COMMON}, key=_exam_order)])

    def rank(item):
        strength, b = item
        level = LEVELS.index(b["difficulty"]) if b.get("difficulty") in LEVELS else len(LEVELS)
        return -strength, level, -(b.get("publication_year") or 0), b["title"], b["book_list_id"]

    out = []
    for br in order:
        rows = found.get(br["value"])
        if rows:
            follow = "" if br["value"] == COMMON else br.get("followup") or t["followup"].replace("{value}", br["value"])
            ranked = [b for _, b in sorted(rows, key=rank)]
            titles = {}
            for b in ranked:
                titles.setdefault(b["title"], b)
            out.append(Group(br["label"], br["value"], list(titles.values()), [b["book_list_id"] for b in ranked], follow))
    return out


def _exam_order(name: str) -> tuple[int, str]:
    return (EXAM_NAMES.index(name) if name in EXAM_NAMES else len(EXAM_NAMES)), name


_cache: dict = {"at": float("-inf"), "groups": {}, "books": []}
_cache_lock = asyncio.Lock()


async def _load() -> dict:
    """라운지 책과 갈래별 묶음 (10분 캐시)."""
    async with _cache_lock:
        if time.monotonic() - _cache["at"] >= BOOKS_CACHE_SEC:
            ctx = await fetch_book_context(await active_book_ids(), desc_len=0)
            books, _ = latest_editions(list(ctx.values()))
            # 낱말 비교가 많아(책 × 사전) 이벤트 루프를 막지 않게 스레드에서
            _cache["groups"] = await asyncio.to_thread(lambda: {name: build_groups(name, books) for name in TOPICS})
            _cache["books"] = books
            _cache["at"] = time.monotonic()
        return _cache


async def all_books() -> list[dict]:
    """비치 중인 모든 책 (이전 판 제외, 소개 없음)."""
    return (await _load())["books"]


async def group_books(topic: str, level: str | None = None) -> list[Group]:
    """라운지 책을 갈래별로 나눈 결과. level이 있으면 그 수준의 책을 묶음 맨 앞에."""
    groups = (await _load())["groups"][topic]
    if level:
        groups = [replace(g, books=sorted(g.books, key=lambda b: b.get("difficulty") != level)) for g in groups]
    return groups


def branch_count(groups: list[Group]) -> int:
    """책이 있는 갈래 수 (공통 제외). 1개 이하면 나누거나 물어도 답이 달라지지 않음."""
    return sum(g.value != COMMON for g in groups)


async def answer_notice(topic: str) -> str:
    """넓은 질문에 바로 답할 때 작성기에 줄 [서버 안내]. 더 좁히고 싶은 사람은 후속 질문으로 이어 가게 함."""
    narrow = [g.followup for g in await group_books(topic) if g.followup]
    return ("질문이 넓으므로 한 갈래에만 몰지 말고 처음 볼 책부터 고르세요. "
            f"followups는 목차·더 보기 대신 갈래를 좁히는 질문으로만 쓰세요. 이 중에서 고르세요: {', '.join(narrow)}")
