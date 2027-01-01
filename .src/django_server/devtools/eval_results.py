"""모델 평가 결과 — 저장된 응답을 지금 정답으로 채점해 화면에 보낼 모양으로 만듦 (점수는 저장하지 않음)."""

from collections import Counter, defaultdict

from books.models import Book, BookList

from . import benchmark, conf, eval_runner, evaluation
from .models import Area, BenchmarkCase, BenchmarkResult, BenchmarkRun


def _run_json(run: BenchmarkRun) -> dict:
    return {"id": run.pk, "provider": run.provider, "model": run.model, "prompt_version": run.metrics.get("prompt_version", "")}


def _by_case(runs: list[BenchmarkRun], case_ids: list[int]) -> dict[int, dict[int, list[BenchmarkResult]]]:
    """{질문 id: {실행 id: 응답들(받은 순서)}}"""
    out: dict[int, dict[int, list[BenchmarkResult]]] = defaultdict(lambda: defaultdict(list))
    for r in BenchmarkResult.objects.filter(run__in=runs, case_id__in=case_ids).only("run_id", "case_id", "input", "output").order_by("run_id", "seq"):
        out[r.case_id][r.run_id].append(r)
    return out


def _cases() -> list[BenchmarkCase]:
    return list(BenchmarkCase.objects.filter(role=Area.EVAL, is_active=True).order_by("-id"))


def _score(hit: int, total: int) -> dict:
    return {"hit": hit, "total": total, "pct": evaluation.percent(hit, total)}


# ── 질문 분석 ─────────────────────────────────────────────────

def analysis(run_id: int | None = None) -> dict:
    """모델 비교(모든 모델)와 질문별 결과. run_id가 있으면 질문별 결과는 그 실행만."""
    columns, rules = conf.eval_settings()
    cases, runs = _cases(), eval_runner.shown_runs(Area.EVAL_ANALYZER)
    targets = {c.pk for c in cases if eval_runner.has_answer(c, Area.EVAL_ANALYZER)}
    results = _by_case(runs, [c.pk for c in cases])
    graded = {c.pk: {run: [g for r in rs if (g := evaluation.grade_result(c, r, columns, rules)) is not None]
                     for run, rs in results[c.pk].items()} for c in cases}

    models = []
    for run in runs:
        tally = evaluation.tally(g for by_run in graded.values() for g in by_run.get(run.pk, []))
        models.append({**_run_json(run), "cases": sum(bool(graded[pk].get(run.pk)) for pk in targets), "targets": len(targets),
                       "total": _score(*tally["total"]), "fields": {f: _score(*tally.get(f, (0, 0))) for f in columns}})
    models.sort(key=lambda m: -1 if m["total"]["pct"] is None else m["total"]["pct"], reverse=True)

    rows = []
    for c in cases:
        grades = [g for run, gs in graded[c.pk].items() if run_id in (None, run) for g in gs]
        answers = c.expected.get("answers", {})
        items = {f: [{"alts": alts, "hit": sum(g[f]["hits"][n] for g in grades)}
                     for n, alts in enumerate(evaluation.items_of(answers.get(f, []), rules.get(f, "all")))] for f in columns}
        rows.append({"id": c.pk, "n": len(grades), "items": items, **_score(*evaluation.tally(grades)["total"])})
    # 낮은 비율부터. 정답이 없어 비율이 없는 질문, 미평가 질문 순으로 뒤에 둠
    rows.sort(key=lambda r: (not r["n"], r["pct"] is None, r["pct"] or 0))
    return {"models": models, "cases": rows, "waiting": sum(not any(graded[pk].values()) for pk in targets)}


def analysis_case(case: BenchmarkCase) -> dict:
    """질문 하나의 모든 응답과 정답 밖 값 모음."""
    columns, rules = conf.eval_settings()
    runs = sorted(eval_runner.shown_runs(Area.EVAL_ANALYZER), key=lambda r: (r.provider, r.model))
    answers = case.expected.get("answers", {})
    results = _by_case(runs, [case.pk])[case.pk]
    items = {f: evaluation.items_of(answers.get(f, []), rules.get(f, "all")) for f in columns}
    rows, bag = [], {}
    for run in runs:
        for r in results.get(run.pk, []):
            if (grades := evaluation.grade_result(case, r, columns, rules)) is None:
                continue
            got = evaluation.analysis_of(r.output)
            cells = {}
            for f, g in grades.items():
                extra = list({evaluation.norm(v): v for v in reversed(g["extra"])}.values())[::-1]      # 한 응답에 같은 값이 두 번이면 한 번만
                cells[f] = {"hit": [v for v in evaluation.values_of(f, got) if v not in g["extra"]],
                            "miss": [alts for alts, ok in zip(items[f], g["hits"]) if not ok], "extra": extra}
                for v in extra:
                    bag.setdefault((f, evaluation.norm(v)), {"field": f, "value": v, "count": 0})["count"] += 1
            rows.append({"run": run.pk, "nth": r.output.get("nth", 1), "cells": cells, **_score(*evaluation.tally([grades])["total"]),
                         "format_error": bool(r.output.get("format_error")), "raw": r.output.get("raw")})
    order = {f: n for n, f in enumerate(columns)}
    return {"runs": [_run_json(r) for r in runs], "answer": items, "rows": rows,
            "extras": sorted(bag.values(), key=lambda x: (-x["count"], order[x["field"]]))}


