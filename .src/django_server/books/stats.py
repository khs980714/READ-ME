"""통계 페이지(/stats/) 집계 — 카테고리·난이도·출판사·기술 스택.

기술 스택 키워드 정의는 stats_keywords.py, 화면은 templates/books/stats.html + static/js/stats.js.
"""

from django.core.cache import cache
from django.db.models import Count, Q

from .models import BookList, BookListCategory, Category, Publisher
from .stats_keywords import TECH_KEYWORDS

_STATS_CACHE_KEY = "books:stats_data_v2"
_STATS_CACHE_TTL = 300  # 5분
TECH_BOOKS_LIMIT = 50   # 기술 스택 클릭 시 보여줄 최대 도서 수


def matching_queryset(includes: list[str], excludes: list[str]):
    """제목에 includes 중 하나 이상을 포함하고 excludes는 모두 제외하는 BookList 쿼리셋."""
    include_q = Q()
    for kw in includes:
        include_q |= Q(title__icontains=kw)
    qs = BookList.objects.filter(include_q)
    for ex in excludes:
        qs = qs.exclude(title__icontains=ex)
    return qs


def build_stack_data() -> dict:
    """카테고리별 기술 스택 키워드 카운트. PostgreSQL ILIKE 매칭."""
    result = {}
    for cat_name, tech_map in TECH_KEYWORDS.items():
        entries = []
        for tech, (includes, excludes) in tech_map.items():
            cnt = matching_queryset(includes, excludes).count()
            if cnt > 0:
                entries.append({"name": tech, "count": cnt})
        result[cat_name] = sorted(entries, key=lambda x: -x["count"])
    return result


def tech_books(cat: str, tech: str) -> dict:
    """기술 스택 하나에 해당하는 도서 목록 {books, total, tech}."""
    cat_map = TECH_KEYWORDS.get(cat, {})
    if tech not in cat_map:
        return {"books": [], "total": 0, "tech": tech}
    includes, excludes = cat_map[tech]
    qs = matching_queryset(includes, excludes)
    total = qs.count()
    books = list(qs.order_by("title").values("id", "title", "difficulty")[:TECH_BOOKS_LIMIT])
    return {"books": books, "total": total, "tech": tech}


def stats_data() -> dict:
    """통계 화면 전체 데이터 (5분 캐시)."""
    data = cache.get(_STATS_CACHE_KEY)
    if data is not None:
        return data

    unique_books = BookList.objects.count()
    assign_total = BookListCategory.objects.count()

    # 카테고리별 도서 수
    cat_counts = dict(
        Category.objects.annotate(cnt=Count("book_lists"))
        .order_by("-cnt")
        .values_list("name", "cnt")
    )

    # 난이도 분포
    diff_counts = {
        row["difficulty"]: row["cnt"]
        for row in BookList.objects
        .filter(difficulty__in=BookList.Difficulty.values)
        .values("difficulty")
        .annotate(cnt=Count("id"))
    }

    # 출판사 Top 8
    pub_top = list(
        Publisher.objects.annotate(cnt=Count("book_lists"))
        .order_by("-cnt")[:8]
        .values_list("name", "cnt")
    )

    # 카테고리 × 난이도 교차
    heat_raw = (
        BookListCategory.objects
        .filter(book_list__difficulty__in=BookList.Difficulty.values)
        .values("category__name", "book_list__difficulty")
        .annotate(cnt=Count("id"))
    )
    heat_data: dict[str, dict] = {}
    for row in heat_raw:
        cname = row["category__name"]
        diff  = row["book_list__difficulty"]
        heat_data.setdefault(cname, dict.fromkeys(BookList.Difficulty.values, 0))
        heat_data[cname][diff] = row["cnt"]

    # 상위 카테고리
    top_cat = max(cat_counts.items(), key=lambda x: x[1]) if cat_counts else ("—", 0)

    result = {
        "summary": {
            "unique_books": unique_books,
            "assign_total": assign_total,
            "avg_per_book": round(assign_total / unique_books, 2) if unique_books else 0,
            "top_cat": {"name": top_cat[0], "count": top_cat[1]},
        },
        "cat_counts":  cat_counts,
        "stack_data":  build_stack_data(),
        "diff_counts": diff_counts,
        "pub_top":     pub_top,
        "heat_data":   heat_data,
    }
    cache.set(_STATS_CACHE_KEY, result, _STATS_CACHE_TTL)
    return result
