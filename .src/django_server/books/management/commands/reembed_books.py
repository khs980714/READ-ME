"""전체 도서 임베딩 재생성 — 임베딩 모델을 바꾼 뒤 1회 실행.

    docker exec read-me-backend-1 python manage.py reembed_books
    docker exec read-me-backend-1 python manage.py reembed_books --missing-only   # 임베딩 없는 책만

모델이 바뀌면 기존 벡터와 새 질문 벡터의 공간이 달라 검색이 무의미해지므로 전체를 다시 만듭니다.
HNSW 인덱스는 upsert 시 자동 갱신됩니다.
"""

import time

from django.core.management.base import BaseCommand

from books.models import BookEmbedding, BookList
from books.services import generate_embedding


class Command(BaseCommand):
    help = "book_embeddings를 현재 임베딩 모델로 다시 생성합니다."

    def add_arguments(self, parser):
        parser.add_argument("--missing-only", action="store_true", help="임베딩이 없는 도서만 생성")
        parser.add_argument("--sleep", type=float, default=0.2, help="호출 간 대기(초), NIM 레이트 리밋 완화")

    def handle(self, *args, **opts):
        qs = BookList.objects.exclude(description="").order_by("pk")
        if opts["missing_only"]:
            qs = qs.exclude(pk__in=BookEmbedding.objects.values("book_list_id"))
        total = qs.count()
        ok = fail = 0
        for n, bl in enumerate(qs.iterator(), 1):
            if generate_embedding(bl.pk, bl.title, bl.description):
                ok += 1
            else:
                fail += 1
                self.stderr.write(f"  실패: book_list_id={bl.pk} {bl.title}")
            if n % 20 == 0 or n == total:
                self.stdout.write(f"{n}/{total} (성공 {ok}, 실패 {fail})")
            time.sleep(opts["sleep"])
        skipped = BookList.objects.filter(description="").count()
        self.stdout.write(self.style.SUCCESS(f"완료: 성공 {ok}, 실패 {fail}, 소개 없어 건너뜀 {skipped}"))
