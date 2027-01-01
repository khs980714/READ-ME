"""기존 질문 분석·임베딩 벤치마크 문항을 모델 평가의 정답표로 옮깁니다.

    docker exec read-me-backend-1 python manage.py convert_eval_cases            # 미리 보기 (저장하지 않음)
    docker exec read-me-backend-1 python manage.py convert_eval_cases --apply    # 저장

여러 번 실행해도 됩니다: 정답표에 이미 있는 질문(지운 질문 포함)은 건드리지 않습니다.
옛 문항은 그대로 두고, 사용 중인 문항만 옮깁니다. 비어 있는 정답은 채우지 않습니다.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from devtools.models import Area, BenchmarkCase


def converted() -> dict[str, dict]:
    """{질문: 정답표 형식의 expected}. 두 분야에 같은 질문이 있으면 하나로 합침."""
    out: dict[str, dict] = {}
    for c in BenchmarkCase.objects.filter(role__in=[Area.ANALYZER, Area.EMBEDDING], is_active=True).order_by("role", "id"):
        new = out.setdefault(c.input, {})
        if intent := c.expected.get("intent"):
            new.setdefault("answers", {})["intent"] = [[intent]]
        if keywords := c.expected.get("keywords"):
            new.setdefault("answers", {})["keywords"] = [[k] for k in keywords]
        if codes := c.expected.get("book_codes"):
            new["book_codes"] = codes
        if c.expected.get("holdout"):
            new["holdout"] = True
    return out


def _describe(expected: dict) -> str:
    parts = [f"{k}={', '.join(' / '.join(alts) for alts in v)}" for k, v in expected.get("answers", {}).items()]
    if codes := expected.get("book_codes"):
        parts.append(f"도서={', '.join(codes)}")
    return " | ".join(parts + ["검증용"] * bool(expected.get("holdout")))


class Command(BaseCommand):
    help = "기존 벤치마크 문항을 모델 평가 정답표로 옮깁니다. 기본은 미리 보기이고 --apply일 때만 저장합니다."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="미리 보기 대신 실제로 저장")

    @transaction.atomic
    def handle(self, *args, **opts):
        cases = converted()
        have = set(BenchmarkCase.objects.filter(role=Area.EVAL).values_list("input", flat=True))
        new = {q: e for q, e in cases.items() if q not in have}
        for question, expected in new.items():
            self.stdout.write(f"{question}\n    {_describe(expected)}")
        if opts["apply"]:
            BenchmarkCase.objects.bulk_create(BenchmarkCase(role=Area.EVAL, input=q, expected=e) for q, e in new.items())
        summary = f"추가 {len(new)}개 (검증용 {sum('holdout' in e for e in new.values())}개), 이미 있음 {len(cases) - len(new)}개"
        self.stdout.write(self.style.SUCCESS(f"저장했습니다: {summary}" if opts["apply"]
                                             else f"미리 보기: {summary}. 저장하려면 --apply"))
