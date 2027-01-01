"""모델 평가 실행 — 정답표의 질문을 모델에 보내고 응답을 받을 때마다 바로 저장합니다 (채점은 evaluation.py).

대기열과 작업 스레드는 benchmark.py와 함께 씁니다. 중지하거나 끊겨도 받은 응답은 남고, 이어서 실행하면 없는 것만 채웁니다.
서비스 챗봇과 같은 API 키를 쓰므로 호출 사이를 띄우고, 한도(429)에 걸리면 기다렸다가 다시 보냅니다.
"""

import logging
import re
import statistics
import time
from operator import mul

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from . import benchmark, client
from .benchmark import Cancelled
from .models import Area, BenchmarkCase, BenchmarkResult, BenchmarkRun

logger = logging.getLogger(__name__)

RETRY_WAITS = (10, 20, 40, 80, 160)     # 잠시 뒤 다시 하면 되는 오류에서 기다리는 시간(초)
DEAD_AFTER = 3                          # 쓸 수 없는 모델로 보는 연속 실패 수
DEFAULT_MS = 2000                       # 최근 기록이 없는 모델의 예상 응답 시간
_RETRY_RE = re.compile(r"HTTP (?:408|429|5\d\d)|TIMEOUT|CONNECTION")
_FORMAT_CODES = {"FORMAT", "ValueError", "JSONDecodeError", "ValidationError"}      # FORMAT: providers.describe_error

Status = BenchmarkRun.Status


class Paused(Exception):
    """기다려도 풀리지 않는 오류 → 받은 응답을 두고 멈춤 (이어서 실행 가능)."""


class Dead(Exception):
    """이어서 실행해도 소용없음 (쓸 수 없는 모델, 바뀐 프롬프트)."""


# ── 질문 ──────────────────────────────────────────────────────

def has_answer(case: BenchmarkCase, role: str) -> bool:
    return bool(case.expected.get("answers" if role == Area.EVAL_ANALYZER else "book_codes"))


def cases_for(role: str) -> list[BenchmarkCase]:
    """평가할 질문: 분석은 정답이 하나라도 있는 것, 임베딩은 정답 도서가 있는 것."""
    return [c for c in BenchmarkCase.objects.filter(role=Area.EVAL, is_active=True) if has_answer(c, role)]


def keywords_of(case: BenchmarkCase) -> list[str]:
    """순위 규칙에 넣는 키워드 (같은 말은 첫 번째 것)."""
    return [alts[0] for alts in case.expected.get("answers", {}).get("keywords", [])]


# ── 호출 ──────────────────────────────────────────────────────

def _check_running(run: BenchmarkRun) -> None:
    if not BenchmarkRun.objects.filter(pk=run.pk, status=Status.RUNNING).exists():
        raise Cancelled


def _wait(run: BenchmarkRun, seconds: float) -> None:
    """1초마다 중지했는지 보면서 기다림."""
    while seconds > 0:
        _check_running(run)
        time.sleep(min(1, seconds))
        seconds -= 1


def _call(run: BenchmarkRun, fn, *args, pace: bool = True, **kwargs):
    """잠시 뒤 다시 하면 되는 오류는 기다렸다가 다시 보냄. 호출 한도가 없는 로컬 모델이나 순위 계산(pace=False)은 간격을 두지 않음."""
    for wait in (*RETRY_WAITS, None):
        if pace and run.provider != "local":
            _wait(run, settings.EVAL_CALL_INTERVAL_SEC)
        _check_running(run)
        try:
            return fn(*args, **kwargs)
        except client.ModelApiError as exc:
            if not _RETRY_RE.fullmatch(exc.code):
                raise
            if wait is None:
                raise Paused(str(exc)) from exc
            logger.warning("평가 %s: %s → %d초 뒤 다시 보냄", run.pk, exc.code, wait)
            _wait(run, wait)


# ── 실행 ──────────────────────────────────────────────────────

