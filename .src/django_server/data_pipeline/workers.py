"""파이프라인 작업 8종의 워커와 정의(JOBS). 모두 일괄 실행 · 고른 도서 실행(select_fn)을 지원.

워커는 백그라운드 스레드에서 실행되며 진행 이벤트를 Queue에 넣습니다 (jobs.py가 SSE로 전달).
이벤트 형식은 templates/data_pipeline/index.html의 JS가 그대로 사용하므로 바꾸지 않습니다.

  start     {total[, skipped]}
  progress  {done, total, current}
  step      {title, step}                  (전체 파이프라인만)
  log       {status: success|error, title, ...항목별 값 | error}
  candidates{title, book_list_id, candidates} (전체 파이프라인만)
  complete  {done, errors, total}  또는  preview {done, errors, total, results}  (분류 2종)
  cancelled {done, total}
  fatal     {error}                        (jobs._job_lifecycle)
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from queue import Queue
from typing import Callable

from books.models import BookList, ScrapCandidate
from books.services import (
    classify_category,
    classify_difficulty,
    extract_and_save,
    extract_publication_year,
    fetch_book_info,
    fetch_scrap_candidates,
    refresh_embedding,
    run_booklist_pipeline,
    save_thumbnail,
)

from .jobs import JobSpec

LLM_DELAY_SEC = 0.5        # 분류·외부 검색 사이 간격 (rate limit)
PIPELINE_WORKERS = 3       # 전체 파이프라인 동시 처리 수 (API rate limit 고려)


class ItemError(Exception):
    """항목 하나의 실패 — 메시지가 log 이벤트의 error가 됨."""


def run_items(
    q: Queue,
    targets: list,
    cancel_event: threading.Event,
    process: Callable[[BookList], dict],
    *,
    label: Callable[[BookList], str] = lambda bl: bl.title,
    delay: float = 0.0,
    results: list | None = None,
    start_extra: dict | None = None,
) -> None:
    """대상을 하나씩 처리하는 공통 루프.

    process(bl)는 성공 시 log 이벤트에 붙일 값(dict)을 반환하고, 실패 시 예외를 던짐.
    results가 주어지면 끝에 complete 대신 preview 이벤트로 results를 함께 보냄 (DB 반영은 사용자 확인 후).
    """
    total = len(targets)
    q.put({"type": "start", "total": total, **(start_extra or {})})

    done = errors = 0
    for bl in targets:
        if cancel_event.is_set():
            q.put({"type": "cancelled", "done": done, "total": total})
            break

        title = label(bl)
        q.put({"type": "progress", "done": done, "total": total, "current": title})
        try:
            extra = process(bl)
            done += 1
            q.put({"type": "log", "status": "success", "title": title, **extra})
        except Exception as e:
            errors += 1
            q.put({"type": "log", "status": "error", "title": title, "error": str(e)})
        if delay:
            time.sleep(delay)

    if not cancel_event.is_set():
        final = {"type": "preview" if results is not None else "complete",
                 "done": done, "errors": errors, "total": total}
        if results is not None:
            final["results"] = results
        q.put(final)


# ── 데이터 수집 (소개·목차·썸네일만) ─────────────────────────────

def _collect_worker(q, cancel_event, targets):
    def process(bl):
        info = fetch_book_info(bl.title, bl.author.name)
        update_fields = []
        if info.get("thumbnail_url") and not bl.thumbnail_url:
            bl.thumbnail_url = info["thumbnail_url"]
            update_fields.append("thumbnail_url")
        if info.get("description") and not bl.description:
            bl.description = info["description"]
            update_fields.append("description")
        if info.get("toc") and not bl.toc:
            bl.toc = info["toc"]
            update_fields.append("toc")
        if bl.thumbnail_url and not bl.thumbnail:
            if save_thumbnail(bl, bl.thumbnail_url):
                update_fields.append("thumbnail")
        if update_fields:
            bl.save(update_fields=update_fields)
        return {"messages": update_fields}

    run_items(q, targets, cancel_event, process)


# ── 임베딩 ──────────────────────────────────────────────────

def _embed_worker(q, cancel_event, targets):
    def process(bl):
        refresh_embedding(bl)
        return {}

    run_items(q, targets, cancel_event, process)


# ── 난이도 분류 (미리보기 → classify_apply로 반영) ───────────────

def _classify_worker(q, cancel_event, targets):
    results = []

    def process(bl):
        difficulty = classify_difficulty(bl.title, bl.description, [])
        if not difficulty or difficulty not in BookList.Difficulty.values:
            raise ItemError(f"분류 실패 (응답: {difficulty!r})")
        results.append({
            "book_list_id": bl.id,
            "title": bl.title,
            "old_difficulty": bl.difficulty,
            "new_difficulty": difficulty,
        })
        return {"difficulty": difficulty}

    run_items(q, targets, cancel_event, process, delay=LLM_DELAY_SEC, results=results)


# ── 카테고리 분류 (미리보기 → category_apply로 반영) ─────────────

def _category_worker(q, cancel_event, targets):
    results = []

    def process(bl):
        old_categories = list(bl.categories.values_list("name", flat=True))
        category_names = classify_category(bl.title, bl.description)
        if not category_names:
            raise ItemError("카테고리 반환 없음")
        results.append({
            "book_list_id": bl.id,
            "title": bl.title,
            "old_categories": old_categories,
            "new_categories": category_names,
        })
        return {"categories": category_names}

    run_items(q, targets, cancel_event, process, delay=LLM_DELAY_SEC, results=results)


# ── 출판 연도 추출 ───────────────────────────────────────────

def _year_worker(q, cancel_event, targets):
    def process(bl):
        year = extract_publication_year(bl.title, bl.description)
        bl.publication_year = year
        bl.save(update_fields=["publication_year"])
        return {"year": str(year) if year else "미등록"}

    run_items(q, targets, cancel_event, process, label=lambda bl: bl.full_title)


# ── 검색 동의어 추출 (AI가 찾은 한·영 표기 중 새것만 표에 합침) ─────

def _synonym_worker(q, cancel_event, targets):
    def process(bl):
        added = extract_and_save(bl)
        return {"messages": [", ".join(g) for g in added] or ["새 동의어 없음"]}

    run_items(q, targets, cancel_event, process, delay=LLM_DELAY_SEC)


# ── 수집 후보 수집 ────────────────────────────────────────

def _scrap_worker(q, cancel_event, targets, resume: bool = True):
    """도서별 외부 도서 사이트 검색 후보를 ScrapCandidate에 저장.

    일괄 실행에서 resume이면 후보가 이미 있는 도서는 건너뜀. 고른 도서(targets)는 항상 다시 검색.
    """
    all_book_lists = targets if targets is not None else list(BookList.objects.select_related("author").order_by("title"))
    if resume and targets is None:
        processed_ids = set(ScrapCandidate.objects.values_list("book_list_id", flat=True).distinct())
        book_lists = [bl for bl in all_book_lists if bl.id not in processed_ids]
    else:
        book_lists = all_book_lists
    skipped = len(all_book_lists) - len(book_lists)

    def process(bl):
        candidates = fetch_scrap_candidates(bl.full_title)
        # 기존 후보 초기화 후 새로 저장
        ScrapCandidate.objects.filter(book_list=bl).delete()
        for c in candidates:
            ScrapCandidate.objects.create(
                book_list=bl,
                title=c["title"],
                subtitle=c.get("subtitle", ""),
                href=c["href"],
                edition_info=c.get("edition_info", ""),
            )
        return {"count": len(candidates)}

    run_items(q, book_lists, cancel_event, process, label=lambda bl: bl.full_title,
              delay=LLM_DELAY_SEC, start_extra={"skipped": skipped})


# ── 전체 파이프라인 (수집 → 분류 → 임베딩, 3개 병렬) ─────────────

def _pipeline_worker(q, cancel_event, targets):
    # books 테이블이 아닌 book_list(중복 없는 도서 정보) 기준으로 처리
    book_lists = targets if targets is not None else list(
        BookList.objects.select_related("author", "publisher").order_by("title"))
    total = len(book_lists)
    q.put({"type": "start", "total": total})

    done_lock = threading.Lock()
    done = errors = 0

    def _process_one(bl):
        nonlocal done, errors
        if cancel_event.is_set():
            return
        title = bl.full_title
        q.put({"type": "progress", "done": done, "total": total, "current": title})

        log_messages = []

        def progress_cb(msg):
            log_messages.append(msg)
            # 단계 메시지를 step 이벤트로 실시간 전송
            q.put({"type": "step", "title": title, "step": msg})

        try:
            candidates = run_booklist_pipeline(bl, progress_callback=progress_cb, return_candidates=True)
            with done_lock:
                done += 1
            q.put({"type": "log", "status": "success", "title": title, "messages": log_messages})
            # 후보가 2개 이상이면 도서 선택 이벤트
            if candidates and len(candidates) > 1:
                q.put({"type": "candidates", "title": title, "book_list_id": bl.pk, "candidates": candidates})
        except Exception as e:
            with done_lock:
                errors += 1
            q.put({"type": "log", "status": "error", "title": title, "error": str(e), "messages": log_messages})

    with ThreadPoolExecutor(max_workers=PIPELINE_WORKERS) as executor:
        futures = [executor.submit(_process_one, bl) for bl in book_lists]
        for future in as_completed(futures):
            future.result()
            if cancel_event.is_set():
                executor.shutdown(wait=False, cancel_futures=True)
                q.put({"type": "cancelled", "done": done, "total": total})
                return

    if not cancel_event.is_set():
        q.put({"type": "complete", "done": done, "errors": errors, "total": total})


# ── 작업 정의 (URL의 job 이름 → JobSpec) ─────────────────────────

def _scrap_args(request) -> tuple:
    return (json.loads(request.body or "{}").get("resume", True),)


def _with_description():
    return BookList.objects.exclude(description="").order_by("title")


def _selected(ids):
    return BookList.objects.filter(pk__in=ids).select_related("author", "publisher").order_by("title")


def _selected_all(ids):
    return list(_selected(ids))


def _selected_with_description(ids):
    return list(_selected(ids).exclude(description=""))


JOBS: dict[str, JobSpec] = {
    "pipeline": JobSpec(
        busy_message="이미 파이프라인이 실행 중입니다.",
        worker=_pipeline_worker,
        invalidate_stats=True,
        select_fn=_selected_all,
    ),
    "collect": JobSpec(
        busy_message="이미 데이터 수집이 진행 중입니다.",
        worker=_collect_worker,
        targets_fn=lambda: list(
            BookList.objects.filter(description="").select_related("author", "publisher").order_by("title")
        ),
        empty_message="수집할 도서가 없습니다.",
        select_fn=_selected_all,
    ),
    "embed": JobSpec(
        busy_message="이미 임베딩이 진행 중입니다.",
        worker=_embed_worker,
        targets_fn=lambda: list(_with_description()),
        empty_message="임베딩할 도서가 없습니다.",
        select_fn=_selected_with_description,
    ),
    "classify": JobSpec(
        busy_message="이미 난이도 분류가 진행 중입니다.",
        worker=_classify_worker,
        targets_fn=lambda: list(_with_description()),
        empty_message="분류할 도서가 없습니다.",
        select_fn=_selected_with_description,
    ),
    "year": JobSpec(
        busy_message="이미 연도 추출이 진행 중입니다.",
        worker=_year_worker,
        targets_fn=lambda: list(BookList.objects.all().order_by("title")),
        empty_message="도서가 없습니다.",
        select_fn=_selected_all,
    ),
    "category": JobSpec(
        busy_message="이미 카테고리 분류가 진행 중입니다.",
        worker=_category_worker,
        targets_fn=lambda: list(_with_description().prefetch_related("categories")),
        empty_message="분류할 도서가 없습니다.",
        select_fn=_selected_with_description,
    ),
    "scrap": JobSpec(
        busy_message="이미 외부 도서 수집이 진행 중입니다.",
        worker=_scrap_worker,
        args_fn=_scrap_args,
        invalidate_stats=True,
        select_fn=_selected_all,
    ),
    "synonym": JobSpec(
        busy_message="이미 동의어 추출이 진행 중입니다.",
        worker=_synonym_worker,
        targets_fn=lambda: list(_with_description()),
        empty_message="동의어를 찾을 도서가 없습니다 (도서 소개가 있는 도서가 대상).",
        select_fn=_selected_all,
    ),
}
