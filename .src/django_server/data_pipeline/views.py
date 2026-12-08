"""
데이터 관리 파이프라인 웹 인터페이스 (매니저 이상)

- GET  /pipeline/                       데이터 관리 페이지
- GET  /pipeline/books-list/            통계 카드 popover 도서 목록
- POST /pipeline/<job>/run/             작업 시작 → {"job_id"}   (전체 파이프라인은 /pipeline/run/)
- GET  /pipeline/<job>/stream/<job_id>/ 작업 진행 SSE          (전체 파이프라인은 /pipeline/stream/<job_id>/)
- POST /pipeline/stop/<job_id>/         실행 중인 작업 중단
- POST /pipeline/classify/apply/ · category/apply/   분류 미리보기 결과 반영

<job>: collect · embed · classify · year · category · kyobo (+ pipeline). 정의는 workers.JOBS,
실행기는 jobs.py, 교보문고 후보·썸네일 정리는 views_kyobo.py.
"""

import json

from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.roles import manager_required
from books.models import BookList, BookListCategory, Category

from . import jobs
from .stats import missing_category_queryset, missing_embedding_queryset, pipeline_stats
from .workers import JOBS


@manager_required
def pipeline_page(request):
    return render(request, "data_pipeline/index.html", {
        **pipeline_stats(),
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
