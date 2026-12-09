"""챗봇 응답 블록용 도서 표시 정보 (LLM은 book_list_id만 고르고 표시 값은 여기서 채움)."""

from ..models import BookList
from .codes import code_label, compact_codes


def book_cards_payload(book_list_ids) -> dict[int, dict]:
    """book_list_id → 챗봇 카드 표시용 도서 정보 (활성 소장본이 있는 책만).

    LLM은 book_list_id만 고르고, 제목·도서 코드·썸네일·권수 등 표시 값은 모두 여기서 채웁니다
    (docs/chatbot-design.md §3-2 원칙 2: 없는 책·코드 오타가 구조적으로 막힘).
    """
    from django.urls import reverse

    from ..models import Book

    ids = {int(i) for i in book_list_ids if isinstance(i, int)}
    if not ids:
        return {}
    lists = (
        BookList.objects.filter(pk__in=ids)
        .select_related("author", "publisher")
        .prefetch_related("categories")
    )
    copies: dict[int, list[Book]] = {}
    for b in Book.objects.filter(book_list_id__in=ids, is_active=True).order_by("book_code").only("pk", "book_code", "book_list_id"):
        copies.setdefault(b.book_list_id, []).append(b)

    out = {}
    for bl in lists:
        books = copies.get(bl.pk)
        if not books:
            continue
        codes = [b.book_code for b in books]
        out[bl.pk] = {
            "title": bl.full_title,
            "author": bl.get_author_display(),
            "publisher": bl.publisher.name,
            "difficulty": bl.difficulty or "",
            "categories": [c.name for c in bl.categories.all()],
            "publication_year": bl.publication_year,
            "thumbnail": bl.get_thumbnail_url() or "",
            "codes": codes,
            "code_label": code_label(codes),
            "copies": len(books),
            "detail_url": reverse("books:detail", args=[books[0].pk]),
            "book_id": books[0].pk,
        }
    return out


def book_list_codes_query(book_list_ids: list[int]) -> str:
    """book_list_id 목록 → 도서 목록 검색창용 코드 문자열 ("D-021~D-023, D-090").

    챗봇 "도서 목록에서 더 보기" 링크에 씁니다. 책 순서는 입력 순서, 같은 책의 코드는 번호순.
    """
    from ..models import Book

    order = {i: n for n, i in enumerate(dict.fromkeys(i for i in book_list_ids if isinstance(i, int)))}
    if not order:
        return ""
    by_list: dict[int, list[str]] = {}
    for b in Book.objects.filter(book_list_id__in=order, is_active=True).order_by("book_code").only("book_code", "book_list_id"):
        by_list.setdefault(b.book_list_id, []).append(b.book_code)
    codes = [c for i in sorted(by_list, key=order.get) for c in by_list[i]]
    return ", ".join(compact_codes(codes))
