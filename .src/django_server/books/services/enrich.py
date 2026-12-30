"""도서 데이터 보강 — FastAPI 모델 서버(난이도·카테고리 분류, 임베딩) 호출과 통합 수집 파이프라인.

중복 방지: BookList 단위로 수집 여부를 판단해 불필요한 API 호출을 막습니다.
"""

import logging
import threading

from config import model_server

from ..models import BookList, Category
from .book_scrap import fetch_book_info
from .thumbnails import save_thumbnail

logger = logging.getLogger(__name__)


def classify_difficulty(title: str, description: str, reviews: list[str]) -> str | None:
    """FastAPI /embed/classify 호출 → 난이도 문자열 반환."""
    try:
        resp = model_server.post("/embed/classify", {"title": title, "description": description, "reviews": reviews}, timeout=30)
        resp.raise_for_status()
        return resp.json().get("difficulty")
    except Exception as exc:
        logger.warning("난이도 분류 실패 (%s): %s", title, exc)
        return None


def classify_category(title: str, description: str) -> list[str]:
    """FastAPI /embed/classify-category 호출 → 카테고리 이름 목록 반환."""
    try:
        resp = model_server.post("/embed/classify-category", {"title": title, "description": description}, timeout=30)
        resp.raise_for_status()
        return resp.json().get("categories", [])
    except Exception as exc:
        logger.warning("카테고리 분류 실패 (%s): %s", title, exc)
        return []


def auto_classify_book(
    title: str, description: str, difficulty: str, category_ids: list, difficulties
) -> tuple[str, list]:
    """난이도·카테고리가 미선택이고 도서 소개가 있으면 LLM으로 자동 분류합니다.

    이미 선택된 값이 있으면 그대로 반환합니다 (자동 분류로 덮어쓰지 않음).
    """
    if not difficulty and description:
        classified_difficulty = classify_difficulty(title, description, [])
        if classified_difficulty in dict(difficulties):
            difficulty = classified_difficulty
    if not category_ids and description:
        classified_names = classify_category(title, description)
        if classified_names:
            category_ids = list(
                Category.objects.filter(name__in=classified_names).values_list("id", flat=True)
            )
    return difficulty, category_ids


def generate_embedding(book_list_id: int, title: str, description: str) -> bool:
    """FastAPI /embed/book 호출 → book_embeddings 적재."""
    try:
        resp = model_server.post("/embed/book", {"book_list_id": book_list_id, "title": title, "description": description},
                                 timeout=90)   # 로컬 임베딩(CPU)은 긴 소개글이면 10초 이상 걸리고, 작업이 겹치면 차례를 기다림
        resp.raise_for_status()
        return True
    except Exception as exc:
        logger.warning("임베딩 생성 실패 (book_list_id=%s): %s", book_list_id, exc)
        return False


def run_booklist_pipeline(
    book_list, progress_callback=None, return_candidates: bool = False
) -> list[dict] | None:
    """도서 데이터 수집 파이프라인 (BookList 단위 중복 방지):

    1. 외부 도서 사이트 스크래핑 (description·thumbnail·toc 중 비어있는 필드만 채움)
    2. LLM 난이도 분류 (difficulty 없을 때만, description 기반)
    3. 검색 동의어 추출 (description 있을 때, 새 표기만 표에 합침)
    4. 임베딩 생성 (embedding 없을 때만)

    return_candidates=True이면 수집 후보 목록을 반환합니다 (없으면 []).
    """
    from ..models import BookEmbedding

    author_name = book_list.get_author_display()
    update_fields = []
    candidates: list[dict] = []

    def _log(msg):
        if progress_callback:
            progress_callback(msg)
        else:
            logger.info(msg)

    # 1) 수집이 필요한 필드가 하나라도 비어있으면 수집
    needs_collect = (
        not book_list.description
        or not book_list.thumbnail_url
        or not book_list.toc
    )
    if needs_collect:
        _log("도서 정보 수집 중 (외부 도서 사이트)...")
        info, candidates = fetch_book_info(
            book_list.title, author_name, return_candidates=True
        )
        if info.get("thumbnail_url") and not book_list.thumbnail_url:
            book_list.thumbnail_url = info["thumbnail_url"]
            update_fields.append("thumbnail_url")
        if info.get("description") and not book_list.description:
            book_list.description = info["description"]
            update_fields.append("description")
        if info.get("toc") and not book_list.toc:
            book_list.toc = info["toc"]
            update_fields.append("toc")

    # 썸네일 이미지 저장 — URL은 있지만 저장된 파일이 없는 경우
    if book_list.thumbnail_url and not book_list.thumbnail:
        _log("썸네일 이미지 저장 중...")
        if save_thumbnail(book_list, book_list.thumbnail_url):
            update_fields.append("thumbnail")

    # 2) 난이도 분류 — difficulty가 없고 description이 있을 때만 실행
    if not book_list.difficulty and book_list.description:
        _log("난이도 분류 중...")
        difficulty = classify_difficulty(book_list.title, book_list.description, [])
        if difficulty and difficulty in BookList.Difficulty.values:
            book_list.difficulty = difficulty
            update_fields.append("difficulty")
    elif not book_list.difficulty and not book_list.description:
        _log("난이도 분류 생략 — description 없음")

    if update_fields:
        book_list.save(update_fields=update_fields)

    # 3) 검색 동의어 — 이 책에 나오는 기술 용어의 한·영 표기 (실패해도 파이프라인은 계속)
    if book_list.description:
        _log("검색 동의어 추출 중...")
        try:
            from .synonyms import extract_and_save
            added = extract_and_save(book_list)
            if added:
                _log("동의어 추가: " + " / ".join(", ".join(g) for g in added))
        except Exception as exc:
            logger.warning("동의어 추출 오류 (book_list_id=%s): %s", book_list.pk, exc)

    # 4) 임베딩 생성 — 이미 존재하면 건너뜀
    try:
        embedding_exists = BookEmbedding.objects.filter(book_list=book_list).exists()
    except Exception:
        embedding_exists = False

    if not embedding_exists and book_list.description:
        _log("임베딩 생성 중...")
        generate_embedding(book_list.pk, book_list.title, book_list.description)
    else:
        _log("임베딩 이미 존재 — 건너뜀")

    if return_candidates:
        return candidates
    return None


