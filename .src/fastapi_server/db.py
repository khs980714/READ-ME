"""
PostgreSQL 연결 (psycopg2 + pgvector)

변경 이력:
- ThreadedConnectionPool 도입: 요청마다 새 커넥션 생성·폐기 비용 제거
- asyncio.to_thread 래퍼: 동기 psycopg2 호출이 이벤트 루프를 블로킹하지 않도록 분리
- vector_search / vector_search_by_difficulty 통합: 공개 async API를 vector_search(difficulty=None) 하나로 병합
- @_in_thread 데코레이터: 동기 함수 + async 래퍼 쌍(7개)을 함수 하나로 통합
"""

import asyncio
import functools
import re
from contextlib import contextmanager

import psycopg2
import psycopg2.pool
from pgvector.psycopg2 import register_vector

from config import settings
from constants import LEVELS

# ── 커넥션 풀 ───────────────────────────────────────────────────
# minconn=3: 항상 대기 중인 커넥션 유지 (첫 요청 지연 최소화)
# maxconn=15: locust 부하 테스트 기반 조정 (동시 요청 최대치)
#   - /chat/message: 평균 ~2 req/s, 피크 시 동시 처리 고려
#   - /chat/message/stream: heavy 시나리오 ~1.2 req/s
#   - uvicorn worker 기본 1개 기준, 스레드 풀 여유분 포함
_pool: psycopg2.pool.ThreadedConnectionPool | None = None


def get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    """커넥션 풀 (처음 호출 시 생성). main.py lifespan에서 미리 만들어 첫 요청 지연을 없앱니다."""
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=3,
            maxconn=15,
            dsn=settings.DATABASE_URL,
        )
    return _pool


def close_pool() -> None:
    """서버 종료 시 커넥션 풀을 해제합니다 (main.py의 lifespan에서 호출)."""
    global _pool
    if _pool is not None:
        _pool.closeall()
        _pool = None


@contextmanager
def get_conn():
    """풀에서 커넥션을 대여하고 반납하는 컨텍스트 매니저."""
    pool = get_pool()
    conn = pool.getconn()
    register_vector(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


# ── 공개 쿼리 함수 ─────────────────────────────────────────────
# 함수 본문은 동기 psycopg2 코드이고, @_in_thread가 asyncio.to_thread로 감싸
# **호출하는 쪽에서는 모두 await 하는 async 함수**가 됩니다 (이벤트 루프 블로킹 방지).


def _in_thread(sync_fn):
    @functools.wraps(sync_fn)
    async def wrapper(*args, **kwargs):
        return await asyncio.to_thread(sync_fn, *args, **kwargs)
    return wrapper


_VECTOR_SEARCH_SQL = """
    SELECT
        bl.id,
        bl.title,
        bl.difficulty,
        bl.thumbnail_url,
        1 - (be.embedding <=> %s::vector) AS score,
        bl.publication_year,
        bl.edition,
        (SELECT b.book_code FROM books b WHERE b.book_list_id = bl.id AND b.is_active = true ORDER BY b.book_code LIMIT 1) AS book_code
    FROM book_embeddings be
    JOIN book_list bl ON bl.id = be.book_list_id
    WHERE EXISTS (
        SELECT 1 FROM books b
        WHERE b.book_list_id = bl.id AND b.is_active = true
    )
      AND 1 - (be.embedding <=> %s::vector) >= %s
      {difficulty_filter}
      {category_filter}
    ORDER BY score DESC
    LIMIT %s
"""

_CATEGORY_FILTER_SQL = """AND EXISTS (
        SELECT 1 FROM book_list_categories blc
        JOIN categories c ON c.id = blc.category_id
        WHERE blc.book_list_id = bl.id AND c.name = %s
    )"""


def _rows_to_dicts(rows) -> list[dict]:
    return [
        {
            "book_list_id":     r[0],
            "title":            r[1],
            "difficulty":       r[2],
            "thumbnail_url":    r[3],
            "score":            float(r[4]),
            "publication_year": r[5],
            "edition":          r[6] or "",
            "book_code":        r[7] or f"D-{r[0]:03d}",
        }
        for r in rows
    ]


# 제목/설명에서 연도를 추출하기 위한 패턴 (2020~2039 범위)
_YEAR_RE = re.compile(r"20[2-3]\d")


def _make_sort_key(is_certification: bool = False):
    """정렬 키 팩토리. 항상 (primary, secondary) 튜플을 반환합니다.

    자격증 쿼리 (is_certification=True):
      연도를 1차 키로 사용 → 최신 출판 도서가 점수와 무관하게 항상 앞에 위치.
      같은 연도 내에서는 순수 코사인 유사도(score) 순으로 정렬.
        primary  = publication_year (0 → 연도 미상, 가장 낮은 우선순위)
        secondary = score

    일반 쿼리 (is_certification=False):
      연도 보정 없이 순수 코사인 유사도(score)만 사용.
        primary  = 0 (고정)
        secondary = score
    """
    def _key(book: dict) -> tuple:
        score = book["score"]

        if is_certification:
            year = book.get("publication_year")
            if not year:
                match = _YEAR_RE.search(book["title"])
                if match:
                    year = int(match.group())
            return (year or 0, score)
        else:
            return (0, score)

    return _key


@_in_thread
def vector_search(
    query_embedding: list[float],
    threshold: float,
    limit: int,
    difficulty: str | None = None,
    is_certification: bool = False,
    category: str | None = None,
) -> list[dict]:
    """코사인 유사도 기반 도서 벡터 검색. difficulty/category 지정 시 필터 적용."""
    difficulty_filter = "AND bl.difficulty = %s" if difficulty else ""
    category_filter = _CATEGORY_FILTER_SQL if category else ""
    sql = _VECTOR_SEARCH_SQL.format(
        difficulty_filter=difficulty_filter,
        category_filter=category_filter,
    )

    params: list = [query_embedding, query_embedding, threshold]
    if difficulty:
        params.append(difficulty)
    if category:
        params.append(category)
    params.append(limit)

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    books = _rows_to_dicts(rows)
    # 유사도 점수 기준으로 먼저 가져온 뒤, 최신 연도 + 개정판 우선 재정렬
    return sorted(books, key=_make_sort_key(is_certification), reverse=True)


@_in_thread
def upsert_embedding(book_list_id: int, embedding: list[float]) -> None:
    """book_embeddings upsert."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO book_embeddings (book_list_id, embedding)
                VALUES (%s, %s::vector)
                ON CONFLICT (book_list_id)
                DO UPDATE SET embedding = EXCLUDED.embedding, updated_at = NOW()
                """,
                (book_list_id, embedding),
            )



