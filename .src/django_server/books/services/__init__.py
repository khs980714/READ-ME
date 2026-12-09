"""도서 비즈니스 로직 패키지.

기존 import 경로 `from books.services import X`를 그대로 쓸 수 있도록 공개 함수를 여기서 다시 내보냅니다.
새 코드는 하위 모듈에서 직접 가져와도 됩니다.

  thumbnails  썸네일 다운로드·저장
  titles      제목에서 판차·출판 연도 추출
  book_scrap  외부 도서 사이트 스크래핑 (검색·상세·URL 수집·통합 수집)
  codes       도서 코드 정규화·파싱·표시 (D-001)
  forms       도서 추가/수정 폼 헬퍼
  enrich      FastAPI 분류·임베딩 호출 + 통합 수집 파이프라인
  cards       챗봇 카드 표시 정보 · "더 보기" 코드 문자열
  synonyms    검색 동의어(한·영 표기) 관리 · 검색어 확장 · AI 추출
"""

from .cards import book_cards_payload, book_list_codes_query
from .codes import code_label, compact_codes, normalize_book_code, parse_book_codes, parse_code_query
from .enrich import (
    auto_classify_book,
    classify_category,
    classify_difficulty,
    collect_book_data,
    generate_embedding,
    refresh_embedding,
    run_book_pipeline,
    run_booklist_pipeline,
    schedule_embedding_refresh,
)
from .forms import (
    assign_book_list_fields,
    create_book_list,
    extract_book_form,
    find_duplicate_booklist,
    get_author_publisher,
    initial_form_data,
    link_codes,
    relink_book,
)
from .book_scrap import (
    clean_toc_artifacts,
    fetch_book_info,
    fetch_scrap_book_detail,
    fetch_scrap_book_info,
    fetch_scrap_candidates,
    scrape_from_url,
)
from .synonyms import (
    SynonymError,
    all_groups,
    book_text,
    canonical_term,
    delete_group,
    extract_and_save,
    groups_for_text,
    new_terms_only,
    save_group,
    schedule_extract,
    search_term_groups,
    suggest_synonyms,
)
from .thumbnails import bulk_refresh_thumbnails, save_thumbnail, start_bulk_thumbnail_refresh
from .titles import extract_edition_info, extract_publication_year

__all__ = [
    "assign_book_list_fields",
    "auto_classify_book",
    "book_cards_payload",
    "book_list_codes_query",
    "bulk_refresh_thumbnails",
    "classify_category",
    "classify_difficulty",
    "clean_toc_artifacts",
    "code_label",
    "compact_codes",
    "collect_book_data",
    "create_book_list",
    "extract_book_form",
    "extract_edition_info",
    "extract_publication_year",
    "fetch_book_info",
    "fetch_scrap_book_detail",
    "fetch_scrap_book_info",
    "fetch_scrap_candidates",
    "find_duplicate_booklist",
    "generate_embedding",
    "get_author_publisher",
    "initial_form_data",
    "link_codes",
    "normalize_book_code",
    "parse_book_codes",
    "parse_code_query",
    "search_term_groups",
    "SynonymError",
    "all_groups",
    "book_text",
    "canonical_term",
    "delete_group",
    "extract_and_save",
    "groups_for_text",
    "new_terms_only",
    "save_group",
    "schedule_extract",
    "suggest_synonyms",
    "refresh_embedding",
    "relink_book",
    "run_book_pipeline",
    "run_booklist_pipeline",
    "save_thumbnail",
    "schedule_embedding_refresh",
    "scrape_from_url",
    "start_bulk_thumbnail_refresh",
]
