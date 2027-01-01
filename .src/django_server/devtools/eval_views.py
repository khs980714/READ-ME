"""모델 평가 화면 (관리자 전용) — 정답표 · 채점 설정 · 평가 실행.

화면은 templates/devtools/eval.html 하나이고, 내용은 아래 JSON API로 채웁니다 (static/js/eval.js, eval_*.js).
"""

import csv
import io
import re

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts import roles
from books.models import Book, BookList, Category
from books.services import book_cards_payload
from books.services.synonyms import search_term_groups
from chat.models import ChatMessage

from . import benchmark, conf, eval_results, eval_runner, evaluation
from .models import Area, BenchmarkCase, BenchmarkRun
from .views import INPUT_MAX, _error, admin_api

EXAM_TYPES = ("필기", "실기")
ANSWERS_MAX = 20        # 항목 하나의 정답 수 (같은 말도 하나씩 셈)
WORD_MAX = 200
MODELS_MAX = 50         # 한 번에 고를 수 있는 종류별 모델 수
REPS_MAX = 5
CONFIRM_CALLS = 300     # 분석 호출이 이보다 많으면 확인을 받음
BULK_MAX = 500          # 한 번에 붙여 넣을 수 있는 줄 수
BOOK_HEADS = {"나와야 할 도서", "도서", "도서 코드"}


@roles.admin_required
def page(request):
    options = {
        "intent": [{"id": v, "label": label} for v, label in ChatMessage.QuestionType.choices],
        "domains": [{"id": n, "label": n} for n in Category.objects.order_by("id").values_list("name", flat=True)],
        "level": [{"id": v, "label": v} for v in BookList.Difficulty.values],
        "exam_type": [{"id": v, "label": v} for v in EXAM_TYPES],
    }
    return render(request, "devtools/eval.html", {"config": {
        "fields": [{"id": f, "label": label, "options": options.get(f)} for f, label in evaluation.FIELDS.items()]}})


# ── 정답표 ────────────────────────────────────────────────────

