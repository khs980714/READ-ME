"""모델 평가 화면의 JSON API (관리자 전용) — 정답표 · 채점 설정 · 평가 실행."""

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from books.models import Book, BookList, Category
from chat.models import ChatMessage

from . import benchmark, conf, eval_runner, evaluation
from .models import Area, BenchmarkCase, BenchmarkRun
from .views import INPUT_MAX, _error, admin_api

ANSWERS_MAX = 20        # 항목 하나의 정답 수 (같은 말도 하나씩 셈)
WORD_MAX = 200
MODELS_MAX = 50         # 한 번에 고를 수 있는 종류별 모델 수
REPS_MAX = 5
CONFIRM_CALLS = 300     # 분석 호출이 이보다 많으면 확인을 받음


# ── 정답표 ────────────────────────────────────────────────────

def _allowed(field: str) -> set[str] | None:
    """정해진 값만 쓰는 항목의 값 목록. 자유 입력이면 None."""
    return {
        "intent": lambda: set(ChatMessage.QuestionType.values),
        "domains": lambda: set(Category.objects.values_list("name", flat=True)),
        "level": lambda: set(BookList.Difficulty.values),
        "exam_type": lambda: {"필기", "실기"},
    }.get(field, lambda: None)()


def clean_answer(field: str, raw) -> list[list[str]]:
    """[["Colab", "코랩"], ["머신러닝"]] 검사. 같은 값이 다시 나오면 뺌."""
    label = evaluation.FIELDS.get(field)
    if label is None:
        raise benchmark.InvalidCase("알 수 없는 항목입니다.")
    if not isinstance(raw, list) or not all(isinstance(alts, list) and all(isinstance(w, str) for w in alts) for alts in raw):
        raise benchmark.InvalidCase(f"{label}: 잘못된 형식입니다.")
    out, seen = [], set()
    for alts in raw:
        kept = []
        for w in map(str.strip, alts):
            if w and evaluation.norm(w) not in seen:
                seen.add(evaluation.norm(w))
                kept.append(w)
        if kept:
            out.append(kept)
    words = [w for alts in out for w in alts]
    if len(words) > ANSWERS_MAX or any(len(w) > WORD_MAX for w in words):
        raise benchmark.InvalidCase(f"{label}: 정답은 {ANSWERS_MAX}개, 하나에 {WORD_MAX}자까지 넣을 수 있습니다.")
    allowed = _allowed(field)
    if allowed is not None and (bad := [w for w in words if w not in allowed]):
        raise benchmark.InvalidCase(f"{label}에 없는 값입니다: {', '.join(bad[:5])}")
    return out


def _clean_codes(raw, current: list[str]) -> list[str]:
    """있는 도서 코드만. 이미 정답에 있던 코드는 도서가 지워졌어도 남김."""
    if not isinstance(raw, list) or not all(isinstance(c, str) for c in raw):
        raise benchmark.InvalidCase("도서: 잘못된 형식입니다.")
    codes = list(dict.fromkeys(c.strip().upper() for c in raw if c.strip()))
    known = set(Book.objects.filter(book_code__in=codes).values_list("book_code", flat=True)) | set(current)
    if missing := [c for c in codes if c not in known]:
        raise benchmark.InvalidCase("없는 도서 코드입니다: " + ", ".join(missing[:5]))
    return codes


def merge_expected(expected: dict, data: dict) -> dict:
    """보낸 항목만 바꾼 expected. 빈 목록이면 그 항목을 지움. 나머지(holdout 등)는 그대로 둠."""
    out = {**expected}
    if "answers" in data:
        if not isinstance(data["answers"], dict):
            raise benchmark.InvalidCase("정답: 잘못된 형식입니다.")
        answers = {**expected.get("answers", {}), **{f: clean_answer(f, v) for f, v in data["answers"].items()}}
        out["answers"] = {f: v for f, v in answers.items() if v}
    if "book_codes" in data:
        out["book_codes"] = _clean_codes(data["book_codes"], expected.get("book_codes", []))
    return {k: v for k, v in out.items() if v}


def _question(raw) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    if not 0 < len(text) <= INPUT_MAX:
        raise benchmark.InvalidCase(f"질문은 1~{INPUT_MAX}자여야 합니다.")
    return text


def _case_json(c: BenchmarkCase) -> dict:
    return {"id": c.pk, "input": c.input, "answers": c.expected.get("answers", {}), "book_codes": c.expected.get("book_codes", []),
            "is_active": c.is_active}


def _run_json(r: BenchmarkRun) -> dict:
    return {"id": r.pk, "role": r.role, "provider": r.provider, "model": r.model, "status": r.status, "progress": r.progress,
            "total": r.total, "error": r.error, "can_resume": eval_runner.can_resume(r)}


def _settings_json() -> dict:
    columns, rules = conf.eval_settings()
    return {"columns": columns, "rules": {f: rules.get(f, "all") for f in evaluation.FIELDS}}


@require_GET
@admin_api
def api_eval(request):
    benchmark.fail_interrupted()
    return JsonResponse({"cases": [_case_json(c) for c in BenchmarkCase.objects.filter(role=Area.EVAL, is_active=True)],
                         "settings": _settings_json(), "jobs": [_run_json(r) for r in eval_runner.jobs()]})


