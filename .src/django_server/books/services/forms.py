"""도서 추가/수정 폼 공용 헬퍼 (books/views.py의 book_add / book_edit에서 공유)."""

from django.db import transaction

from ..models import Author, Book, BookList, Category, Publisher

# 폼 값 → BookList 필드 (작성·수정 공통). author·publisher·difficulty는 따로 처리
_TEXT_FIELDS = ("title", "subtitle", "edition", "publication_year", "thumbnail_url", "description", "toc", "source_url")


def extract_book_form(request) -> dict:
    """도서 추가/수정 폼의 POST 데이터를 파싱합니다."""
    pub_year_str = request.POST.get("publication_year", "").strip()
    return {
        "title":             request.POST.get("title", "").strip(),
        "subtitle":          request.POST.get("subtitle", "").strip(),
        "edition":           request.POST.get("edition", "").strip(),
        "author_name":       request.POST.get("author", "").strip(),
        "publisher_name":    request.POST.get("publisher", "").strip(),
        "difficulty":        request.POST.get("difficulty", ""),
        "publication_year":  int(pub_year_str) if pub_year_str.isdigit() else None,
        "thumbnail_url":     request.POST.get("thumbnail_url", "").strip(),
        "description":       request.POST.get("description", "").strip(),
        "toc":               request.POST.get("toc", "").strip(),
        "source_url":        request.POST.get("source_url", "").strip(),
        "category_ids":      request.POST.getlist("categories"),
        "is_active":         request.POST.get("is_active") == "on",
        "confirm_link":      request.POST.get("confirm_link") == "true",
    }


def find_duplicate_booklist(title, edition, author, publisher, exclude_pk: int | None = None):
    """동일한 (title, edition, author, publisher) BookList가 있으면 반환합니다 (없으면 None).

    exclude_pk를 지정하면 해당 pk의 BookList는 검색 대상에서 제외합니다
    (수정 화면에서 "자기 자신과의 중복"을 중복으로 취급하지 않기 위함).
    """
    qs = BookList.objects.filter(title=title, edition=edition, author=author, publisher=publisher)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return qs.first()


def initial_form_data(book_list) -> dict:
    """수정 화면 첫 표시용 폼 값 (POST 값과 같은 키)."""
    return {
        "title": book_list.title,
        "subtitle": book_list.subtitle,
        "edition": book_list.edition,
        "author": book_list.author.name,
        "publisher": book_list.publisher.name,
        "difficulty": book_list.difficulty,
        "publication_year": book_list.publication_year or "",
        "thumbnail_url": book_list.thumbnail_url,
        "description": book_list.description,
        "toc": book_list.toc,
        "source_url": book_list.source_url,
    }


def get_author_publisher(fields: dict) -> tuple[Author, Publisher]:
    author, _ = Author.objects.get_or_create(name=fields["author_name"])
    publisher, _ = Publisher.objects.get_or_create(name=fields["publisher_name"])
    return author, publisher


def assign_book_list_fields(book_list, fields: dict, author, publisher, difficulty: str) -> None:
    """폼 값을 BookList에 넣음 (저장은 하지 않음)."""
    for name in _TEXT_FIELDS:
        setattr(book_list, name, fields[name])
    book_list.author = author
    book_list.publisher = publisher
    book_list.difficulty = difficulty


def link_codes(book_list, codes: list[str], is_active: bool) -> None:
    """도서 코드마다 Book을 만들어 BookList에 연결."""
    for code in codes:
        Book.objects.create(book_code=code, book_list=book_list, is_active=is_active)


@transaction.atomic
def create_book_list(fields: dict, author, publisher, difficulty: str, category_ids, codes: list[str]) -> BookList:
    """새 BookList + 카테고리 + 코드별 Book을 한 트랜잭션으로 생성."""
    book_list = BookList()
    assign_book_list_fields(book_list, fields, author, publisher, difficulty)
    book_list.save()
    book_list.categories.set(Category.objects.filter(id__in=category_ids))
    link_codes(book_list, codes, fields["is_active"])
    return book_list


def relink_book(book, target: BookList, is_active: bool, category_ids) -> None:
    """수정 중 같은 책이 이미 있으면 그 BookList로 옮김. 옛 BookList에 남은 Book이 없으면 삭제."""
    old_book_list = book.book_list
    book.book_list = target
    book.is_active = is_active
    book.save()
    target.categories.set(Category.objects.filter(id__in=category_ids))
    if not old_book_list.books.exists():
        old_book_list.delete()