def _allowed(field: str) -> set[str] | None:
    """정해진 값만 쓰는 항목의 값 목록. 자유 입력이면 None."""
    return {
        "intent": lambda: set(ChatMessage.QuestionType.values),
        "domains": lambda: set(Category.objects.values_list("name", flat=True)),
        "level": lambda: set(BookList.Difficulty.values),
        "exam_type": lambda: set(EXAM_TYPES),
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


def _book_ids(cases: list[BenchmarkCase]) -> dict[str, int]:
    """정답 도서 코드 → book_list_id."""
    codes = {code for c in cases for code in c.expected.get("book_codes", [])}
    return dict(Book.objects.filter(book_code__in=codes).values_list("book_code", "book_list_id"))


def _case_json(c: BenchmarkCase, ids: dict[str, int] | None = None) -> dict:
    """books: [[book_list_id, 도서 코드], ...]. 화면은 종 단위로 세고, 도서가 지워졌으면 id가 null."""
    ids = _book_ids([c]) if ids is None else ids
    return {"id": c.pk, "input": c.input, "answers": c.expected.get("answers", {}), "is_active": c.is_active,
            "books": [[ids.get(code), code] for code in c.expected.get("book_codes", [])]}


def _book_json(pk: int, card: dict) -> dict:
    return {"id": pk, **{k: card[k] for k in ("codes", "code_label", "title", "author", "publisher", "difficulty", "categories", "thumbnail")}}


def _search_cards() -> list[dict]:
    """정답으로 고를 수 있는 도서 (검색 대상과 같은 범위), 도서 코드순."""
    cards = book_cards_payload(list(benchmark.searchable_books().values_list("pk", flat=True)))
    return sorted((_book_json(pk, c) for pk, c in cards.items()), key=lambda c: c["codes"][0])


def _hidden_books(ids: dict[str, int]) -> list[dict]:
    """정답에 있지만 검색 대상이 아닌 도서 (비활성, 소개 없음). 화면에서 모르는 사이에 빠지지 않게 함께 보냄."""
    hidden = set(ids.values()) - set(benchmark.searchable_books().filter(pk__in=set(ids.values())).values_list("pk", flat=True))
    books = BookList.objects.filter(pk__in=hidden).select_related("author", "publisher").prefetch_related("categories")
    out = []
    for b in books:
        codes = sorted(code for code, pk in ids.items() if pk == b.pk)
        out.append(_book_json(b.pk, {
            "codes": codes, "code_label": codes[0], "title": b.full_title, "author": b.get_author_display(), "publisher": b.publisher.name,
            "difficulty": b.difficulty or "", "categories": [c.name for c in b.categories.all()], "thumbnail": b.get_thumbnail_url() or ""}))
    return out


def _run_json(r: BenchmarkRun) -> dict:
    return {"id": r.pk, "role": r.role, "provider": r.provider, "model": r.model, "status": r.status, "progress": r.progress,
            "total": r.total, "error": r.error, "can_resume": eval_runner.can_resume(r)}


def _settings_json() -> dict:
    columns, rules = conf.eval_settings()
    return {"columns": columns, "rules": {f: rules.get(f, "all") for f in evaluation.FIELDS}}


@require_GET
@admin_api
def api_eval(request):
    """정답표 화면에 필요한 것 전부. ?jobs=1이면 진행 중인 실행만 (3초마다 확인)."""
    benchmark.fail_interrupted()
    jobs = [_run_json(r) for r in eval_runner.jobs()]
    if request.GET.get("jobs"):
        return JsonResponse({"jobs": jobs})
    cases = list(BenchmarkCase.objects.filter(role=Area.EVAL, is_active=True).order_by("-id"))
    ids = _book_ids(cases)
    return JsonResponse({"cases": [_case_json(c, ids) for c in cases], "hidden_books": _hidden_books(ids),
                         "settings": _settings_json(), "jobs": jobs})


@require_GET
@admin_api
def api_eval_books(request):
    """도서 선택 화면의 도서. ?q=가 있으면 도서 목록과 같은 동의어로 제목·저자·도서 코드를 찾은 id만."""
    cards = _search_cards()
    if (q := request.GET.get("q")) is None:
        return JsonResponse({"books": cards})
    groups = [[t.lower() for t in g] for g in search_term_groups(q)]
    text = {c["id"]: " ".join([c["title"], c["author"], *c["codes"]]).lower() for c in cards}
    return JsonResponse({"ids": [pk for pk, t in text.items() if all(any(w in t for w in g) for g in groups)]})


@require_POST
@admin_api
def api_eval_cases(request):
    """{"input", "answers"?, "book_codes"?}. 지운 질문과 같으면 그 줄을 되살리고 새 정답으로 바꿈."""
    try:
        case, created = add_case(request.json)
    except DuplicateCase as exc:
        return _error(str(exc), 409)
    except benchmark.InvalidCase as exc:
        return _error(str(exc))
    return JsonResponse(_case_json(case), status=201 if created else 200)


class DuplicateCase(benchmark.InvalidCase):
    pass


def add_case(data: dict) -> tuple[BenchmarkCase, bool]:
    text = _question(data.get("input"))
    try:
        with transaction.atomic():
            case = BenchmarkCase.objects.select_for_update().filter(role=Area.EVAL, input=text).first()
            if case and case.is_active:
                raise DuplicateCase("이미 있는 질문입니다.")
            created = case is None
            case = case or BenchmarkCase(role=Area.EVAL, input=text)
            kept = {k: v for k, v in (case.expected or {}).items() if k not in ("answers", "book_codes")}
            case.expected, case.is_active = merge_expected(kept, data), True
            case.save()
    except IntegrityError as exc:
        raise DuplicateCase("이미 있는 질문입니다.") from exc
    return case, created


# ── 붙여넣기 ──────────────────────────────────────────────────

def _cell_answers(field: str, cell: str) -> list[list[str]]:
    """셀 하나 → 정답. 쉼표·줄바꿈은 여러 값, 앞뒤에 공백이 있는 " / "는 같은 말 (UX/UI는 한 낱말)."""
    codes = {label: v for v, label in ChatMessage.QuestionType.choices} if field == "intent" else {}
    return [[codes.get(w.strip(), w.strip()) for w in re.split(r"\s+/\s+", part.strip())] for part in re.split(r"[,\n]", cell) if part.strip()]


def parse_sheet(text: str, columns: list[str]) -> list[tuple[int, dict | str]]:
    """스프레드시트에서 복사한 글 → [(줄 번호, 질문 데이터 또는 읽지 못한 이유)]. 빈 줄은 뺌.

    첫 줄에 "질문"이 있으면 제목 이름으로 열을 맞추고, 없으면 질문 + columns(화면에 보이는 항목) + 도서 순서로 봄.
    """
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text.replace("\r\n", "\n")), delimiter="\t")]
    fields = {label: f for f, label in evaluation.FIELDS.items()}
    heads, start = ["input", *columns, "book_codes"], 0
    if rows and "질문" in rows[0]:
        heads = ["input" if h == "질문" else "book_codes" if h in BOOK_HEADS else fields.get(h, f"?{h}") for h in rows[0]]
        start = 1
    out = []
    for n, row in enumerate(rows[start:], start + 1):
        if not any(row):
            continue
        cells = {h: c for h, c in zip(heads, row) if c}
        if unknown := [h[1:] or "(빈 제목)" for h in cells if h.startswith("?")]:
            out.append((n, f"알 수 없는 열입니다: {', '.join(unknown)}"))
        elif len(row) > len(heads) and any(row[len(heads):]):
            out.append((n, "열이 더 많습니다."))
        else:
            out.append((n, {"input": cells.get("input", ""), "book_codes": re.split(r"[,\s]+", cells.get("book_codes", "")),
                            "answers": {f: _cell_answers(f, c) for f, c in cells.items() if f in evaluation.FIELDS}}))
    return out


