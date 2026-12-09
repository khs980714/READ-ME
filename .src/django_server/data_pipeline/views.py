"""
데이터 관리 파이프라인 웹 인터페이스 (매니저 이상)

- GET  /pipeline/                       데이터 관리 페이지
- GET  /pipeline/books-list/            통계 카드 popover 도서 목록
- POST /pipeline/<job>/run/             작업 시작 → {"job_id"}   (전체 파이프라인은 /pipeline/run/)
- GET  /pipeline/<job>/stream/<job_id>/ 작업 진행 SSE          (전체 파이프라인은 /pipeline/stream/<job_id>/)
- POST /pipeline/stop/<job_id>/         실행 중인 작업 중단
- GET  /pipeline/books/                 도서 선택 작업 표 (검색·상태 필터·페이지, ids=1이면 결과 전체 id)
- POST /pipeline/classify/apply/ · category/apply/   분류 미리보기 결과 반영

<job>: collect · embed · classify · year · category · scrap · synonym (+ pipeline). body.book_list_ids가 있으면 고른 도서만. 정의는 workers.JOBS,
실행기는 jobs.py, 수집 후보·썸네일 정리는 views_scrap.py.
"""

import json

from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.roles import manager_required
from books.models import Book, BookEmbedding, BookList, BookListCategory, Category
from books.services import all_groups, search_term_groups

from . import jobs
from .stats import missing_category_queryset, missing_embedding_queryset, pipeline_stats
from .workers import JOBS


@manager_required
def pipeline_page(request):
    return render(request, "data_pipeline/index.html", {
        **pipeline_stats(),
        "synonym_groups": all_groups(),
        "difficulties": BookList.Difficulty.values,   # JS 난이도 색 순서 (json_script)
    })


_BOOK_LIST_TYPES = {
    "uncollected":   lambda: BookList.objects.filter(description=""),
    "no_category":   missing_category_queryset,
    "no_difficulty": lambda: BookList.objects.exclude(description="").filter(difficulty=""),
    "no_embedding":  missing_embedding_queryset,
}
BOOK_LIST_LIMIT = 200


@manager_required
def books_list_api(request):
    """통계 카드 popover용 — 각 유형별 도서 목록 반환 (AJAX)."""
    queryset_fn = _BOOK_LIST_TYPES.get(request.GET.get("type", ""))
    if queryset_fn is None:
        return JsonResponse({"error": "올바르지 않은 type"}, status=400)

    result = []
    for bl in queryset_fn().prefetch_related("books").order_by("title")[:BOOK_LIST_LIMIT]:
        book = bl.books.filter(is_active=True).first() or bl.books.first()
        if book:
            result.append({
                "title": bl.title,
                "book_code": book.book_code,
                "url": reverse("books:detail", args=[book.pk]),
            })

    return JsonResponse({"books": result})


# ── 도서 선택 작업 표 ──────────────────────────────────────

_SELECT_STATUS = {
    "uncollected":   lambda qs: qs.filter(description=""),
    "no_category":   lambda qs: qs.exclude(description="").filter(categories__isnull=True),
    "no_difficulty": lambda qs: qs.exclude(description="").filter(difficulty=""),
    "no_embedding":  lambda qs: qs.exclude(description="").filter(has_embedding=False),
    "no_year":       lambda qs: qs.filter(publication_year__isnull=True),
}
SELECT_PAGE_SIZE = 30


def _select_queryset(request):
    qs = BookList.objects.annotate(
        has_embedding=Exists(BookEmbedding.objects.filter(book_list=OuterRef("pk"))),
    )
    for group in search_term_groups(request.GET.get("q", "")[:100]):
        cond = Q()
        for term in group:
            cond |= (Q(title__icontains=term) | Q(subtitle__icontains=term)
                     | Q(author__name__icontains=term) | Q(books__book_code__icontains=term))
        qs = qs.filter(cond)
    status_fn = _SELECT_STATUS.get(request.GET.get("status", ""))
    if status_fn:
        qs = status_fn(qs)
    return qs.distinct().order_by("title", "pk")


