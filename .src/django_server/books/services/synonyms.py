"""검색 동의어 (한·영 표기) — DB search_synonyms 관리 · 도서 목록 검색어 확장 · AI 추출.

같은 표를 FastAPI 챗봇(chains/keywords.py)도 읽으므로 여기서 고치면 양쪽에 반영됩니다 (FastAPI는 1분 캐시).
"""

import logging
import re
import threading

from django.core.cache import cache
from django.db import transaction

from config import model_server

from ..models import SearchSynonym

logger = logging.getLogger(__name__)

_CACHE_KEY = "books:synonym_groups"
_CACHE_SEC = 300
TERM_MAX_LEN = 40
GROUP_MAX_TERMS = 8


class SynonymError(ValueError):
    """잘못된 동의어 입력 (화면에 그대로 보여줄 메시지)."""


# ── 정규화 · 조회 ─────────────────────────────────────────────

def normalize_terms(terms) -> list[str]:
    """"Python, 파이썬" 또는 ["Python", " 파이썬 "] → ["Python", "파이썬"] (대소문자 무시 중복 제거)."""
    if isinstance(terms, str):
        terms = terms.split(",")
    out: list[str] = []
    for t in terms or []:
        t = " ".join(str(t).split())
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t[:TERM_MAX_LEN])
    return out[:GROUP_MAX_TERMS]


def all_groups() -> list[dict]:
    """[{id, terms, source}] — 5분 캐시 (저장·삭제 시 비움)."""
    groups = cache.get(_CACHE_KEY)
    if groups is None:
        groups = [{"id": g.pk, "terms": list(g.terms), "source": g.source}
                  for g in SearchSynonym.objects.order_by("id")]
        cache.set(_CACHE_KEY, groups, _CACHE_SEC)
    return groups


def _invalidate():
    cache.delete(_CACHE_KEY)


def _index() -> dict[str, list[str]]:
    return {t.lower(): g["terms"] for g in all_groups() for t in g["terms"]}


def search_term_groups(query: str) -> list[list[str]]:
    """검색어 → [[단어와 동의어들], ...]. 그룹끼리는 AND, 그룹 안은 OR로 찾습니다.

    "python"        → [["python", "파이썬"]]
    "파이썬 입문"     → [["파이썬", "Python"], ["입문"]]
    "spring boot"   → [["spring boot", "스프링 부트"]]  (구 전체가 동의어면 통째로)
    """
    query = " ".join((query or "").split())
    if not query:
        return []
    index = _index()
    if query.lower() in index:
        return [normalize_terms([query, *index[query.lower()]])]
    return [normalize_terms([tok, *index.get(tok.lower(), ())]) for tok in re.split(r"\s+", query)]


def canonical_term(term: str) -> str:
    """동의어 묶음의 대표 표기 (묶음의 첫 표기). "파이썬" → "Python". 묶음이 없으면 공백만 정리해 그대로."""
    term = " ".join((term or "").split())
    group = _index().get(term.lower())
    return group[0] if group else term


def groups_for_text(text: str) -> list[dict]:
    """글(제목·부제·소개)에 표기 하나라도 나오는 묶음 — 도서 수정 화면의 "이 책의 검색 동의어"."""
    low = (text or "").lower()
    return [g for g in all_groups() if any(len(t) >= 2 and t.lower() in low for t in g["terms"])]


def book_text(book_list) -> str:
    return f"{book_list.title} {book_list.subtitle} {(book_list.description or '')[:1000]}"


# ── 저장 · 삭제 ───────────────────────────────────────────────

@transaction.atomic
def save_group(terms, group_id: int | None = None, source: str = SearchSynonym.Source.MANUAL) -> tuple[SearchSynonym, list[int]]:
    """묶음 저장. 다른 묶음과 표기가 겹치면 하나로 합침 → (저장된 묶음, 합쳐져 지워진 묶음 id들)."""
    terms = normalize_terms(terms)
    if len(terms) < 2:
        raise SynonymError("표기를 2개 이상 쉼표로 구분해 입력하세요. 예: Python, 파이썬")
    group = SearchSynonym.objects.select_for_update().filter(pk=group_id).first() if group_id else None
    if group_id and group is None:
        raise SynonymError("이미 삭제된 동의어입니다. 새로고침 후 다시 시도하세요.")

    lowered = {t.lower() for t in terms}
    others = [g for g in SearchSynonym.objects.select_for_update().exclude(pk=group_id or 0)
              if lowered & {t.lower() for t in g.terms}]
    if group is None and others:          # 새로 추가했는데 기존 묶음과 겹침 → 기존 묶음에 합침
        group, others = others[0], others[1:]
        terms = normalize_terms([*group.terms, *terms])
    for g in others:
        terms = normalize_terms([*terms, *g.terms])
    merged = [g.pk for g in others]
    SearchSynonym.objects.filter(pk__in=merged).delete()

    if group is None:
        group = SearchSynonym.objects.create(terms=terms, source=source)
    else:
        group.terms = terms
        if source == SearchSynonym.Source.MANUAL:
            group.source = source
        group.save()
    _invalidate()                       # 지금 비우고,
    transaction.on_commit(_invalidate)  # 커밋 전에 다른 요청이 옛 값을 다시 채웠을 수 있어 커밋 후 한 번 더
    return group, merged


def delete_group(group_id: int) -> bool:
    deleted, _ = SearchSynonym.objects.filter(pk=group_id).delete()
    _invalidate()
    return bool(deleted)


# ── AI 추출 (FastAPI /embed/classify-synonyms) ─────────────────

def suggest_synonyms(title: str, subtitle: str = "", description: str = "") -> list[list[str]]:
    """LLM이 찾은 표기 묶음 (저장하지 않음). 실패하면 []."""
    try:
        resp = model_server.post("/embed/classify-synonyms",
                                 {"title": title, "subtitle": subtitle, "description": description[:1500]}, timeout=45)
        resp.raise_for_status()
        groups = resp.json().get("groups") or []
    except Exception as exc:
        logger.warning("동의어 추출 실패 (%s): %s", title, exc)
        return []
    return [t for g in groups if len(t := normalize_terms(g)) >= 2]


def new_terms_only(groups: list[list[str]]) -> list[list[str]]:
    """이미 표에 같은 묶음이 있는 제안은 뺌 (새 표기가 하나라도 있으면 남김)."""
    index = _index()
    return [g for g in groups if any(t.lower() not in index for t in g)]


def extract_and_save(book_list) -> list[list[str]]:
    """도서의 동의어를 AI로 찾아 표에 합침 → 새로 추가·확장된 묶음들 (데이터 관리 작업·도서 추가/수정 후 실행)."""
    added = []
    for terms in new_terms_only(suggest_synonyms(book_list.title, book_list.subtitle, book_list.description)):
        group, _ = save_group(terms, source=SearchSynonym.Source.AI)
        added.append(list(group.terms))
    return added


def schedule_extract(book_list_pk: int) -> None:
    """도서 수정 후 동의어 추출을 백그라운드로 (수정 화면 응답을 LLM 호출로 막지 않음)."""
    from ..models import BookList

    def _run():
        try:
            extract_and_save(BookList.objects.get(pk=book_list_pk))
        except Exception as exc:
            logger.error("동의어 추출 오류 (book_list_pk=%s): %s", book_list_pk, exc)

    threading.Thread(target=_run, daemon=True).start()