def run_book_pipeline(
    book, progress_callback=None, return_candidates: bool = False
) -> list[dict] | None:
    """Book 인스턴스 기반 파이프라인 — BookList 단위로 위임 (하위 호환)."""
    return run_booklist_pipeline(book.book_list, progress_callback, return_candidates)


def collect_book_data(book_list, force: bool = False) -> dict:
    """개별 도서 데이터 수집 (force=True이면 기존 데이터 덮어쓰기).

    반환: {"updated_fields": [...], "thumbnail": bool, "description": bool, "toc": bool, "difficulty": str}
    """
    update_fields = []
    info = fetch_book_info(book_list.title, book_list.author.name)

    if info.get("thumbnail_url") and (force or not book_list.thumbnail_url):
        book_list.thumbnail_url = info["thumbnail_url"]
        update_fields.append("thumbnail_url")
    if info.get("description") and (force or not book_list.description):
        book_list.description = info["description"]
        update_fields.append("description")
    if info.get("toc") and (force or not book_list.toc):
        book_list.toc = info["toc"]
        update_fields.append("toc")

    # 썸네일 이미지 저장 — URL은 있지만 저장된 파일이 없는 경우 (force 시 재다운로드)
    if book_list.thumbnail_url and (force or not book_list.thumbnail):
        if save_thumbnail(book_list, book_list.thumbnail_url):
            update_fields.append("thumbnail")

    if update_fields:
        book_list.save(update_fields=update_fields)

    # 난이도 분류 (description 있을 때)
    if book_list.description and (force or not book_list.difficulty):
        difficulty = classify_difficulty(book_list.title, book_list.description, [])
        if difficulty and difficulty in BookList.Difficulty.values:
            book_list.difficulty = difficulty
            book_list.save(update_fields=["difficulty"])
            if "difficulty" not in update_fields:
                update_fields.append("difficulty")

    return {
        "updated_fields": update_fields,
        "thumbnail":    bool(book_list.thumbnail_url),
        "description":  bool(book_list.description),
        "toc":          bool(book_list.toc),
        "difficulty":   book_list.difficulty,
    }


def refresh_embedding(book_list) -> bool:
    """임베딩 강제 재생성 (description 없으면 생략)."""
    if not book_list.description:
        logger.info("임베딩 재생성 생략 — description 없음 (book_list_id=%s)", book_list.pk)
        return False
    logger.info("임베딩 재생성 시작 (book_list_id=%s)", book_list.pk)
    return generate_embedding(book_list.pk, book_list.title, book_list.description)


# 동시에 동일 book_list에 대한 임베딩 재생성이 중복 실행되는 것을 방지합니다.
_embedding_in_progress: set[int] = set()
_embedding_lock = threading.Lock()


def schedule_embedding_refresh(book_list_pk: int) -> None:
    """임베딩 재생성을 백그라운드 스레드로 예약합니다.

    동일 book_list_pk에 대한 재생성이 이미 진행 중이면 중복 실행을 생략합니다.
    """
    with _embedding_lock:
        if book_list_pk in _embedding_in_progress:
            logger.info("임베딩 재생성 이미 진행 중 — 생략 (book_list_pk=%s)", book_list_pk)
            return
        _embedding_in_progress.add(book_list_pk)

    def _run():
        try:
            bl = BookList.objects.get(pk=book_list_pk)
            refresh_embedding(bl)
        except Exception as exc:
            logger.error("임베딩 재생성 오류 (book_list_pk=%s): %s", book_list_pk, exc)
        finally:
            with _embedding_lock:
                _embedding_in_progress.discard(book_list_pk)

    threading.Thread(target=_run, daemon=True).start()
