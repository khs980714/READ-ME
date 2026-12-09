"""파이프라인 페이지의 수집 후보 · 썸네일 정리 AJAX.

- POST candidates/search/   외부 도서 사이트 도서 후보 검색 (전체 파이프라인의 candidates 이벤트 → 선택)
- POST candidates/apply/    선택 후보의 소개·목차·썸네일 저장
- GET  scrap/candidates/    저장된 수집 후보 목록 (scrap 작업 결과)
- POST scrap/apply|dismiss|reset/
- GET  thumbnails/scan/  ·  POST thumbnails/clean/   미사용 썸네일 파일 정리
"""

import json
import logging
import threading

from django.core.files.storage import default_storage
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from accounts.roles import manager_required
from books.models import Author, BookList, ScrapCandidate, Publisher
from books.services import fetch_scrap_book_detail, fetch_scrap_candidates, refresh_embedding, save_thumbnail

from .stats import invalidate_pipeline_stats

logger = logging.getLogger(__name__)


# ── 도서 후보 선택 (외부 도서 사이트) ──────────────────────────────────

@manager_required
@require_POST
def search_book_candidates(request):
    """특정 book_list의 수집 후보 도서 목록 반환 (AJAX)."""
    try:
        body = json.loads(request.body or "{}")
    except Exception:
        body = {}

    book_list_id = body.get("book_list_id")
    if not book_list_id:
        return JsonResponse({"error": "book_list_id 필요"}, status=400)

    try:
        bl = BookList.objects.get(pk=book_list_id)
        candidates = fetch_scrap_candidates(bl.title, max_results=5)
        return JsonResponse({"candidates": candidates})
    except BookList.DoesNotExist:
        return JsonResponse({"error": "도서 없음"}, status=404)
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=500)


@manager_required
@require_POST
def apply_book_candidate(request):
    """선택한 수집 후보 도서 정보를 BookList에 저장 (AJAX)."""
    try:
        body = json.loads(request.body or "{}")
    except Exception:
        body = {}

    book_list_id = body.get("book_list_id")
    href = body.get("href")
    if not book_list_id or not href:
        return JsonResponse({"error": "book_list_id, href 필요"}, status=400)

    try:
        bl = BookList.objects.get(pk=book_list_id)
        info = fetch_scrap_book_detail(href)
        if not info:
            return JsonResponse({"error": "외부 도서 사이트에서 도서 정보를 가져올 수 없습니다."}, status=404)

        update_fields = []
        if info.get("thumbnail_url"):
            bl.thumbnail_url = info["thumbnail_url"]
            update_fields.append("thumbnail_url")
        if info.get("description"):
            bl.description = info["description"]
            update_fields.append("description")
        if info.get("toc"):
            bl.toc = info["toc"]
            update_fields.append("toc")
        bl.source_url = href
        update_fields.append("source_url")

        if bl.thumbnail_url and (info.get("thumbnail_url") or not bl.thumbnail):
            if save_thumbnail(bl, bl.thumbnail_url):
                update_fields.append("thumbnail")

        if update_fields:
            bl.save(update_fields=update_fields)

        return JsonResponse({"ok": True, "updated_fields": update_fields})
    except BookList.DoesNotExist:
        return JsonResponse({"error": "도서 없음"}, status=404)
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=500)


# ── 수집 후보 관리 ────────────────────────────────────────

@manager_required
def get_scrap_candidates(request):
    """저장된 수집 후보 목록을 book_list 단위로 반환."""
    raw = (
        ScrapCandidate.objects
        .select_related("book_list__author")
        .order_by("book_list__title", "created_at")
    )

    groups: dict[int, dict] = {}
    for cand in raw:
        bl = cand.book_list
        if bl.pk not in groups:
            # 해당 book_list에 연결된 book_code 수집
            codes = list(bl.books.values_list("book_code", flat=True))
            groups[bl.pk] = {
                "book_list_id": bl.pk,
                "book_title":   bl.full_title,
                "book_codes":   codes,
                "candidates":   [],
            }
        groups[bl.pk]["candidates"].append({
            "id":           cand.pk,
            "title":        cand.title,
            "subtitle":     cand.subtitle,
            "href":         cand.href,
            "edition_info": cand.edition_info,
        })

    return JsonResponse({"groups": list(groups.values())})