# ── 키워드 검색 / 직접 조회 / 후보 컨텍스트 ─────────────────────────

_ACTIVE_EXISTS = "EXISTS (SELECT 1 FROM books b WHERE b.book_list_id = bl.id AND b.is_active = true)"


def escape_like(value: str) -> str:
    """ILIKE 패턴의 와일드카드(%, _)와 이스케이프 문자를 리터럴로 취급하도록 이스케이프."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# 난이도 순서 정렬용 CASE 절 — 코드 상수에서 만들므로 SQL 주입 위험 없음
_LEVEL_CASE = " ".join(f"WHEN '{lv}' THEN {i}" for i, lv in enumerate(LEVELS))

_KEYWORD_SEARCH_SQL = f"""
    SELECT bl.id
    FROM book_list bl
    WHERE {_ACTIVE_EXISTS}
      AND (
            bl.title ILIKE %(p)s
         OR bl.subtitle ILIKE %(p)s
         OR EXISTS (
              SELECT 1 FROM book_list_categories blc JOIN categories c ON c.id = blc.category_id
              WHERE blc.book_list_id = bl.id AND c.name ILIKE %(p)s
            )
      )
    ORDER BY
      CASE bl.difficulty {_LEVEL_CASE} ELSE {len(LEVELS)} END,
      bl.publication_year DESC NULLS LAST, bl.title
"""


@_in_thread
def keyword_search(keyword: str) -> list[int]:
    """제목·부제·카테고리명 ILIKE 검색 → book_list_id 목록 (난이도·최신순)."""
    pattern = f"%{escape_like(keyword)}%"
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_KEYWORD_SEARCH_SQL, {"p": pattern})
            return [r[0] for r in cur.fetchall()]


_CATEGORY_BOOKS_SQL = f"""
    SELECT bl.id
    FROM book_list bl
    WHERE {_ACTIVE_EXISTS}
      AND EXISTS (
            SELECT 1 FROM book_list_categories blc JOIN categories c ON c.id = blc.category_id
            WHERE blc.book_list_id = bl.id AND c.name = %(name)s
      )
    ORDER BY
      CASE bl.difficulty {_LEVEL_CASE} ELSE {len(LEVELS)} END,
      bl.publication_year DESC NULLS LAST, bl.title, bl.id
"""


@_in_thread
def active_book_ids() -> list[int]:
    """비치 중인 모든 도서의 book_list_id."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT bl.id FROM book_list bl WHERE {_ACTIVE_EXISTS} ORDER BY bl.id")
            return [r[0] for r in cur.fetchall()]


def fetch_synonym_groups() -> list[list[str]]:
    """검색 동의어 묶음 (Django가 관리하는 search_synonyms). 동기 함수 — chains/keywords.py가 TTL 캐시로 호출."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT terms FROM search_synonyms")
            return [[str(t) for t in r[0]] for r in cur.fetchall() if isinstance(r[0], list)]


def fetch_dev_settings(prefix: str) -> dict:
    """개발자 페이지 설정 (Django devtools.DevSetting). 동기 함수 — model_config.py가 TTL 캐시로 호출."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT key, value FROM dev_settings WHERE key LIKE %s", (escape_like(prefix) + "%",))
            return dict(cur.fetchall())


