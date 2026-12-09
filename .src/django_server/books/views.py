import json
import logging

from django.contrib import messages
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Case, IntegerField, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.roles import manager_required

from . import stats
from .models import Book, BookList, Category
from .services import (
    assign_book_list_fields,
    auto_classify_book,
    collect_book_data,
    create_book_list,
    extract_book_form,
    find_duplicate_booklist,
    get_author_publisher,
    initial_form_data,
    link_codes,
    parse_book_codes,
    parse_code_query,
    relink_book,
    SynonymError,
    book_text,
    delete_group,
    groups_for_text,
    new_terms_only,
    save_group,
    search_term_groups,
    suggest_synonyms,
    save_thumbnail,
    schedule_embedding_refresh,
    schedule_extract,
    scrape_from_url,
    start_bulk_thumbnail_refresh,
)

# 카테고리 목록 캐시 TTL (초) — 카테고리는 거의 변하지 않으므로 10분 캐시
_CATEGORY_CACHE_KEY = "books:all_categories"
_CATEGORY_CACHE_TTL = 600

logger = logging.getLogger(__name__)


# 매니저 이상(매니저·관리자)만 접근 — 역할 정의는 accounts/roles.py
_staff_required = manager_required


def book_list(request):
    qs = (
        Book.objects.filter(is_active=True)
        .select_related("book_list__publisher", "book_list__author")
        .prefetch_related("book_list__categories")
    )

    query = request.GET.get("q", "").strip()
    difficulty = request.GET.get("difficulty", "")
    category_id = request.GET.get("category", "")
    # 여러 도서 코드("D-021~D-023, D-090") → 그 코드만, 입력 순서대로 (챗봇 "도서 목록에서 더 보기"도 이 형식)
    codes = parse_code_query(query)

    if codes:
        qs = qs.filter(book_code__in=codes).order_by(
            Case(*[When(book_code=c, then=pos) for pos, c in enumerate(codes)], output_field=IntegerField()),
        )
    elif query:
        # 단어마다 한·영 동의어까지 (python → 파이썬도). 단어끼리는 AND
        for words in search_term_groups(query):
            cond = Q()
            for w in words:
                cond |= (Q(book_list__title__icontains=w) | Q(book_list__subtitle__icontains=w)
                         | Q(book_list__edition__icontains=w) | Q(book_list__author__name__icontains=w)
                         | Q(book_code__icontains=w))
            qs = qs.filter(cond)
        qs = qs.distinct()
    if difficulty == "미분류":
        qs = qs.filter(book_list__difficulty="")
    elif difficulty:
        qs = qs.filter(book_list__difficulty=difficulty)
    if category_id:
        qs = qs.filter(book_list__categories__id=category_id)

    categories = cache.get(_CATEGORY_CACHE_KEY)
    if categories is None:
        categories = list(Category.objects.all())
        cache.set(_CATEGORY_CACHE_KEY, categories, _CATEGORY_CACHE_TTL)
    difficulties = BookList.Difficulty.choices

    # 검색 결과 없을 때 카테고리 제안 목록 제공
    suggested_categories = []
    if not qs.exists() and (query or difficulty or category_id):
        suggested_categories = categories[:8]

    return render(request, "books/list.html", {
        "books": qs,
        "query": query,
        "selected_difficulty": difficulty,
        "selected_category": category_id,
        "categories": categories,
        "difficulties": difficulties,
        "suggested_categories": suggested_categories,
    })


def book_detail(request, pk):
    book = get_object_or_404(
        Book.objects.select_related("book_list__publisher", "book_list__author")
        .prefetch_related("book_list__categories"),
        pk=pk,
        is_active=True,
    )
    return render(request, "books/detail.html", {"book": book})


# ── 도서 관리 (staff 전용) ─────────────────────────────────────

@_staff_required
def book_manage(request):
    q = request.GET.get("q", "").strip()
    qs = (
        Book.objects.select_related("book_list__publisher", "book_list__author")
        .order_by("book_code")
    )
    if q:
        qs = qs.filter(
            Q(book_list__title__icontains=q)
            | Q(book_list__edition__icontains=q)
            | Q(book_list__author__name__icontains=q)
            | Q(book_code__icontains=q)
        ).distinct()

    return render(request, "books/manage.html", {
        "books": qs,
        "query": q,
    })


