"""기본 벤치마크 문항과 이전 측정 결과를 넣습니다 (devtools/seed/benchmark.json).

    docker exec read-me-backend-1 python manage.py seed_benchmark

여러 번 실행해도 됩니다: 이미 있는 문항(같은 입력)과 결과(같은 모델·측정 시각)는 건드리지 않습니다.
단, 정답 도서가 기본 문항과 같은 임베딩 문항에 규칙용 키워드가 없으면 그 값만 채웁니다.
"""

import json
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from devtools.models import BenchmarkCase, BenchmarkNode, BenchmarkResult, BenchmarkRun, Role

SEED = Path(__file__).resolve().parents[2] / "seed" / "benchmark.json"


def _add_results(run: BenchmarkRun, rows: list[dict]) -> None:
    cases = {c.input: c for c in BenchmarkCase.objects.filter(role=run.role)}
    for seq, r in enumerate(rows, 1):
        nodes = r.pop("nodes", [])
        result = BenchmarkResult.objects.create(run=run, seq=seq, case=cases.get(r["input"]), **r)
        BenchmarkNode.objects.bulk_create(BenchmarkNode(result=result, seq=n, **node) for n, node in enumerate(nodes, 1))


class Command(BaseCommand):
    help = "기본 벤치마크 문항과 이전 측정 결과를 넣습니다."

    @transaction.atomic
    def handle(self, *args, **options):
        data = json.loads(SEED.read_text(encoding="utf-8"))
        cases = runs = filled = 0
        for c in data["cases"]:
            case, created = BenchmarkCase.objects.get_or_create(
                role=c["role"], input=c["input"], defaults={"expected": c["expected"], "note": c.get("note", "")})
            cases += created
            if (not created and case.role == Role.EMBEDDING and "keywords" not in case.expected
                    and case.expected.get("book_codes") == c["expected"]["book_codes"]):
                case.expected = c["expected"]
                case.save(update_fields=["expected"])
                filled += 1
        for r in data["runs"]:
            finished = datetime.fromisoformat(r["finished_at"])
            run, created = BenchmarkRun.objects.get_or_create(
                role=r["role"], provider=r["provider"], model=r["model"], finished_at=finished,
                defaults={"status": BenchmarkRun.Status.DONE, "created_at": finished, "metrics": r["metrics"],
                          "role_models": r.get("role_models", {}), "note": r["note"]})
            if created:
                _add_results(run, r["results"])
            runs += created
        self.stdout.write(self.style.SUCCESS(f"문항 {cases}개, 결과 {runs}개 추가, 키워드 {filled}개 채움"))