# ── 임베딩 검색 ───────────────────────────────────────────────

AFTER = 3       # 조회 순위에서 마지막 정답 뒤에 더 보여 줄 도서 수


class _Books:
    """채점에 쓰는 도서 정보 (요청 한 번 동안만)."""

    def __init__(self, cases: list[BenchmarkCase]):
        codes = {code for c in cases for code in c.expected.get("book_codes", [])}
        self.ids = dict(Book.objects.filter(book_code__in=codes).values_list("book_code", "book_list_id"))
        self.searchable = set(benchmark.searchable_books().values_list("pk", flat=True))
        self.info = {b.pk: {"title": b.full_title, "category": min((c.name for c in b.categories.all()), default="")}
                     for b in BookList.objects.prefetch_related("categories")}

    def answer(self, case: BenchmarkCase) -> set[int]:
        return {self.ids[code] for code in case.expected.get("book_codes", []) if code in self.ids}

    def mixed(self, ids) -> list[list]:
        """섞인 도서의 첫 번째 카테고리(이름순)별 수, 많은 순 [[이름, 수], ...]"""
        count = Counter(self.info[i]["category"] or "분류 없음" for i in ids)
        return [[name, n] for name, n in sorted(count.items(), key=lambda x: (-x[1], x[0]))]


def _ranked(case: BenchmarkCase, result: BenchmarkResult, books: _Books, by: str) -> dict | None:
    """채점 결과에 도서 순서와 막대를 더함. 미평가면 None."""
    if by == "rules" and result.output.get("keywords", []) != eval_runner.keywords_of(case):
        return None     # 규칙 순서는 실행할 때의 키워드로 만든 것
    answer = books.answer(case)
    score = evaluation.score_ranking(case, result, answer, books.searchable, by)
    if score is None:
        return None
    order = evaluation.ranking_of(result.output, books.searchable, by)
    seen = order[:score["until"]]
    return {**score, "order": order, "seen": seen, "answer": answer, "mixed": [i for i in seen if i not in answer]}


def _latest(case: BenchmarkCase, results: list[BenchmarkResult], books: _Books, by: str) -> tuple[BenchmarkResult, dict] | None:
    """채점할 수 있는 마지막 응답 (질문을 고치고 이어서 실행하면 한 질문에 응답이 둘일 수 있음)."""
    return next(((r, x) for r in reversed(results) if (x := _ranked(case, r, books, by))), None)


def _ranking_json(r: dict) -> dict:
    return {"found": r["found"], "until": r["until"], "pct": evaluation.percent(r["found"], r["until"]),
            "threshold": None if r["threshold"] is None else evaluation.floor3(r["threshold"]),
            "strip": "".join("1" if i in r["answer"] else "0" for i in r["seen"])}


def embedding(by: str) -> dict:
    cases = eval_runner.cases_for(Area.EVAL_EMBEDDING)
    runs, books = eval_runner.shown_runs(Area.EVAL_EMBEDDING), _Books(cases)
    results = _by_case(runs, [c.pk for c in cases])
    ranked = {c.pk: {run: found[1] for run, rs in results[c.pk].items() if (found := _latest(c, rs, books, by))} for c in cases}

    models = []
    for run in runs:
        rs = [by_run[run.pk] for by_run in ranked.values() if run.pk in by_run]
        thresholds = [r["threshold"] for r in rs if r["threshold"] is not None]
        # 모든 질문이 100%일 때만 100으로 보이게 percent()를 씀
        models.append({**_run_json(run), "cases": len(rs), "targets": len(cases), "pct": evaluation.percent(sum(r["found"] / r["until"] for r in rs), len(rs)),
                       "clean": sum(not r["mixed"] for r in rs), "threshold": evaluation.floor3(min(thresholds)) if thresholds else None,
                       "mixed": books.mixed(i for r in rs for i in r["mixed"])[:2]})
    models.sort(key=lambda m: -1 if m["pct"] is None else m["pct"], reverse=True)

    rows = [{"id": c.pk, "need": len(books.answer(c)), "runs": {run: _ranking_json(r) for run, r in ranked[c.pk].items()}} for c in cases]
    rows.sort(key=lambda r: (not r["runs"], sum(x["found"] / x["until"] for x in r["runs"].values()) / (len(r["runs"]) or 1), -r["id"]))
    return {"models": models, "cases": rows, "waiting": sum(not r["runs"] for r in rows)}


def embedding_case(case: BenchmarkCase, by: str) -> dict:
    """질문 하나의 모델별 조회 순위: 마지막 정답까지와 그 뒤 3권."""
    runs, books = eval_runner.shown_runs(Area.EVAL_EMBEDDING), _Books([case])
    results, answer = _by_case(runs, [case.pk])[case.pk], books.answer(case)
    columns = []
    for run in runs:
        if found := _latest(case, results.get(run.pk, []), books, by):
            result, r = found
            sims = {i: s for i, s in result.output["ranked"]}
            columns.append({**_run_json(run), **_ranking_json(r), "mixed": books.mixed(r["mixed"]), "books": [
                {"id": i, **books.info[i], "ok": i in answer, "sim": evaluation.floor3(sims[i])} for i in r["order"][:r["until"] + AFTER]]})
    columns.sort(key=lambda c: -c["pct"])
    return {"need": len(answer), "skipped": len(answer - books.searchable), "models": columns}
