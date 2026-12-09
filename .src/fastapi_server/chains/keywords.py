"""한·영 기술 용어 동의어 — 키워드 조회·목차 매칭에서 양쪽 표기를 모두 찾기 위해 사용.

동의어 표는 DB search_synonyms(Django 도서 관리·데이터 관리 화면에서 편집)를 1분 캐시로 읽습니다.
DB를 읽지 못하면 아래 _GROUPS(초기값과 같은 내장 표)를 씁니다.

분석기는 "장고"→"Django"처럼 영문으로 정규화하지만, 도서 제목·목차에는
"점프 투 장고", "코랩과 주피터 노트북"처럼 한글 표기가 많습니다.
질문 정규화(normalize_question)도 여기에 둡니다.
"""

import logging
import re
import threading
import time

_GROUPS: list[tuple[str, ...]] = [
    ("Django", "장고"), ("Python", "파이썬"), ("Java", "자바"), ("JavaScript", "자바스크립트"),
    ("TypeScript", "타입스크립트"), ("React", "리액트"), ("Vue", "뷰"), ("Spring", "스프링"),
    ("Spring Boot", "스프링 부트"), ("Docker Compose", "도커 컴포즈"), ("Kotlin", "코틀린"), ("Docker", "도커"),
    ("Kubernetes", "쿠버네티스"), ("Linux", "리눅스"), ("Git", "깃"), ("GitHub", "깃허브"),
    ("Colab", "코랩"), ("Jupyter", "주피터"), ("Lambda", "람다"), ("AWS", "아마존 웹 서비스"),
    ("Node.js", "노드"), ("Flask", "플라스크"), ("FastAPI", "패스트API"),
    ("MySQL", "마이SQL"), ("Oracle", "오라클"), ("Redis", "레디스"), ("Kafka", "카프카"),
    ("Pandas", "판다스"), ("NumPy", "넘파이"), ("TensorFlow", "텐서플로"),
    ("PyTorch", "파이토치"), ("Algorithm", "알고리즘"), ("Network", "네트워크"),
    ("정보처리기사", "정처기"), ("C++", "씨쁠쁠"), ("Go", "고랭"),
]
logger = logging.getLogger(__name__)
SYNONYM_CACHE_SEC = 60


def _build_index(groups) -> dict[str, tuple[str, ...]]:
    index: dict[str, tuple[str, ...]] = {}
    for g in groups:
        g = tuple(w for w in g if w)
        for w in g:
            index[w.lower()] = g
    return index


_cache = {"at": float("-inf"), "index": _build_index(_GROUPS)}
_cache_lock = threading.Lock()


def _index() -> dict[str, tuple[str, ...]]:
    """DB 동의어 표 (1분마다 다시 읽음). 실패하면 직전 값(처음엔 내장 표) 유지."""
    now = time.monotonic()
    if now - _cache["at"] < SYNONYM_CACHE_SEC:
        return _cache["index"]
    with _cache_lock:
        if now - _cache["at"] >= SYNONYM_CACHE_SEC:
            _cache["at"] = now
            try:
                from db import fetch_synonym_groups
                groups = fetch_synonym_groups()
                if groups:
                    _cache["index"] = _build_index(groups)
            except Exception as exc:
                logger.warning("동의어 표 조회 실패 — 이전 값 사용: %s", exc)
    return _cache["index"]


def expand_terms(terms: list[str], max_terms: int = 10) -> list[str]:
    """키워드 + 동의어 (대소문자 무시 중복 제거, 순서 유지)."""
    out: list[str] = []
    seen: set[str] = set()
    for t in terms:
        t = (t or "").strip()
        if not t:
            continue
        for w in (t, *_index().get(t.lower(), ())):
            if w.lower() not in seen:
                seen.add(w.lower())
                out.append(w)
    return out[:max_terms]


# 제목 줄임말 (book_detail · compare 의 제목 매칭용)
TITLE_ABBREVIATIONS: dict[str, str] = {
    "혼공": "혼자 공부하는",
    "이펙티브자바": "이펙티브 자바",
    "정처기": "정보처리기사",
}


def expand_title(title: str) -> str:
    for short, full in TITLE_ABBREVIATIONS.items():
        if title.startswith(short) and not title.startswith(full):
            return full + title[len(short):]
    return title


_TITLE_STOPWORDS = {"책", "도서", "이라는", "라는", "시리즈"}


def title_token_groups(title: str) -> list[list[str]]:
    """제목 → 단어별 동의어 묶음. 예) "생활코딩 리액트" → [["생활코딩"], ["리액트", "React"]]"""
    groups: list[list[str]] = []
    for tok in expand_title(title).replace("!", " ").replace(":", " ").split():
        if tok in _TITLE_STOPWORDS or len(tok) < 2:
            continue
        groups.append(expand_terms([tok], max_terms=4))
    return groups[:5]


_ASCII_ALPHA_RE = re.compile(r'[a-zA-Z]+')


def normalize_question(text: str) -> str:
    """영문자를 모두 대문자로 변환합니다.

    임베딩·LLM 입력 전에 적용하여 'aws'/'AWS'/'Aws' 간 유사도 편차를 제거합니다.
    한글·숫자·특수문자는 그대로 유지됩니다.

    예) "aws 도서 조회해줘"  → "AWS 도서 조회해줘"
        "파이썬 django 책"  → "파이썬 DJANGO 책"
    """
    return _ASCII_ALPHA_RE.sub(lambda m: m.group().upper(), text)
