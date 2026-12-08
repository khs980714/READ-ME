"""도서 썸네일 이미지 다운로드·저장."""

import logging
import posixpath
import threading
from urllib.parse import urlparse

import requests
from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)


_CONTENT_TYPE_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg":  ".jpg",
    "image/png":  ".png",
    "image/webp": ".webp",
    "image/gif":  ".gif",
}


def save_thumbnail(book_list, url: str) -> bool:
    """URL에서 이미지를 다운로드하여 book_list.thumbnail 필드에 저장합니다.

    저장만 수행하고 model.save()는 호출하지 않습니다 — 호출 측에서 update_fields에
    'thumbnail'을 포함하여 저장하세요.

    Content-Type이 image/* 가 아니면 저장하지 않고 False를 반환합니다.
    """
    if not url:
        return False
    try:
        resp = requests.get(
            url, timeout=10,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
            allow_redirects=True,
        )
        resp.raise_for_status()

        # Content-Type 검증 — HTML 오류 페이지나 비이미지 응답이 저장되는 것을 방지
        content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        if not content_type.startswith("image/"):
            logger.warning(
                "썸네일 Content-Type 오류 — 이미지가 아님 "
                "(book_list_id=%s, content_type=%s, url=%s)",
                book_list.pk, content_type, url,
            )
            return False

        # 확장자: URL 경로 우선, 없으면 Content-Type으로 결정
        ext = posixpath.splitext(urlparse(url).path)[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
            ext = _CONTENT_TYPE_TO_EXT.get(content_type, ".jpg")

        filename = f"{book_list.pk}{ext}"
        book_list.thumbnail.save(filename, ContentFile(resp.content), save=False)
        return True
    except Exception as exc:
        logger.warning("썸네일 다운로드 실패 (book_list_id=%s): %s", book_list.pk, exc)
        return False


def bulk_refresh_thumbnails(queryset, on_item=None) -> tuple[int, int]:
    """주어진 BookList 쿼리셋의 썸네일을 일괄 재다운로드합니다.

    기존 파일을 먼저 삭제한 뒤 thumbnail_url에서 재다운로드합니다 (덮어쓰기 보장).
    다운로드 실패 + 기존 파일이 삭제된 경우 DB 필드도 함께 비워 일치시킵니다.
    on_item(book_list, success: bool)이 주어지면 각 항목 처리 후 호출됩니다
    (management command의 진행 로그 출력 등에 사용).

    반환: (성공 건수, 실패 건수)
    """
    ok = fail = 0
    for bl in queryset.iterator():
        if bl.thumbnail:
            bl.thumbnail.delete(save=False)
        success = save_thumbnail(bl, bl.thumbnail_url)
        if success:
            bl.save(update_fields=["thumbnail"])
            ok += 1
        else:
            if not bl.thumbnail.name:
                bl.save(update_fields=["thumbnail"])
            fail += 1
        if on_item:
            on_item(bl, success)
    return ok, fail


_bulk_refresh_running = False
_bulk_refresh_lock = threading.Lock()


def start_bulk_thumbnail_refresh() -> tuple[bool, int]:
    """thumbnail_url이 있는 모든 BookList 썸네일을 백그라운드에서 다시 받음.

    반환: (시작했는지, 대상 권수). 이미 진행 중이면 (False, 0).
    """
    from ..models import BookList

    global _bulk_refresh_running
    with _bulk_refresh_lock:
        if _bulk_refresh_running:
            return False, 0
        _bulk_refresh_running = True

    total = BookList.objects.exclude(thumbnail_url="").count()

    def _run():
        global _bulk_refresh_running
        try:
            bulk_refresh_thumbnails(BookList.objects.exclude(thumbnail_url=""))
        except Exception as exc:
            logger.error("썸네일 일괄 갱신 오류: %s", exc)
        finally:
            with _bulk_refresh_lock:
                _bulk_refresh_running = False

    threading.Thread(target=_run, daemon=True).start()
    return True, total