@manager_required
@require_POST
def apply_scrap_candidate(request):
    """선택한 수집 후보의 상세 페이지를 수집하여 BookList에 덮어씁니다 (2-3).
    후보 적용 후 해당 book_list의 후보 전체 삭제 (2-4).
    """
    body = json.loads(request.body or "{}")
    book_list_id = body.get("book_list_id")
    href = body.get("href")
    if not book_list_id or not href:
        return JsonResponse({"error": "book_list_id, href 필요"}, status=400)

    try:
        bl = BookList.objects.select_related("author", "publisher").get(pk=book_list_id)
    except BookList.DoesNotExist:
        return JsonResponse({"error": "도서 없음"}, status=404)

    info = fetch_scrap_book_detail(href)
    if not info:
        return JsonResponse({"error": "외부 도서 사이트 상세 수집 실패"}, status=500)

    update_fields = []

    if info.get("title"):
        bl.title = info["title"].strip()
        update_fields.append("title")

    if "subtitle" in info:
        bl.subtitle = info["subtitle"].strip()
        update_fields.append("subtitle")

    if info.get("author"):
        author, _ = Author.objects.get_or_create(name=info["author"].strip())
        bl.author = author
        update_fields.append("author")

    if info.get("publisher"):
        publisher, _ = Publisher.objects.get_or_create(name=info["publisher"].strip())
        bl.publisher = publisher
        update_fields.append("publisher")

    if info.get("description"):
        bl.description = info["description"]
        update_fields.append("description")

    if info.get("toc"):
        bl.toc = info["toc"]
        update_fields.append("toc")

    if info.get("thumbnail_url"):
        bl.thumbnail_url = info["thumbnail_url"]
        update_fields.append("thumbnail_url")

    if info.get("edition_info"):
        bl.edition = info["edition_info"]
        update_fields.append("edition")

    bl.source_url = href
    update_fields.append("source_url")

    if update_fields:
        bl.save(update_fields=update_fields)

    # 썸네일 파일 갱신
    if info.get("thumbnail_url"):
        if bl.thumbnail:
            bl.thumbnail.delete(save=False)
        if save_thumbnail(bl, info["thumbnail_url"]):
            bl.save(update_fields=["thumbnail"])

    # 설명이 변경됐으면 임베딩 재생성 (백그라운드)
    if "description" in update_fields and bl.description:
        threading.Thread(target=refresh_embedding, args=(bl,), daemon=True).start()

    # 해당 book_list 후보 전체 삭제 (2-4)
    ScrapCandidate.objects.filter(book_list=bl).delete()
    invalidate_pipeline_stats()

    return JsonResponse({"ok": True, "updated_fields": update_fields})


@manager_required
@require_POST
def dismiss_scrap_candidates(request):
    """해당 book_list의 수집 후보를 적용 없이 삭제합니다."""
    body = json.loads(request.body or "{}")
    book_list_id = body.get("book_list_id")
    if not book_list_id:
        return JsonResponse({"error": "book_list_id 필요"}, status=400)

    deleted, _ = ScrapCandidate.objects.filter(book_list_id=book_list_id).delete()
    invalidate_pipeline_stats()
    return JsonResponse({"ok": True, "deleted": deleted})


@manager_required
@require_POST
def reset_scrap_candidates(request):
    """수집된 수집 후보 전체를 초기화합니다."""
    deleted, _ = ScrapCandidate.objects.all().delete()
    invalidate_pipeline_stats()
    return JsonResponse({"ok": True, "deleted": deleted})


# ── 미사용 썸네일 정리 ────────────────────────────────────────

def _get_orphan_thumbnails() -> list[str]:
    """스토리지의 thumbnails/ 디렉터리에서 DB에 참조되지 않는 파일 경로 목록을 반환합니다."""
    used = set(
        BookList.objects
        .exclude(thumbnail="")
        .values_list("thumbnail", flat=True)
    )
    try:
        _, filenames = default_storage.listdir("thumbnails/")
    except (FileNotFoundError, OSError):
        return []

    orphans = []
    for filename in filenames:
        path = f"thumbnails/{filename}"
        if path not in used:
            orphans.append(path)
    return orphans


@manager_required
def scan_thumbnails(request):
    """미사용 썸네일 파일 목록을 반환합니다 (삭제하지 않음)."""
    orphans = _get_orphan_thumbnails()
    return JsonResponse({"count": len(orphans), "files": orphans})


@manager_required
@require_POST
def clean_thumbnails(request):
    """미사용 썸네일 파일을 일괄 삭제합니다."""
    orphans = _get_orphan_thumbnails()
    deleted = []
    failed = []
    for path in orphans:
        try:
            default_storage.delete(path)
            deleted.append(path.split("/")[-1])
        except Exception as exc:
            logger.warning("썸네일 삭제 실패 (%s): %s", path, exc)
            failed.append(path.split("/")[-1])

    return JsonResponse({
        "deleted": len(deleted),
        "failed": len(failed),
        "files": deleted,
    })