@require_POST
@admin_api
def api_eval_cases(request):
    """{"input", "answers"?, "book_codes"?}. 지운 질문과 같으면 그 줄을 되살리고 새 정답으로 바꿈."""
    try:
        text = _question(request.json.get("input"))
        with transaction.atomic():
            case = BenchmarkCase.objects.select_for_update().filter(role=Area.EVAL, input=text).first()
            if case and case.is_active:
                return _error("이미 있는 질문입니다.", 409)
            created = case is None
            case = case or BenchmarkCase(role=Area.EVAL, input=text)
            kept = {k: v for k, v in (case.expected or {}).items() if k not in ("answers", "book_codes")}
            case.expected, case.is_active = merge_expected(kept, request.json), True
            case.save()
    except benchmark.InvalidCase as exc:
        return _error(str(exc))
    except IntegrityError:
        return _error("이미 있는 질문입니다.", 409)
    return JsonResponse(_case_json(case), status=201 if created else 200)


@require_http_methods(["PATCH", "DELETE"])
@admin_api
def api_eval_case(request, case_id):
    """PATCH는 보낸 것만 바꿈 {"input"?, "answers"?: {항목: 정답}, "book_codes"?, "is_active"?}. DELETE는 되돌릴 수 있게 끄기만 함."""
    data = {"is_active": False} if request.method == "DELETE" else request.json
    try:
        with transaction.atomic():
            case = BenchmarkCase.objects.select_for_update().filter(pk=case_id, role=Area.EVAL).first()
            if case is None:
                return _error("질문을 찾을 수 없습니다.", 404)
            if "input" in data:
                case.input = _question(data["input"])
            case.expected = merge_expected(case.expected, data)
            if isinstance(data.get("is_active"), bool):
                case.is_active = data["is_active"]
            case.save()
    except benchmark.InvalidCase as exc:
        return _error(str(exc))
    except IntegrityError:
        return _error("이미 있는 질문입니다.", 409)
    return JsonResponse(_case_json(case))


@require_http_methods(["PATCH"])
@admin_api
def api_eval_settings(request):
    """{"columns"?: [채점할 항목], "rules"?: {항목: "all" | "any"}}"""
    columns, rules = request.json.get("columns"), request.json.get("rules")
    if columns is not None:
        if not isinstance(columns, list) or not columns or any(c not in list(evaluation.FIELDS) for c in columns):
            return _error("채점할 항목을 하나 이상 선택하세요.")
        columns = [f for f in evaluation.FIELDS if f in columns]
    if rules is not None and (not isinstance(rules, dict) or any(
            f not in evaluation.FIELDS or v not in ("all", "any") for f, v in rules.items())):
        return _error("잘못된 요청입니다.")
    with transaction.atomic():
        if columns is not None:
            conf.save(conf.EVAL_COLUMNS_KEY, columns, request.admin_user)
        if rules is not None:
            conf.save(conf.EVAL_RULES_KEY, {**conf.eval_settings()[1], **rules}, request.admin_user)
    return JsonResponse(_settings_json())


# ── 실행 ──────────────────────────────────────────────────────

def _targets(raw) -> list[tuple[str, str]] | None:
    """[{"provider", "model"}] → 중복 없는 (공급자, 모델). 잘못됐으면 None."""
    if not isinstance(raw, list) or not all(
            isinstance(t, dict) and isinstance(t.get("provider"), str) and isinstance(t.get("model"), str)
            and 0 < len(t["provider"]) <= 20 and 0 < len(t["model"]) <= 200 for t in raw):
        return None
    return list(dict.fromkeys((t["provider"], t["model"]) for t in raw))


@require_POST
@admin_api
def api_eval_runs(request):
    """{"analyzers", "embeddings": [{provider, model}], "reps", "confirmed"?}. 분석 호출이 많으면 409와 예상치를 돌려주고 confirmed를 기다림."""
    analyzers, embeddings = (_targets(request.json.get(k, [])) for k in ("analyzers", "embeddings"))
    reps = request.json.get("reps", 1)
    if analyzers is None or embeddings is None or type(reps) is not int or not 1 <= reps <= REPS_MAX:
        return _error("잘못된 요청입니다.")
    if not analyzers and not embeddings:
        return _error("평가할 모델을 선택하세요.")
    if max(len(analyzers), len(embeddings)) > MODELS_MAX:
        return _error(f"모델은 종류별로 {MODELS_MAX}개까지 고를 수 있습니다.")
    for role, chosen in ((Area.EVAL_ANALYZER, analyzers), (Area.EVAL_EMBEDDING, embeddings)):
        if chosen and not eval_runner.cases_for(role):
            return _error(f"{role.label}: 정답이 있는 질문이 없습니다.")
    calls, seconds = eval_runner.estimate(analyzers, reps)
    if calls > CONFIRM_CALLS and request.json.get("confirmed") is not True:
        return JsonResponse({"error": "확인이 필요합니다.", "confirm": {"calls": calls, "seconds": seconds}}, status=409)
    added = (benchmark.enqueue(Area.EVAL_ANALYZER, analyzers, {"reps": reps})
             + benchmark.enqueue(Area.EVAL_EMBEDDING, embeddings, {"reps": 1}))      # 임베딩은 같은 질문이면 늘 같은 벡터
    if not added:
        return _error("선택한 모델은 이미 평가 중입니다.", 409)
    return JsonResponse({"added": len(added), "ids": added}, status=202)


@require_POST
@admin_api
def api_eval_stop(request, run_id):
    if not eval_runner.stop(run_id):
        return _error("진행 중인 평가가 아닙니다.", 409)
    return JsonResponse({"stopped": True})


@require_POST
@admin_api
def api_eval_resume(request, run_id):
    run = BenchmarkRun.objects.filter(pk=run_id, role__in=benchmark.EVAL_RUNS).first()
    if run is None:
        return _error("기록을 찾을 수 없습니다.", 404)
    if not eval_runner.can_resume(run) or not benchmark.resume(run_id):
        return _error("이어서 실행할 수 없는 평가입니다.", 409)
    return JsonResponse({"resumed": True}, status=202)