@_staff_required
def book_add(request):
    categories = Category.objects.all()
    difficulties = BookList.Difficulty.choices
    error = None
    form_data = {}
    duplicate_book_list = None
    duplicate_books = []

    if request.method == "POST":
        form_data = request.POST
        book_codes = parse_book_codes(request.POST.get("book_code", "").strip())
        fields = extract_book_form(request)

        if not book_codes or not all([fields["title"], fields["author_name"], fields["publisher_name"]]):
            error = "도서 코드, 도서명, 저자, 출판사는 필수 항목입니다."
        elif existing_codes := list(Book.objects.filter(book_code__in=book_codes).values_list("book_code", flat=True)):
            error = f"이미 존재하는 도서 코드입니다: {', '.join(existing_codes)}"
        else:
            codes_label = ", ".join(book_codes)
            try:
                author, publisher = get_author_publisher(fields)
                # 동일한 (title, edition, author, publisher) BookList가 있으면 → 경고 후 확인 시 연결
                existing_bl = find_duplicate_booklist(fields["title"], fields["edition"], author, publisher)
                if existing_bl and not fields["confirm_link"]:
                    duplicate_book_list = existing_bl
                    duplicate_books = list(existing_bl.books.all())
                elif existing_bl:
                    with transaction.atomic():
                        link_codes(existing_bl, book_codes, fields["is_active"])
                    messages.success(
                        request,
                        f"도서 [{codes_label}] {fields['title']} 이(가) 기존 도서로 연결되어 추가되었습니다.",
                    )
                    return redirect("books:manage")
                else:
                    # 미선택 항목은 도서 소개가 있을 때 서버(LLM)가 자동 분류
                    difficulty, category_ids = auto_classify_book(
                        fields["title"], fields["description"], fields["difficulty"],
                        fields["category_ids"], difficulties,
                    )
                    book_list = create_book_list(fields, author, publisher, difficulty, category_ids, book_codes)
                    if fields["thumbnail_url"] and not book_list.thumbnail:
                        if save_thumbnail(book_list, fields["thumbnail_url"]):
                            book_list.save(update_fields=["thumbnail"])
                    messages.success(request, f"도서 [{codes_label}] {fields['title']} 이(가) 추가되었습니다.")
                    return redirect("books:manage")

            except IntegrityError:
                error = f"도서 코드 처리 중 중복 오류가 발생했습니다: {codes_label}"
            except Exception:
                logger.exception("도서 추가 중 오류 (book_codes=%s)", book_codes)
                error = "도서 추가 중 오류가 발생했습니다. 입력값을 확인한 뒤 다시 시도해주세요."

    return render(request, "books/manage_form.html", {
        "mode": "add",
        "synonym_groups": [],
        "book_list": None,
        "selected_category_ids": set(),
        "categories": categories,
        "difficulties": difficulties,
        "error": error,
        "form_data": form_data,
        "duplicate_book_list": duplicate_book_list,
        "duplicate_books": duplicate_books,
    })