def _done(run: BenchmarkRun) -> set[tuple[int, str, int]]:
    """이미 받은 응답 (질문 id, 질문 글자, 몇 번째). 질문을 고쳤으면 다시 받도록 글자도 봄."""
    return {(r["case_id"], r["input"], r["output"].get("nth", 1)) for r in run.results.values("case_id", "input", "output")}


def _store(run: BenchmarkRun, case: BenchmarkCase, output: dict, ms: int | None = None, error: str = "") -> None:
    if not BenchmarkRun.objects.filter(pk=run.pk).exists():     # 응답을 기다리는 동안 기록을 지움
        raise Cancelled
    seq = (run.results.aggregate(n=Max("seq"))["n"] or 0) + 1
    BenchmarkResult.objects.create(run=run, case=case, seq=seq, input=case.input, expected=case.expected, output=output,
                                   ms=ms, error=error[:600])


def _analyzer_step(run: BenchmarkRun):
    def step(case: BenchmarkCase) -> tuple[dict, int]:
        out, ms = _call(run, client.run, "analyzer", run.provider, run.model, case.input, retry=False)
        if "prompt_version" not in run.metrics:
            run.metrics["prompt_version"] = out["prompt_version"]
            BenchmarkRun.objects.filter(pk=run.pk).update(metrics=run.metrics)
        elif run.metrics["prompt_version"] != out["prompt_version"]:        # 다른 프롬프트의 응답이 한 실행에 섞이지 않게
            raise Dead("프롬프트가 바뀌어 이어서 실행할 수 없습니다. 새로 실행하세요.")
        return {"analysis": out["analysis"], "raw": out["raw"]}, ms
    return step


def _embedding_step(run: BenchmarkRun):
    """도서 벡터를 준비하고, 질문 하나의 전체 도서 순위를 만드는 함수를 돌려줌."""
    def embed(*args, **kwargs):
        return _call(run, client.embed, *args, **kwargs)

    books = list(benchmark.searchable_books())
    run.total += len(books)
    benchmark._save(run, "total")
    embed(run.provider, run.model, ["준비"], "query")       # 모델을 올리는 시간을 응답 시간에서 뺌
    vectors, _ = benchmark.book_vectors(run, books, embed)

    def step(case: BenchmarkCase) -> tuple[dict, int]:
        found, ms = embed(run.provider, run.model, [case.input], "query", normalize=True)
        q = benchmark._normalize(found[0])
        ranked = sorted(((pk, sum(map(mul, q, v))) for pk, v in vectors.items()), key=lambda x: -x[1])
        keywords = keywords_of(case)
        return {"ranked": ranked, "rules": _call(run, client.rank, case.input, keywords, ranked, pace=False), "keywords": keywords}, ms
    return step


def _run(run: BenchmarkRun) -> None:
    cases, reps, done = cases_for(run.role), run.metrics.get("reps", 1), _done(run)
    if not cases:
        raise Dead("정답이 있는 질문이 없습니다. 정답표를 먼저 채우세요.")
    todo = [(nth, c.pk) for nth in range(1, reps + 1) for c in cases if (c.pk, c.input, nth) not in done]   # 한 바퀴씩
    run.total, run.progress = len(cases) * reps, len(cases) * reps - len(todo)
    benchmark._save(run, "total")
    benchmark._save(run, "progress")
    step = (_analyzer_step if run.role == Area.EVAL_ANALYZER else _embedding_step)(run)

    errors, failed_in_row = 0, 0
    for nth, case_id in todo:
        case = BenchmarkCase.objects.filter(pk=case_id, is_active=True).first()     # 실행 중에 고치거나 지웠을 수 있음
        if case and has_answer(case, run.role):
            try:
                output, ms = step(case)
                _store(run, case, {"nth": nth, **output}, ms)
                failed_in_row = 0
            except client.ModelApiError as exc:
                if exc.code in _FORMAT_CODES:       # 형식을 못 지킨 것도 모델의 실력 → 모든 항목이 빠진 응답으로 남김
                    _store(run, case, {"nth": nth, "format_error": True}, error=str(exc))
                    failed_in_row = 0
                else:                               # 응답이 없는 것으로 두어 점수의 분모에서 빠짐
                    errors, failed_in_row = errors + 1, failed_in_row + 1
                    if failed_in_row >= DEAD_AFTER:
                        raise Dead(str(exc)) from exc
        run.progress += 1
        benchmark._save(run, "progress")
    if errors == len(todo) and not done and todo:
        raise Dead("모든 질문에서 응답을 받지 못했습니다.")
    run.metrics["errors"] = errors


