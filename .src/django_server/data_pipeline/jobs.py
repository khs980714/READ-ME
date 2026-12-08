"""SSE 백그라운드 작업 실행기 (파이프라인 페이지의 7종 작업 공용).

흐름: run 뷰 → start_job() → 백그라운드 스레드에서 워커 실행 → 이벤트를 Queue에 넣음
      → stream 뷰가 Queue를 SSE(text/event-stream)로 내보냄. 워커가 끝나면 None을 넣어 스트림 종료.
작업 종류별 정의(JobSpec)는 workers.py의 JOBS.
"""

import json
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Callable

from django.http import JsonResponse, StreamingHttpResponse

from .stats import invalidate_pipeline_stats

SSE_KEEPALIVE_SEC = 30


class JobStore:
    """단일 작업 유형의 job Queue 저장소 + 동시 실행 제어."""

    def __init__(self):
        self._jobs: dict[str, Queue] = {}
        self._lock = threading.Lock()
        self._running = threading.Event()

    def is_running(self) -> bool:
        return self._running.is_set()

    def set_running(self):
        self._running.set()

    def clear_running(self):
        self._running.clear()

    def add(self, job_id: str, q: Queue):
        with self._lock:
            self._jobs[job_id] = q

    def stream_response(self, job_id: str) -> StreamingHttpResponse:
        """job_id의 Queue를 SSE로 내보냄. 스트림이 끝나면 Queue를 저장소에서 지움."""
        with self._lock:
            q = self._jobs.get(job_id)

        if q is None:
            def _not_found():
                yield f"data: {json.dumps({'type': 'error', 'error': '잘못된 job_id입니다.'})}\n\n"
            return StreamingHttpResponse(_not_found(), content_type="text/event-stream")

        def event_stream():
            try:
                while True:
                    try:
                        event = q.get(timeout=SSE_KEEPALIVE_SEC)
                    except Empty:
                        yield ": keepalive\n\n"
                        continue
                    if event is None:
                        break
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                with self._lock:
                    self._jobs.pop(job_id, None)

        response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


@dataclass(frozen=True)
class JobSpec:
    """작업 한 종류의 정의.

    worker(q, cancel_event, targets, *args) — targets_fn이 없으면 targets는 None (워커가 직접 조회)
    targets_fn() — run 요청 시 대상 목록. 비어 있으면 404(empty_message)
    args_fn(request) — 워커에 넘길 추가 인자
    """
    busy_message: str
    worker: Callable
    targets_fn: Callable | None = None
    empty_message: str | None = None
    args_fn: Callable = lambda request: ()
    invalidate_stats: bool = False
    store: JobStore = field(default_factory=JobStore)


# ── 취소 플래그 (job_id → Event) ─────────────────────────────
_cancel_flags: dict[str, threading.Event] = {}
_cancel_flags_lock = threading.Lock()


def _register_cancel(job_id: str) -> threading.Event:
    e = threading.Event()
    with _cancel_flags_lock:
        _cancel_flags[job_id] = e
    return e


def _unregister_cancel(job_id: str):
    with _cancel_flags_lock:
        _cancel_flags.pop(job_id, None)


def request_cancel(job_id: str) -> bool:
    """실행 중인 작업에 중단 요청. 해당 작업이 없으면 False."""
    with _cancel_flags_lock:
        e = _cancel_flags.get(job_id)
    if e:
        e.set()
        return True
    return False


def parse_force(request) -> bool:
    try:
        return bool(json.loads(request.body or "{}").get("force"))
    except Exception:
        return False


@contextmanager
def _job_lifecycle(job_id: str, q: Queue, spec: JobSpec):
    """워커 공통 종료 처리: 예외 → fatal 이벤트, None sentinel 전송, 실행 중 표시·취소 플래그 해제."""
    try:
        yield
    except Exception as e:
        q.put({"type": "fatal", "error": str(e)})
    finally:
        q.put(None)
        spec.store.clear_running()
        _unregister_cancel(job_id)
        if spec.invalidate_stats:
            invalidate_pipeline_stats()


def _run_worker(spec: JobSpec, job_id: str, q: Queue, cancel_event: threading.Event, targets, args: tuple):
    with _job_lifecycle(job_id, q, spec):
        spec.worker(q, cancel_event, targets, *args)


def start_job(request, spec: JobSpec) -> JsonResponse:
    """작업 시작 → {"job_id"}. 이미 실행 중이면 409 (body.force=true면 무시하고 시작)."""
    args = spec.args_fn(request)
    if spec.store.is_running():
        if not parse_force(request):
            return JsonResponse({"error": spec.busy_message}, status=409)
        spec.store.clear_running()

    job_id = str(uuid.uuid4())
    q: Queue = Queue()
    cancel_event = _register_cancel(job_id)

    targets = None
    if spec.targets_fn is not None:
        targets = spec.targets_fn()
        if not targets:
            _unregister_cancel(job_id)
            return JsonResponse({"error": spec.empty_message}, status=404)

    spec.store.add(job_id, q)
    spec.store.set_running()
    threading.Thread(
        target=_run_worker, args=(spec, job_id, q, cancel_event, targets, args), daemon=True,
    ).start()
    return JsonResponse({"job_id": job_id})