@manager_required
def select_books_api(request):
    """데이터 관리 '도서 선택 작업' 표 (AJAX). ids=1이면 조건에 맞는 도서 id 전체(최대 jobs.MAX_SELECTED)."""
    qs = _select_queryset(request)
    if request.GET.get("ids") == "1":
        ids = list(qs.values_list("pk", flat=True)[: jobs.MAX_SELECTED + 1])
        return JsonResponse({"ids": ids[: jobs.MAX_SELECTED], "truncated": len(ids) > jobs.MAX_SELECTED})

    page = Paginator(qs.select_related("author"), SELECT_PAGE_SIZE).get_page(request.GET.get("page"))
    items = list(page.object_list)
    codes: dict[int, str] = {}
    for bl_id, code in (Book.objects.filter(book_list__in=items)
                        .order_by("-is_active", "book_code").values_list("book_list_id", "book_code")):
        codes.setdefault(bl_id, code)
    cats: dict[int, list[str]] = {}
    for bl_id, name in BookListCategory.objects.filter(book_list__in=items).values_list("book_list_id", "category__name"):
        cats.setdefault(bl_id, []).append(name)

    return JsonResponse({
        "rows": [{
            "id": bl.pk,
            "title": bl.full_title,
            "author": bl.author.name if bl.author_id else "",
            "code": codes.get(bl.pk, ""),
            "collected": bool(bl.description),
            "difficulty": bl.difficulty,
            "categories": cats.get(bl.pk, []),
            "embedded": bl.has_embedding,
            "year": bl.publication_year,
        } for bl in items],
        "page": page.number,
        "pages": page.paginator.num_pages,
        "total": page.paginator.count,
    })


# ── 작업 시작 · 진행 스트림 · 중단 (urls.py에서 job 이름을 kwargs로 넘김) ──

@manager_required
@require_POST
def run_job(request, job: str):
    return jobs.start_job(request, JOBS[job])


def job_stream(request, job: str, job_id: str):
    """SSE 스트림 — 작업 진행 상황."""
    return JOBS[job].store.stream_response(job_id)


@manager_required
@require_POST
def stop_job(request, job_id: str):
    """실행 중인 파이프라인 작업을 중단 요청."""
    if jobs.request_cancel(job_id):
        return JsonResponse({"ok": True})
    return JsonResponse({"error": "실행 중인 작업이 없습니다."}, status=404)


# ── 분류 미리보기 결과 반영 ─────────────────────────────────────

@manager_required
@require_POST
def classify_apply(request):
    """선택된 분류 결과를 DB에 반영한다."""
    data = json.loads(request.body)
    items = data.get("items", [])
    applied = 0
    for item in items:
        bl_id = item.get("book_list_id")
        diff = item.get("difficulty")
        if not bl_id or diff not in BookList.Difficulty.values:
            continue
        BookList.objects.filter(pk=bl_id).update(difficulty=diff)
        applied += 1
    return JsonResponse({"ok": True, "applied": applied})


@manager_required
@require_POST
def category_apply(request):
    """선택된 카테고리 분류 결과를 DB에 반영한다."""
    data = json.loads(request.body)
    items = data.get("items", [])
    applied = 0
    for item in items:
        bl_id = item.get("book_list_id")
        category_names = item.get("categories", [])
        if not bl_id or not category_names:
            continue
        try:
            bl = BookList.objects.get(pk=bl_id)
            bl.categories.clear()
            for name in category_names:
                cat, _ = Category.objects.get_or_create(name=name)
                BookListCategory.objects.get_or_create(book_list=bl, category=cat)
            applied += 1
        except BookList.DoesNotExist:
            continue
    return JsonResponse({"ok": True, "applied": applied})