def execute(run: BenchmarkRun) -> None:
    if not BenchmarkRun.objects.filter(pk=run.pk, status=Status.QUEUED).update(status=Status.RUNNING):
        return      # 대기 중에 중지함
    try:
        _run(run)
        run.status = Status.DONE
    except Cancelled:       # 중지하거나 지움 → 상태는 화면에서 이미 바꿈
        return
    except Paused as exc:
        run.status, run.error = Status.FAILED, str(exc)[:600]
    except (Dead, client.ModelApiError) as exc:
        run.status, run.error = Status.FAILED, str(exc)[:600]
        run.metrics["dead"] = True
    except Exception as exc:
        logger.exception("모델 평가 실패 (run=%s)", run.pk)
        run.status, run.error = Status.FAILED, f"{type(exc).__name__}: {exc}"[:600]
    times = list(run.results.filter(ms__isnull=False).values_list("ms", flat=True))
    run.metrics.update(ms=round(statistics.median(times)) if times else None, cases=run.results.values("case").distinct().count())
    BenchmarkRun.objects.filter(pk=run.pk, status=Status.RUNNING).update(
        status=run.status, error=run.error, metrics=run.metrics, finished_at=timezone.now())


def stop(run_id: int) -> bool:
    """대기 중이거나 실행 중인 평가를 멈춤. 작업 스레드는 다음 호출 전에 알아차림."""
    return bool(BenchmarkRun.objects.filter(pk=run_id, role__in=benchmark.EVAL_RUNS, status__in=[Status.QUEUED, Status.RUNNING]).update(
        status=Status.FAILED, error="중지했습니다.", finished_at=timezone.now()))


# ── 화면에 쓸 실행 ────────────────────────────────────────────

def can_resume(run: BenchmarkRun) -> bool:
    return run.status == Status.FAILED and not run.metrics.get("dead")


def shown_runs(role: str) -> list[BenchmarkRun]:
    """결과 화면에 쓸 실행: 모델마다 가장 최근에 완료한 1건. 완료한 적이 없으면 응답이 있는 멈춘 실행."""
    out: dict[tuple[str, str], BenchmarkRun] = {}
    done = BenchmarkRun.objects.filter(role=role, status=Status.DONE)
    stopped = BenchmarkRun.objects.filter(role=role, status=Status.FAILED, results__isnull=False).distinct()
    for runs in (done, stopped):
        for r in runs.order_by("-finished_at", "-id"):
            out.setdefault((r.provider, r.model), r)
    return list(out.values())


def jobs() -> list[BenchmarkRun]:
    """모델마다 마지막 실행이 아직 끝나지 않았거나 멈춘 것 (진행 표시·이어서 실행용)."""
    latest = BenchmarkRun.objects.filter(role__in=benchmark.EVAL_RUNS).order_by("role", "provider", "model", "-created_at", "-id") \
        .distinct("role", "provider", "model")
    return sorted((r for r in latest if r.status != Status.DONE), key=lambda r: (r.created_at, r.pk))


def estimate(models: list[tuple[str, str]], reps: int) -> tuple[int, int]:
    """분석 평가의 (호출 수, 예상 초). 모델의 최근 중앙값에 호출 간격을 더함."""
    per_model = len(cases_for(Area.EVAL_ANALYZER)) * reps
    seconds = 0.0
    for provider, model in models:
        last = BenchmarkRun.objects.filter(role=Area.EVAL_ANALYZER, provider=provider, model=model, metrics__ms__gt=0) \
            .order_by("-finished_at").first()
        seconds += per_model * ((last.metrics["ms"] if last else DEFAULT_MS) / 1000 + settings.EVAL_CALL_INTERVAL_SEC)
    return per_model * len(models), round(seconds)
