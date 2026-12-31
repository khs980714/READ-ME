"""응답 블록 보강 — 저장된 봉투에는 book_list_id만 있고, 보여줄 때 현재 도서 정보를 채웁니다.

삭제·비활성된 책을 가리키는 카드는 뺍니다. 도서 표시 값은 books.services.book_cards_payload.
"""

from urllib.parse import quote

from django.urls import reverse

from books.services import book_cards_payload, book_list_codes_query


def collect_book_ids(node) -> set[int]:
    ids: set[int] = set()
    if isinstance(node, dict):
        if isinstance(node.get("book_list_id"), int):
            ids.add(node["book_list_id"])
        ids.update(i for i in node.get("book_list_ids") or [] if isinstance(i, int))
        for v in node.values():
            if isinstance(v, (dict, list)):
                ids |= collect_book_ids(v)
    elif isinstance(node, list):
        for v in node:
            ids |= collect_book_ids(v)
    return ids


def attach_books(node, books: dict[int, dict]):
    """book_list_id → book, book_list_ids → books 를 채움. 사라진 책(삭제·비활성)을 가리키는 항목은 뺌."""
    if isinstance(node, list):
        out = []
        for v in node:
            if isinstance(v, dict) and "book_list_id" in v and v["book_list_id"] not in books:
                continue
            out.append(attach_books(v, books))
        return out
    if isinstance(node, dict):
        node = {k: attach_books(v, books) if isinstance(v, (dict, list)) else v for k, v in node.items()}
        if "book_list_id" in node and node["book_list_id"] in books:
            node["book"] = books[node["book_list_id"]]
        if isinstance(node.get("book_list_ids"), list):
            node["book_list_ids"] = [i for i in node["book_list_ids"] if i in books]
            node["books"] = [books[i] for i in node["book_list_ids"]]
        return node
    return node


def enrich_envelope(envelope: dict, books: dict[int, dict] | None = None) -> dict:
    """저장된 봉투(book_list_id만 있음)에 현재 도서 정보를 채워 반환. 원본은 바꾸지 않음."""
    blocks = envelope.get("blocks") if isinstance(envelope.get("blocks"), list) else []
    if books is None:
        books = book_cards_payload(collect_book_ids(blocks))
    return {
        "schema_version": envelope.get("schema_version", ""),
        "intent": envelope.get("intent", ""),
        "format": envelope.get("format", ""),
        "blocks": [_more_link(b) for b in attach_books(blocks, books)],
    }


def _more_link(block):
    """book_table·book_groups 묶음의 more_ids → "도서 목록에서 더 보기" 링크 (/?q=D-021~D-023, D-090).

    도서 목록 검색창에 도서 코드가 채워진 채 그 코드들로 조회됩니다 (books.views.book_list).
    """
    if not isinstance(block, dict):
        return block
    if block.get("type") == "book_groups":      # 비활성 도서가 빠져 빈 묶음은 숨김
        groups = [g for g in block.get("groups") or [] if isinstance(g, dict) and g.get("rows")]
        return {**block, "groups": [_with_more_url(g) for g in groups]}
    return _with_more_url(block) if block.get("type") == "book_table" else block


def _with_more_url(block: dict) -> dict:
    ids = [i for i in block.get("more_ids") or [] if isinstance(i, int)]
    if ids:
        query = book_list_codes_query(ids)
        block = {k: v for k, v in block.items() if k != "more_ids"}
        if query:
            block["more_url"] = f"{reverse('books:list')}?q={quote(query)}"
    return block