@_staff_required
def book_edit(request, pk):
    book = get_object_or_404(
        Book.objects.select_related("book_list__publisher", "book_list__author")
        .prefetch_related("book_list__categories"),
        pk=pk,
    )
    book_list = book.book_list
    categories = Category.objects.all()
    difficulties = BookList.Difficulty.choices
    selected_category_ids = set(book_list.categories.values_list("id", flat=True))
    error = None
    duplicate_book_list = None
    duplicate_books = []
    form_data = initial_form_data(book_list)

    if request.method == "POST":
        form_data = request.POST
        fields = extract_book_form(request)
        category_ids = fields["category_ids"]

        if not all([fields["title"], fields["author_name"], fields["publisher_name"]]):
            error = "도서명, 저자, 출판사는 필수 항목입니다."
        else:
            try:
                prev_title         = book_list.title
                prev_description   = book_list.description
                prev_thumbnail_url = book_list.thumbnail_url

                author, publisher = get_author_publisher(fields)
                # 동일한 (title, edition, author, publisher)를 가진 다른 BookList가 있으면 → 경고 후 확인 시 옮김
                existing_bl = find_duplicate_booklist(
                    fields["title"], fields["edition"], author, publisher, exclude_pk=book_list.pk
                )
                if existing_bl and not fields["confirm_link"]:
                    duplicate_book_list = existing_bl
                    duplicate_books = list(existing_bl.books.all())
                    selected_category_ids = set(int(i) for i in category_ids if i)
                elif existing_bl:
                    relink_book(book, existing_bl, fields["is_active"], category_ids)
                    messages.success(
                        request,
                        f"도서 [{book.book_code}]이(가) 기존 도서 '{existing_bl.full_title}'로 연결되었습니다.",
                    )
                    return redirect("books:manage")
                else:
                    # 미선택 항목은 도서 소개가 있을 때 서버(LLM)가 자동 분류
                    difficulty, category_ids = auto_classify_book(
                        fields["title"], fields["description"], fields["difficulty"],
                        category_ids, difficulties,
                    )

                    # 썸네일: model.save() 전에 처리해 파일 경로를 한 번의 save()로 함께 저장
                    if fields["thumbnail_url"] and fields["thumbnail_url"] != prev_thumbnail_url:
                        if book_list.thumbnail:
                            book_list.thumbnail.delete(save=False)
                        save_thumbnail(book_list, fields["thumbnail_url"])

                    assign_book_list_fields(book_list, fields, author, publisher, difficulty)
                    book_list.save()  # thumbnail 파일 경로 포함 전체 저장
                    book_list.categories.set(Category.objects.filter(id__in=category_ids))
                    book.is_active = fields["is_active"]
                    book.save()

                    # 제목 또는 설명이 바뀌고 설명이 있으면 임베딩 재생성
                    needs_reembed = (
                        (fields["title"] != prev_title or fields["description"] != prev_description)
                        and bool(fields["description"])
                    )
                    saved_msg = f"도서 [{book.book_code}] {fields['title']} 이(가) 수정되었습니다."
                    if needs_reembed:
                        schedule_embedding_refresh(book_list.pk)
                        schedule_extract(book_list.pk)   # 바뀐 제목·소개로 검색 동의어도 AI가 다시 찾음
                        saved_msg += " 임베딩 재생성과 검색 동의어 추출이 백그라운드에서 진행됩니다."
                    messages.success(request, saved_msg)
                    return redirect("books:manage")

            except Exception:
                logger.exception("도서 수정 중 오류 (pk=%s)", pk)
                error = "도서 수정 중 오류가 발생했습니다. 입력값을 확인한 뒤 다시 시도해주세요."

        if not duplicate_book_list:
            selected_category_ids = set(int(i) for i in category_ids if i)

    return render(request, "books/manage_form.html", {
        "mode": "edit",
        "synonym_groups": groups_for_text(book_text(book_list)),
        "book": book,
        "book_list": book_list,
        "form_data": form_data,
        "categories": categories,
        "difficulties": difficulties,
        "selected_category_ids": selected_category_ids,
        "error": error,
        "duplicate_book_list": duplicate_book_list,
        "duplicate_books": duplicate_books,
    })


# ── 썸네일 일괄 갱신 ─────────────────────────────────────────

@_staff_required
@require_POST
def book_sync_thumbnails(request):
    """thumbnail_url 기반 썸네일 일괄 갱신 (AJAX) — 백그라운드 실행.

    thumbnail_url이 있는 모든 BookList의 이미지를 재다운로드하여 저장합니다.
    링크가 없는 BookList는 건드리지 않습니다.
    """
    started, total = start_bulk_thumbnail_refresh()
    if not started:
        return JsonResponse({"ok": False, "message": "이미 갱신이 진행 중입니다."})
    return JsonResponse({
        "ok": True,
        "message": f"총 {total}권의 썸네일 갱신이 백그라운드에서 시작되었습니다.",
        "total": total,
    })


@_staff_required
@require_POST
def book_collect(request, pk):
    """개별 도서 데이터 수집 (AJAX). force=true이면 기존 데이터 덮어쓰기."""
    book = get_object_or_404(Book, pk=pk)
    try:
        body = json.loads(request.body or "{}")
    except Exception:
        body = {}
    force = body.get("force", False)

    try:
        result = collect_book_data(book.book_list, force=force)
        return JsonResponse({"ok": True, **result})
    except Exception as exc:
        logger.error("book_collect 오류 (pk=%s): %s", pk, exc)
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)


@_staff_required
@require_POST
def book_scrape_url(request):
    """링크로 도서 정보 수집 (수정 폼 AJAX용).

    Request JSON: {"url": "https://..."}
    Response JSON:
        {"status": "ok", "data": {...}}
        {"status": "unsupported"}
        {"status": "error", "message": "..."}
    """
    try:
        body = json.loads(request.body or "{}")
    except Exception:
        return JsonResponse({"status": "error", "message": "잘못된 요청입니다."}, status=400)

    url = body.get("url", "").strip()
    if not url:
        return JsonResponse({"status": "error", "message": "URL을 입력해주세요."}, status=400)

    result = scrape_from_url(url)
    return JsonResponse(result)