@_in_thread
def category_book_ids(name: str) -> list[int]:
    """카테고리(정확히 일치)에 속한 비치 도서 → book_list_id 목록 (난이도·최신순, 항상 같은 순서)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_CATEGORY_BOOKS_SQL, {"name": name})
            return [r[0] for r in cur.fetchall()]


@_in_thread
def find_by_codes(codes: list[str]) -> list[int]:
    """도서 코드(D-001 등) → book_list_id. 같은 책의 다른 코드는 하나로 합침."""
    if not codes:
        return []
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (book_list_id) book_list_id, book_code FROM books "
                "WHERE upper(book_code) = ANY(%s) AND is_active = true ORDER BY book_list_id, book_code",
                ([c.upper() for c in codes],),
            )
            found = {code.upper(): bl_id for bl_id, code in cur.fetchall()}
    # 질문에 나온 순서 유지
    out: list[int] = []
    for c in codes:
        bl_id = found.get(c.upper())
        if bl_id and bl_id not in out:
            out.append(bl_id)
    return out


@_in_thread
def find_by_title(token_groups: list[list[str]], limit: int = 5) -> list[int]:
    """단어(동의어 묶음)가 모두 들어간 제목 → book_list_id 목록 (공백·대소문자 무시, 짧은 제목 우선).

    token_groups의 각 그룹(동의어 묶음) 중 하나 이상이 모두 제목에 들어 있는 도서.
    """
    groups = [[ "".join(t.lower().split()) for t in g if len("".join(t.split())) >= 2] for g in token_groups]
    groups = [g for g in groups if g]
    if not groups:
        return []
    conds, params = [], []
    for g in groups:
        conds.append("(" + " OR ".join(["_t LIKE %s"] * len(g)) + ")")
        params.extend(f"%{escape_like(t)}%" for t in g)
    sql = f"""
        SELECT id FROM (
            SELECT bl.id, bl.title, bl.publication_year,
                   replace(lower(bl.title || coalesce(bl.subtitle, '')), ' ', '') AS _t
            FROM book_list bl WHERE {_ACTIVE_EXISTS}
        ) x
        WHERE {" AND ".join(conds)}
        ORDER BY length(title), publication_year DESC NULLS LAST
        LIMIT %s
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (*params, limit))
            return [r[0] for r in cur.fetchall()]


@_in_thread
def toc_candidates(terms: list[str], limit: int = 40) -> list[tuple[int, str]]:
    """목차에 terms 중 하나라도 포함된 도서 (book_list_id, toc)."""
    if not terms:
        return []
    patterns = [f"%{escape_like(t)}%" for t in terms]
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT bl.id, bl.toc FROM book_list bl
                WHERE {_ACTIVE_EXISTS} AND bl.toc <> '' AND bl.toc ILIKE ANY(%s)
                ORDER BY bl.publication_year DESC NULLS LAST
                LIMIT %s
                """,
                (patterns, limit),
            )
            return cur.fetchall()


_CONTEXT_SQL = """
    SELECT
        bl.id, bl.title, bl.subtitle, bl.edition, bl.difficulty, bl.publication_year,
        left(bl.description, %(desc_len)s),
        CASE WHEN %(with_toc)s THEN bl.toc ELSE '' END,
        coalesce((SELECT array_agg(c.name ORDER BY c.name) FROM book_list_categories blc
                  JOIN categories c ON c.id = blc.category_id WHERE blc.book_list_id = bl.id), '{}'),
        (SELECT count(*) FROM books b WHERE b.book_list_id = bl.id AND b.is_active = true)
    FROM book_list bl
    WHERE bl.id = ANY(%(ids)s)
"""


@_in_thread
def fetch_book_context(ids: list[int], desc_len: int = 300, with_toc: bool = False) -> dict[int, dict]:
    """LLM 후보 컨텍스트용 도서 정보 (소개 앞부분·카테고리·비치 권수, 선택적으로 목차)."""
    if not ids:
        return {}
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(_CONTEXT_SQL, {"ids": list(ids), "desc_len": desc_len, "with_toc": with_toc})
            rows = cur.fetchall()
    out = {}
    for r in rows:
        if not r[9]:  # 활성 소장본 없음
            continue
        out[r[0]] = {
            "book_list_id": r[0], "title": r[1], "subtitle": r[2] or "", "edition": r[3] or "",
            "difficulty": r[4] or "미분류", "publication_year": r[5],
            "description": " ".join((r[6] or "").split()), "toc": r[7] or "",
            "categories": list(r[8] or []), "copies": int(r[9]),
        }
    return out
