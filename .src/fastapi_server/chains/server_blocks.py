"""LLM 호출 없이 서버가 직접 만드는 응답 블록 (keyword_search / out_of_scope / 결과 0건)."""

from schemas.blocks import SCHEMA_VERSION

DEFAULT_FOLLOWUPS = ["파이썬 입문 책", "백엔드 로드맵", "SQLD 수험서"]


def envelope(intent: str, fmt: str, blocks: list[dict]) -> dict:
    return {"schema_version": SCHEMA_VERSION, "intent": intent, "format": fmt, "blocks": blocks}


def out_of_scope(intent: str = "out_of_scope") -> dict:
    return envelope(intent, "notice", [
        {"type": "notice", "level": "info",
         "content": "저는 라운지에 비치된 IT·개발 도서를 안내하는 챗봇이에요. 공부하고 싶은 기술이나 목표를 알려주세요."},
        {"type": "followups", "suggestions": DEFAULT_FOLLOWUPS},
    ])


def no_results(intent: str, topic: str = "") -> dict:
    subject = f"'{topic}' 관련 도서를" if topic else "질문과 관련된 도서를"
    return envelope(intent, "notice", [
        {"type": "notice", "level": "warn",
         "content": f"라운지에서 {subject} 찾지 못했어요. 다른 기술명이나 주제로 다시 물어보시거나, 필요한 책을 운영진에게 신청해 주세요."},
        {"type": "followups", "suggestions": DEFAULT_FOLLOWUPS},
    ])


def toc_full(book_list_id: int, title: str, tree: list[dict], other_editions: list[str],
             topic: str = "", terms: list[str] | None = None, hits: list[str] | None = None) -> dict:
    """전체 목차. topic이 있으면 "이 책에 ○○ 나와?"에 대한 답 (hits = 일치한 목차 줄)."""
    from chains.toc import toc_counts

    n_ch, n_sec = toc_counts(tree)
    if not tree:
        return envelope("toc_lookup", "toc_full", [
            {"type": "notice", "level": "info",
             "content": f"「{title}」은(는) 등록된 목차 정보가 없어요. 상세 페이지에서 책 소개를 확인해 주세요."},
            {"type": "followups", "suggestions": [f"{title[:20]} 어떤 책?", "비슷한 책 추천"]},
        ])
    size = f"{n_ch}개 장" + (f", {n_sec}개 절" if n_sec else "")
    if topic and hits:
        lead = f"「{title}」 목차에서 '{topic}' 관련 항목 {len(hits)}곳을 찾았어요. 해당 장을 펼쳐 표시해 두었습니다."
    elif topic:
        lead = (f"「{title}」 목차에는 '{topic}'이(가) 직접 나오지 않아요. "
                "본문에서 다룰 수는 있으니 아래 전체 목차를 확인해 보세요.")
    else:
        lead = f"「{title}」의 목차입니다 ({size}). 장을 눌러 세부 항목을 펼쳐 보세요."
    blocks = [
        {"type": "text", "content": lead},
        {"type": "toc_full", "book_list_id": book_list_id, "chapters": tree,
         "highlight": (terms or [])[:6] if hits else []},
    ]
    if other_editions:
        blocks.append({"type": "notice", "level": "info",
                       "content": "같은 제목의 다른 판도 있어요: " + ", ".join(other_editions)})
    blocks.append({"type": "followups", "suggestions": [
        f"{title[:20]} 어떤 책이야?", f"{title[:16]} 다음에 읽을 책", "비슷한 수준의 책 추천"]})
    return envelope("toc_lookup", "toc_full", blocks)


# "도서 목록에서 더 보기"에 담을 최대 도서 수 (링크 길이 제한)
MORE_MAX_IDS = 300


def book_table(keyword: str, ids: list[int], total: int, hidden_old: int = 0,
               all_ids: list[int] | None = None, intent: str = "keyword_search",
               followups: list[str] | None = None) -> dict:
    if not ids:
        return no_results(intent, keyword)
    shown = f" 그중 {len(ids)}종을 보여드려요." if total > len(ids) else ""
    if hidden_old:
        shown += f" 같은 책의 이전 연도판 {hidden_old}종은 빼고 최신판만 보여드려요."
    return envelope(intent, "book_table", [
        {"type": "text", "content": f"'{keyword}' 관련 도서 {total}종이 있습니다.{shown}"},
        {"type": "book_table", "keyword": keyword, "total": total,
         "rows": [{"book_list_id": i} for i in ids],
         # 링크는 Django가 이 id들의 도서 코드로 만듦 (도서 목록 검색창에 "D-021~D-023, D-090")
         "more_ids": (all_ids or ids)[:MORE_MAX_IDS] if total > 10 else []},
        {"type": "followups", "suggestions": followups or [f"{keyword} 입문 책 추천", f"{keyword} 로드맵", "다른 분야 책 있어?"]},
    ])


GROUP_ROWS = 5


def book_groups(topic: str, axis: str, groups: list, intent: str, rows: int = GROUP_ROWS, lead: str = "") -> dict:
    """넓은 질문 → 갈래별 도서 묶음. groups: chains.broad.Group 목록 (빈 묶음 없음)."""
    return envelope(intent, "book_groups", [
        {"type": "text", "content": lead or f"라운지의 {topic} 도서를 {axis}별로 나눠 봤어요."},
        {"type": "book_groups", "topic": topic, "axis": axis, "groups": [
            {"label": g.label, "total": len(g.books), "rows": [{"book_list_id": b["book_list_id"]} for b in g.books[:rows]],
             "more_ids": g.all_ids[:MORE_MAX_IDS] if len(g.all_ids) > rows else []}
            for g in groups]},
        {"type": "followups", "suggestions": [g.followup for g in groups if g.followup][:3] or DEFAULT_FOLLOWUPS},
    ])


def clarify(topic: dict, options: list[str], intent: str) -> dict:
    """사전에 있는 넓은 질문의 되묻기. topic: broad_topics.json의 항목."""
    return envelope(intent, "clarify", [
        {"type": "text", "content": topic["lead"]},
        {"type": "clarify", "need": topic["need"], "question": topic["question"], "options": options,
         "examples": topic["examples"], "hint": topic["hint"], "allow_free_text": True},
    ])
