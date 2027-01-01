"""개발자 페이지 (관리자 전용) — 운영(모델·서비스 상태) · 벤치마크.

화면은 templates/devtools/index.html 하나이고, 탭 내용은 아래 JSON API로 채웁니다 (static/js/devtools.js).
"""

import json
from functools import wraps

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts import roles
from books.models import BookList
from books.services import book_cards_payload
from chat.models import ChatMessage

from . import benchmark, client, conf, health
from .models import Area, BenchmarkCase, BenchmarkRun, ModelHealth, Role

INPUT_MAX = 4000
HISTORY_PAGE = 20


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


def admin_api(view):
    """관리자가 아니면 403 JSON. 본문이 있으면 request.json에 dict로 담음."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not roles.has_role(request, roles.ADMIN):
            return _error("관리자만 사용할 수 있습니다.", 403)
        request.json = {}
        if request.method in ("POST", "PATCH") and request.body:
            try:
                request.json = json.loads(request.body)
            except ValueError:
                return _error("잘못된 요청입니다.")
            if not isinstance(request.json, dict):
                return _error("잘못된 요청입니다.")
        return view(request, *args, **kwargs)
    return wrapper


@roles.admin_required
def index(request):
    return render(request, "devtools/index.html", {"config": {
        "roles": [{"id": r.value, "label": r.label, "kind": "embedding" if r == Role.EMBEDDING else "llm"} for r in Role],
        "areas": [{"id": a.value, "label": a.label,
                   "metrics": [{"key": k, "label": label, "format": f} for k, label, f in benchmark.METRICS[a]]} for a in benchmark.AREAS],
        "bench_areas": [a.value for a in benchmark.SCREEN_AREAS],
        "flow_roles": [r.value for r in benchmark.FLOW_ROLES],
        "nodes": benchmark.NODES,
        "formats": [{"id": v, "label": label} for v, label in benchmark.FORMATS.items()],
        "intents": [{"id": v, "label": label} for v, label in ChatMessage.QuestionType.choices],
        "difficulties": BookList.Difficulty.values,
    }})


# ── 운영: 모델 ──────────────────────────────────────────────────────

@require_GET
@admin_api
def api_catalog(request):
    try:
        data = client.catalog()
    except client.ModelApiError as exc:
        return _error(f"모델 목록을 가져오지 못했습니다 ({exc.code}): {exc.message}", 502)
    return JsonResponse({**data, "streaming": conf.streaming_enabled()})


@require_POST
@admin_api
def api_settings(request):
    """{"streaming": bool} 또는 {"role", "provider", "model"}. 모델은 실제로 응답하는지 확인한 뒤에만 저장."""
    if "streaming" in request.json:
        value = request.json["streaming"]
        if not isinstance(value, bool):
            return _error("잘못된 요청입니다.")
        conf.save(conf.STREAMING_KEY, value, request.admin_user)
        return JsonResponse({"streaming": value})

    role, provider, model = (request.json.get(k) for k in ("role", "provider", "model"))
    if role not in Role.values or not isinstance(provider, str) or not isinstance(model, str) or not model:
        return _error("모델을 선택하세요.")
    try:
        if role == Role.EMBEDDING and (problem := _embedding_problem(provider, model)):
            return _error(problem, 409)
        result = client.check([{"role": role, "provider": provider, "model": model}])[0]
    except client.ModelApiError as exc:
        return _error(f"확인하지 못했습니다 ({exc.code}): {exc.message}", 502)
    if not result["ok"]:
        if provider == "local":
            client.sync_local(force=True)       # 확인하느라 올린 모델을 내리고 원래 선택으로
        return _error(f"응답하지 않는 모델이라 저장하지 않았습니다 ({result['error_code']}): {result['error_message']}", 409)
    conf.save(conf.model_key(role), {"provider": provider, "model": model}, request.admin_user)
    # 서버 상태에 바꾼 모델이 바로 보이게. 고장 난 모델을 바꿔서 해결했으면 복구 알림도 보냄
    health.record_and_notify([result], ModelHealth.Trigger.MANUAL)
    if role == Role.EMBEDDING:
        client.sync_local(force=True)
    return JsonResponse({"role": role, "provider": provider, "model": model, "latency_ms": result["latency_ms"]})


def _embedding_problem(provider: str, model: str) -> str:
    """저장된 도서 벡터와 비교할 수 없는 모델이면 이유. 바꾸면 검색 결과가 무의미해지므로 막음."""
    data = client.catalog()
    spaces = {(p["id"], m["id"]): m["space"] for p in data["providers"] for m in p["embedding"]}
    space = spaces.get((provider, model))
    if space is None:
        return "지금 쓸 수 없는 모델입니다."
    if space != data["current"]["embedding"]["space"]:
        return ("저장된 도서 벡터와 호환되지 않는 모델입니다. 바꾸려면 도서 벡터를 전부 다시 만들어야 합니다 "
                "(차원 마이그레이션 → reembed_books → 추천 임계값 재조정).")
    return ""


# ── 운영: 상태 ─────────────────────────────────────────────────

def _health_json(h: ModelHealth) -> dict:
    return {"role": h.role, "label": Role(h.role).label, "provider": h.provider, "model": h.model, "ok": h.ok,
            "error_code": h.error_code, "error_message": h.error_message, "latency_ms": h.latency_ms,
            "checked_at": h.checked_at.isoformat()}


def _models_json() -> dict:
    latest = health.latest()
    return {
        "models": [_health_json(latest[r]) if r in latest else {"role": r, "label": Role(r).label, "ok": None}
                   for r in Role.values],
        "next_check_at": health.next_check_at().isoformat(),
        "alert_ready": bool(settings.DISCORD_ALERT_WEBHOOK_URL),
    }


@require_GET
@admin_api
def api_status(request):
    return JsonResponse({"services": health.services(), **_models_json()})


@require_POST
@admin_api
def api_status_check(request):
    health.run_check(ModelHealth.Trigger.MANUAL)
    return JsonResponse(_models_json())


# ── 벤치마크 ─────────────────────────────────────────────

def _run_json(r: BenchmarkRun) -> dict:
    return {"id": r.pk, "role": r.role, "provider": r.provider, "model": r.model, "role_models": r.role_models,
            "question": r.question, "status": r.status,
            "status_label": BenchmarkRun.Status(r.status).label, "progress": r.progress, "total": r.total,
            "metrics": r.metrics, "error": r.error, "note": r.note,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None}


def _case_json(c: BenchmarkCase) -> dict:
    expected = c.expected if c.role in (Area.FLOW, Area.EMBEDDING) else next(iter(c.expected.values()), "")
    return {"id": c.pk, "input": c.input, "expected": expected, "note": c.note,
            "is_active": c.is_active}


def _start_flow(data: dict) -> JsonResponse:
    """{"models": {"analyzer": {provider, model}, "answer": ..., "embedding": ...}, "question"?: 질문 1개}"""
    models, question = data.get("models"), data.get("question", "")
    if not isinstance(models, dict) or not isinstance(question, str) or len(question) > INPUT_MAX:
        return _error("잘못된 요청입니다.")
    chosen = {}
    for role in benchmark.FLOW_ROLES:
        m = models.get(role)
        if not isinstance(m, dict) or not all(isinstance(m.get(k), str) and 0 < len(m[k]) <= n
                                              for k, n in (("provider", 20), ("model", 200))):
            return _error(f"{role.label} 모델을 선택하세요.")
        chosen[role.value] = {"provider": m["provider"], "model": m["model"]}
    try:    # 저장된 도서 벡터로 검색하므로 호환되는 임베딩만
        if problem := _embedding_problem(**chosen[Role.EMBEDDING]):
            return _error(problem, 409)
    except client.ModelApiError as exc:
        return _error(f"확인하지 못했습니다 ({exc.code}): {exc.message}", 502)
    added = benchmark.enqueue_flow(chosen, question.strip())
    if not added:
        return _error("같은 테스트가 이미 진행 중입니다.", 409)
    return JsonResponse({"added": len(added), "ids": added}, status=202)


@require_http_methods(["GET", "POST"])
@admin_api
def api_benchmark(request):
    role = request.GET.get("role") or request.json.get("role")
    if role not in benchmark.AREAS:
        return _error("알 수 없는 모델 종류입니다.")
    if request.method == "POST":
        if role == Area.FLOW:
            return _start_flow(request.json)
        targets = request.json.get("models")
        if not isinstance(targets, list) or not 0 < len(targets) <= 10 or not all(
            isinstance(t, dict) and isinstance(t.get("provider"), str) and isinstance(t.get("model"), str)
            and 0 < len(t["provider"]) <= 20 and 0 < len(t["model"]) <= 200 for t in targets
        ):
            return _error("테스트할 모델을 1~10개 선택하세요.")
        added = benchmark.enqueue(role, [(t["provider"], t["model"]) for t in targets])
        if not added:
            return _error("선택한 모델은 이미 테스트 중입니다.", 409)
        return JsonResponse({"added": len(added), "ids": added}, status=202)

    benchmark.fail_interrupted()
    done = BenchmarkRun.Status.DONE
    return JsonResponse({
        "results": [_run_json(r) for r in benchmark.comparison(role)],
        # 진행 중인 것과 최근 실패 (완료된 것은 비교표에 있음)
        "jobs": [_run_json(r) for r in BenchmarkRun.objects.filter(role=role).exclude(status=done)[:8]],
        "cases": BenchmarkCase.objects.filter(role=role, is_active=True).count(),
    })


@require_http_methods(["GET", "DELETE"])
@admin_api
def api_benchmark_run(request, run_id):
    run = BenchmarkRun.objects.filter(pk=run_id).first()
    if run is None:
        return _error("기록을 찾을 수 없습니다.", 404)
    if request.method == "DELETE":
        run.delete()
        return JsonResponse({"deleted": True})
    return JsonResponse({**_run_json(run), "results": [_result_json(r) for r in run.results.prefetch_related("nodes")]})


def _result_json(r) -> dict:
    return {"input": r.input, "expected": r.expected, "output": r.output, "ok": r.ok, "ms": r.ms, "error": r.error,
            "nodes": [{"node": n.node, "provider": n.provider, "model": n.model, "output": n.output, "next": n.next_node,
                       "ok": n.ok, "ms": n.ms, "error": n.error} for n in r.nodes.all()]}


@require_GET
@admin_api
def api_benchmark_history(request):
    """지난 기록 전부 (최근 순). ?role= 분야, ?q= 모델 이름, ?page=  모델 평가(eval*)는 별도 화면이라 뺌."""
    runs = BenchmarkRun.objects.filter(status=BenchmarkRun.Status.DONE, role__in=benchmark.AREAS).order_by("-finished_at", "-id")
    if role := request.GET.get("role"):
        runs = runs.filter(role=role)
    if q := request.GET.get("q", "").strip():
        runs = runs.filter(model__icontains=q)
    page = request.GET.get("page", "1")
    start = (max(1, int(page)) - 1 if page.isdecimal() else 0) * HISTORY_PAGE
    rows = list(runs[start:start + HISTORY_PAGE + 1])
    return JsonResponse({"runs": [_run_json(r) for r in rows[:HISTORY_PAGE]], "has_next": len(rows) > HISTORY_PAGE})


@require_GET
@admin_api
def api_benchmark_books(request):
    """임베딩 문항의 정답으로 고를 수 있는 도서 (벤치마크가 검색하는 도서와 같은 범위), 도서 코드순."""
    cards = book_cards_payload(list(benchmark.searchable_books().values_list("pk", flat=True))).values()
    keys = ("codes", "title", "author", "difficulty", "thumbnail")
    return JsonResponse({"books": sorted(({k: c[k] for k in keys} for c in cards), key=lambda c: c["codes"][0])})


def _save_case(case: BenchmarkCase, data: dict) -> JsonResponse:
    if "input" in data:
        case.input = str(data["input"] or "").strip()
    if not case.input or len(case.input) > INPUT_MAX:
        return _error(f"입력은 1~{INPUT_MAX}자여야 합니다.")
    if "expected" in data or not case.expected:
        try:
            case.expected = benchmark.clean_expected(case.role, data.get("expected"))
        except benchmark.InvalidCase as exc:
            return _error(str(exc))
    if isinstance(data.get("is_active"), bool):
        case.is_active = data["is_active"]
    created = case.pk is None
    try:
        with transaction.atomic():
            case.save()
    except IntegrityError:
        return _error("같은 입력의 문항이 이미 있습니다.", 409)
    return JsonResponse(_case_json(case), status=201 if created else 200)


@require_http_methods(["GET", "POST"])
@admin_api
def api_cases(request):
    role = request.GET.get("role") or request.json.get("role")
    if role not in benchmark.AREAS:
        return _error("알 수 없는 모델 종류입니다.")
    if request.method == "POST":
        return _save_case(BenchmarkCase(role=role), request.json)
    return JsonResponse({"cases": [_case_json(c) for c in BenchmarkCase.objects.filter(role=role)]})


@require_http_methods(["PATCH", "DELETE"])
@admin_api
def api_case(request, case_id):
    case = BenchmarkCase.objects.filter(pk=case_id).first()
    if case is None:
        return _error("문항을 찾을 수 없습니다.", 404)
    if request.method == "DELETE":
        case.delete()
        return JsonResponse({"deleted": True})
    return _save_case(case, request.json)