@require_POST
@admin_api
def api_eval_bulk(request):
    """{"text": 복사한 표, "columns": 화면에 보이는 항목}. 잘못된 줄은 건너뛰고 줄 번호와 이유를 돌려줌."""
    text, columns = request.json.get("text"), request.json.get("columns", [])
    if not isinstance(text, str) or not isinstance(columns, list) or any(c not in list(evaluation.FIELDS) for c in columns):
        return _error("잘못된 요청입니다.")
    try:
        rows = parse_sheet(text, columns)
    except csv.Error:
        return _error("표를 읽지 못했습니다.")
    if len(rows) > BULK_MAX:
        return _error(f"한 번에 {BULK_MAX}줄까지 붙여 넣을 수 있습니다.")
    added, problems = [], []
    for line, data in rows:
        try:
            if isinstance(data, str):
                raise benchmark.InvalidCase(data)
            added.append(add_case(data)[0])
        except benchmark.InvalidCase as exc:
            problems.append({"line": line, "input": data["input"][:80] if isinstance(data, dict) else "", "reason": str(exc)})
    ids = _book_ids(added)
    return JsonResponse({"added": [_case_json(c, ids) for c in added], "problems": problems})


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


# ── 결과 ──────────────────────────────────────────────────────

def _active_case(case_id: int) -> BenchmarkCase | None:
    return BenchmarkCase.objects.filter(pk=case_id, role=Area.EVAL, is_active=True).first()


@require_GET
@admin_api
def api_eval_analysis(request):
    """모델 비교와 질문별 결과. ?run=<실행 id>면 질문별 결과는 그 모델만."""
    run = request.GET.get("run", "")
    return JsonResponse(eval_results.analysis(int(run) if run.isdecimal() else None))


@require_GET
@admin_api
def api_eval_analysis_case(request, case_id):
    if (case := _active_case(case_id)) is None:
        return _error("질문을 찾을 수 없습니다.", 404)
    return JsonResponse(eval_results.analysis_case(case))


def _by(request) -> str:
    return "rules" if request.GET.get("by") == "rules" else "vector"


@require_GET
@admin_api
def api_eval_embedding(request):
    """모델 비교와 질문별 비율. ?by=vector(임베딩만) 또는 rules(규칙 적용). strip: 1 = 정답, 0 = 섞인 도서."""
    return JsonResponse(eval_results.embedding(_by(request)))


@require_GET
@admin_api
def api_eval_embedding_case(request, case_id):
    if (case := _active_case(case_id)) is None:
        return _error("질문을 찾을 수 없습니다.", 404)
    return JsonResponse(eval_results.embedding_case(case, _by(request)))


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
