"""파이프라인 페이지 상단 통계 카드 (1분 캐시, 작업이 끝나면 무효화)."""

from django.core.cache import cache
from django.db.models import Count

from books.models import Book, BookEmbedding, BookList, ScrapCandidate

_PIPELINE_STATS_CACHE_KEY = "pipeline:stats"
_PIPELINE_STATS_CACHE_TTL = 60  # 1분 캐시 (파이프라인 실행 후 캐시 무효화)


def invalidate_pipeline_stats() -> None:
    cache.delete(_PIPELINE_STATS_CACHE_KEY)


def missing_category_queryset():
    return (BookList.objects.exclude(description="")
            .annotate(cat_count=Count("categories")).filter(cat_count=0))


def missing_embedding_queryset():
    embedded_ids = BookEmbedding.objects.values_list("book_list_id", flat=True)
    return BookList.objects.exclude(description="").exclude(pk__in=embedded_ids)


def pipeline_stats() -> dict:
    """파이프라인 통계 계산 — 결과를 1분 캐시합니다."""
    stats = cache.get(_PIPELINE_STATS_CACHE_KEY)
    if stats is not None:
        return stats

    stats = {
        "total_books_all":    Book.objects.count(),
        "total_books_active": Book.objects.filter(is_active=True).count(),
        "total_book_lists":   BookList.objects.count(),
        "pending": BookList.objects.filter(description="").count(),
        "missing_embed": missing_embedding_queryset().count(),
        "unclassified": BookList.objects.exclude(description="").filter(difficulty="").count(),
        "missing_year": BookList.objects.filter(publication_year__isnull=True).count(),
        "missing_category": missing_category_queryset().count(),
        "scrap_pending": ScrapCandidate.objects.values("book_list").distinct().count(),
        "thumb_with_url":    BookList.objects.exclude(thumbnail_url="").count(),
        "thumb_without_url": BookList.objects.filter(thumbnail_url="").count(),
        "thumb_with_file":   BookList.objects.exclude(thumbnail="").count(),
    }
    cache.set(_PIPELINE_STATS_CACHE_KEY, stats, _PIPELINE_STATS_CACHE_TTL)
    return stats