@_staff_required
@require_POST
def book_apply_thumbnail(request, pk):
    """썸네일 URL 즉시 다운로드·저장 (수정 폼 AJAX용)."""
    book = get_object_or_404(Book, pk=pk)
    try:
        body = json.loads(request.body or "{}")
    except Exception:
        return JsonResponse({"ok": False, "error": "잘못된 요청"}, status=400)

    thumbnail_url = body.get("thumbnail_url", "").strip()
    if not thumbnail_url:
        return JsonResponse({"ok": False, "error": "URL이 없습니다."}, status=400)

    try:
        bl = book.book_list
        if bl.thumbnail:
            bl.thumbnail.delete(save=False)
        bl.thumbnail_url = thumbnail_url
        saved = save_thumbnail(bl, thumbnail_url)
        bl.save(update_fields=["thumbnail_url", "thumbnail"])
        return JsonResponse({"ok": True, "saved": saved})
    except Exception as exc:
        logger.error("apply_thumbnail 오류 (pk=%s): %s", pk, exc)
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)


@_staff_required
@require_POST
def book_delete(request, pk):
    book = get_object_or_404(Book, pk=pk)
    book_code = book.book_code
    title = book.book_list.title
    book.delete()
    messages.success(request, f"도서 [{book_code}] {title} 이(가) 삭제되었습니다.")
    return redirect("books:manage")


# ── 통계 페이지 (집계 로직은 books/stats.py) ──────────────────

@manager_required
def stats_page(request):
    from chat import query_stats
    return render(request, "books/stats.html", {
        "difficulties": BookList.Difficulty.values,
        "chat_periods": [(k, v[0]) for k, v in query_stats.PERIODS.items()],
        "chat_default_period": query_stats.DEFAULT_PERIOD,
        "chat_groups": query_stats.group_options(),
    })


@manager_required
def stats_books_api(request):
    """기술 스택 클릭 시 매칭 도서 목록 반환."""
    return JsonResponse(stats.tech_books(request.GET.get("cat", ""), request.GET.get("tech", "")))


@manager_required
def stats_api(request):
    """통계 데이터 JSON API — 5분 캐시."""
    return JsonResponse(stats.stats_data())


@manager_required
def chat_stats_api(request):
    """AI 챗봇 질문 통계.

    기간: period=7d|30d|90d|all 또는 start·end=YYYY-MM-DD
    그룹: group=manager|none|<교육과정 id>, cohort=<기수> (교육과정을 고른 경우만)
    """
    from chat import query_stats
    g = request.GET
    return JsonResponse(query_stats.summary(g.get("period", ""), g.get("start", ""), g.get("end", ""),
                                            g.get("group", ""), g.get("cohort", "")))


# ── 검색 동의어 (AJAX, 매니저 이상) ───────────────────────────

def _json_body(request) -> dict:
    try:
        data = json.loads(request.body or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _group_json(group) -> dict:
    return {"id": group.pk, "terms": list(group.terms), "source": group.source}


@_staff_required
@require_POST
def synonym_save(request):
    """{id?, terms: "Python, 파이썬"} → 저장 (겹치는 묶음은 합침)."""
    data = _json_body(request)
    group_id = data.get("id")
    try:
        group, merged = save_group(data.get("terms") or "", group_id=int(group_id) if group_id else None)
    except (SynonymError, ValueError, TypeError) as exc:
        return JsonResponse({"ok": False, "error": str(exc) if isinstance(exc, SynonymError) else "잘못된 요청입니다."}, status=400)
    return JsonResponse({"ok": True, "group": _group_json(group), "merged": merged})


@_staff_required
@require_POST
def synonym_delete(request, pk):
    if not delete_group(pk):
        return JsonResponse({"ok": False, "error": "이미 삭제된 동의어입니다."}, status=404)
    return JsonResponse({"ok": True})


@_staff_required
@require_POST
def synonym_suggest(request):
    """{title, subtitle, description} → AI가 찾은 표기 묶음 중 표에 없는 것 (저장하지 않음)."""
    data = _json_body(request)
    title = (data.get("title") or "").strip()
    if not title:
        return JsonResponse({"ok": False, "error": "도서명을 먼저 입력하세요."}, status=400)
    groups = suggest_synonyms(title, (data.get("subtitle") or "").strip(), (data.get("description") or "").strip())
    return JsonResponse({"ok": True, "groups": new_terms_only(groups)})
