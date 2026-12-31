"""intent → format → (프롬프트 파일, 블록 순서, 후보 수) — docs/chatbot-design.md §4-2."""

from dataclasses import dataclass

from schemas.analysis import QueryAnalysis


@dataclass(frozen=True)
class FormatSpec:
    prompt: str               # prompts/composer/formats/<prompt>
    order: tuple[str, ...]    # 허용 블록 타입 순서 ("?" = 선택)
    main: str                 # 이 블록이 없으면 양식 실패로 보고 재시도·대체
    candidates: int           # LLM에 줄 후보 도서 수 (토큰 예산)


FORMATS: dict[str, FormatSpec] = {
    "book_cards":   FormatSpec("book_cards.md",   ("text", "book_cards", "notice?", "followups"), "book_cards", 8),
    "level_ladder": FormatSpec("level_ladder.md", ("text", "level_ladder", "notice?", "followups"), "level_ladder", 12),
    "roadmap":      FormatSpec("roadmap.md",      ("text", "roadmap", "text?", "followups"), "roadmap", 12),
    "cert_kit":     FormatSpec("cert_kit.md",     ("text", "cert_kit", "notice?", "followups"), "cert_kit", 10),
    "book_detail":  FormatSpec("book_detail.md",  ("book_detail", "book_cards?", "notice?", "followups"), "book_detail", 4),
    "toc_match":    FormatSpec("toc_match.md",    ("text", "toc_match", "followups"), "toc_match", 6),
    "comparison":   FormatSpec("comparison.md",   ("comparison", "followups"), "comparison", 3),
    "clarify":      FormatSpec("clarify.md",      ("text", "clarify", "book_cards?"), "clarify", 3),
}

INTENT_DEFAULT_FORMAT: dict[str, str] = {
    "specific_search": "book_cards",
    "level_based": "level_ladder",
    "goal_oriented": "roadmap",
    "career_certification": "cert_kit",
    "book_detail": "book_detail",
    "toc_lookup": "toc_match",
    "compare": "comparison",
}

# LLM 없이 서버가 직접 블록을 만드는 intent
SERVER_FORMATS: dict[str, str] = {"keyword_search": "book_table", "out_of_scope": "notice"}
# 특정 도서의 "목차 알려줘" → DB 목차를 그대로 보여주는 서버 양식 (search.full_toc_target에서 판별)
TOC_FULL_FORMAT = "toc_full"
# 넓은 질문을 갈래별 도서 묶음으로 보여주는 서버 양식 (chains/broad.py에서 판별)
BOOK_GROUPS_FORMAT = "book_groups"

# 되묻기로 전환할 수 있는 intent (특정 도서를 지목한 질문은 제외)
_CLARIFIABLE = {"specific_search", "goal_oriented", "level_based"}
CLARIFY_CONFIDENCE = 0.6
# "순서대로·뭐부터"라고 물으면 단계형(roadmap)으로 답할 intent (intent 값 자체는 그대로)
_ORDERABLE = {"goal_oriented", "specific_search", "level_based"}


def pick_format(analysis: QueryAnalysis) -> str:
    """intent + missing_info + confidence → format. 분석기는 format을 직접 고르지 않습니다."""
    if analysis.intent in SERVER_FORMATS:
        return SERVER_FORMATS[analysis.intent]
    if (
        analysis.intent in _CLARIFIABLE
        and analysis.missing_info
        and analysis.confidence < CLARIFY_CONFIDENCE
        and not analysis.is_followup  # 되묻기에 대한 답이면 다시 묻지 않음
    ):
        return "clarify"
    if analysis.wants_order and analysis.intent in _ORDERABLE:
        return "roadmap"
    return INTENT_DEFAULT_FORMAT.get(analysis.intent, "book_cards")
