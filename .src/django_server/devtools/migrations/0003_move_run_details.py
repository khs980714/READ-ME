"""BenchmarkRun.details(JSON 목록)를 질문별 행(BenchmarkResult)으로 옮김. 되돌리면 다시 details로 모음."""

from django.db import migrations


def forward(apps, schema_editor):
    Run = apps.get_model("devtools", "BenchmarkRun")
    Result = apps.get_model("devtools", "BenchmarkResult")
    Case = apps.get_model("devtools", "BenchmarkCase")
    for run in Run.objects.all():
        cases = {c.input: c for c in Case.objects.filter(role=run.role)}
        rows = []
        for seq, d in enumerate(run.details, 1):
            case = cases.get(d["input"])
            rows.append(Result(
                run=run, case=case, seq=seq, input=d["input"],
                expected=d.get("expected") or (case.expected if case else {}),     # 임베딩 기록에는 기대 결과가 없었음
                output={k: d[k] for k in ("actual", "p5", "top", "note") if k in d},
                ok=d.get("ok"), ms=d.get("ms"), error=(d.get("error") or "")[:600],
            ))
        Result.objects.bulk_create(rows)


def backward(apps, schema_editor):
    Run = apps.get_model("devtools", "BenchmarkRun")
    Result = apps.get_model("devtools", "BenchmarkResult")
    for run in Run.objects.all():
        run.details = [
            {"input": r.input, "expected": r.expected, "ok": r.ok, "ms": r.ms, **r.output, **({"error": r.error} if r.error else {})}
            for r in Result.objects.filter(run=run).order_by("seq")
        ]
        run.save(update_fields=["details"])


class Migration(migrations.Migration):

    dependencies = [("devtools", "0002_benchmark_results")]

    operations = [migrations.RunPython(forward, backward)]
