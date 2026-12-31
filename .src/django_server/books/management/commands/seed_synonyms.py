"""검색 동의어 초기 묶음을 넣습니다 (books/seed/synonyms.json).

    docker exec read-me-backend-1 python manage.py seed_synonyms            # 미리 보기 (저장하지 않음)
    docker exec read-me-backend-1 python manage.py seed_synonyms --apply    # 저장

여러 번 실행해도 됩니다: 표기가 겹치는 묶음에는 없는 표기만 합치고, 모두 있는 묶음은 건드리지 않습니다.
같은 묶음이 FastAPI chains/keywords.py 의 _GROUPS(DB를 못 읽을 때 쓰는 표)에도 있으므로 함께 고치세요.
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from books.models import SearchSynonym
from books.services.synonyms import normalize_terms, save_group

SEED = Path(__file__).resolve().parents[2] / "seed" / "synonyms.json"


class Command(BaseCommand):
    help = "검색 동의어 초기 묶음을 넣습니다. 기본은 미리 보기이고 --apply일 때만 저장합니다."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="미리 보기 대신 실제로 저장")

    @transaction.atomic
    def handle(self, *args, **opts):
        existing = list(SearchSynonym.objects.order_by("id").values_list("terms", flat=True))
        new = merged = same = 0
        for terms in json.loads(SEED.read_text(encoding="utf-8")):
            lowered = {t.lower() for t in terms}
            overlap = [g for g in existing if lowered & {t.lower() for t in g}]
            have = [t for g in overlap for t in g]
            added = [t for t in terms if t.lower() not in {h.lower() for h in have}]
            if not overlap:
                new += 1
                self.stdout.write(f"[새 묶음] {', '.join(terms)}")
            elif added or len(overlap) > 1:
                merged += 1
                self.stdout.write(f"[합침] {' + '.join(', '.join(g) for g in overlap)}  ← {', '.join(added) or '(묶음끼리 합침)'}")
                lost = [t for t in [*have, *added] if t not in normalize_terms([*have, *added])]
                if lost:
                    self.stdout.write(self.style.WARNING(f"  표기 수 제한으로 빠짐: {', '.join(lost)}"))
            else:
                same += 1
                continue
            if opts["apply"]:
                save_group(terms, source=SearchSynonym.Source.SEED)
        summary = f"새 묶음 {new}개, 합침 {merged}개, 그대로 {same}개"
        self.stdout.write(self.style.SUCCESS(f"저장했습니다: {summary}" if opts["apply"]
                                             else f"미리 보기: {summary}. 저장하려면 --apply"))
