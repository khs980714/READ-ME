"""모델 평가 결과 — 저장된 응답을 지금 정답으로 채점해 화면에 보낼 모양으로 만듦 (점수는 저장하지 않음)."""

from collections import defaultdict

from . import conf, eval_runner, evaluation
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
