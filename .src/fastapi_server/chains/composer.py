"""작성기 — 후보 도서 + 분석 결과 + 양식 명세 → 응답 블록 JSON (docs/chatbot-design.md §4-3).

흐름: 프롬프트 조립 → LLM(JSON 모드) → 블록 단위 검증 → 후보 외 id 제거 → 블록 순서 정리
     → 핵심 블록이 없으면 오류를 붙여 1회 재시도 → 그래도 실패하면 기본 카드 양식으로 대체.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from langchain_core.messages import HumanMessage, SystemMessage
from openai import RateLimitError
from pydantic import ValidationError

from chains.llm_json import invoke_json, load_prompt_file, prompt_version
from chains.search import SearchResult
from formats.registry import FORMATS
from schemas.analysis import QueryAnalysis
from schemas.blocks import SCHEMA_VERSION, BlockAdapter

logger = logging.getLogger(__name__)

_COMMON = load_prompt_file("composer/_common.md")
_FORMAT_PROMPTS = {name: load_prompt_file(f"composer/formats/{spec.prompt}") for name, spec in FORMATS.items()}
PROMPT_VERSIONS = {name: prompt_version(p) for name, p in _FORMAT_PROMPTS.items()}

# 한 응답에서 같은 책을 다시 써도 되는 블록 (상세의 연관 도서, 자격증 세트)
_DUP_ALLOWED = {"cert_kit"}


@dataclass
class ComposeResult:
    envelope: dict
    retried: bool = False
    fallback: bool = False
    dropped_ids: int = 0
    dropped_blocks: int = 0
    errors: list[str] = field(default_factory=list)


# ── 프롬프트 조립 ─────────────────────────────────────────────

def _candidate_line(c: dict) -> str:
    title = c["title"] + (f" {c['edition']}" if c.get("edition") and c["edition"] not in c["title"] else "")
    parts = [
        f"id={c['book_list_id']}", title, c.get("difficulty") or "미분류",
        ", ".join(c.get("categories") or []) or "카테고리 없음",
        f"출간={c.get('publication_year') or '미상'}", f"권수={c.get('copies', 1)}",
        f"소개={c.get('description') or '없음'}",
    ]
    line = " | ".join(parts)
    if c.get("toc_matches"):
        line += "\n    목차일치=" + " ; ".join(c["toc_matches"])
    if c.get("toc_outline"):
        line += "\n    목차개요=" + " ; ".join(c["toc_outline"])
    return line


def _history_text(history: list[dict], limit: int = 4) -> str:
    lines = []
    for h in history[-limit:]:
        role = "사용자" if h.get("role") == "user" else "챗봇"
        lines.append(f"{role}: {' '.join((h.get('content') or '').split())[:300]}")
    return "\n".join(lines) if lines else "(없음)"


def render_user_block(question: str, a: QueryAnalysis, res: SearchResult, intent: str, history: list[dict]) -> str:
    analysis = (
        f"intent={intent}, format={res.format}, domains=[{', '.join(a.domains)}], level={a.level}, "
        f"level_range={a.level_range}, goal={a.goal}, keywords=[{', '.join(a.keywords)}], "
        f"exam_type={a.exam_type}, missing_info=[{', '.join(a.missing_info)}]"
    )
    notices = "\n".join(f"- {n}" for n in res.notices) or "(없음)"
    cands = "\n".join(_candidate_line(c) for c in res.candidates)
    return (
        f"[분석]\n{analysis}\n\n[서버 안내]\n{notices}\n\n[후보 도서]\n{cands}\n\n"
        f"[직전 대화]\n{_history_text(history)}\n\n[질문]\n<question>\n{question}\n</question>"
    )


# ── 검증·정리 ─────────────────────────────────────────────────

def _filter_refs(items: list[dict], allowed: set[int], used: set[int], allow_dup: bool, stats: dict) -> list[dict]:
    out = []
    for it in items:
        i = it.get("book_list_id")
        if i not in allowed or (not allow_dup and i in used):
            stats["ids"] += 1
            continue
        used.add(i)
        out.append(it)
    return out


def _sanitize_block(b: dict, allowed: set[int], used: set[int], stats: dict) -> dict | None:
    """후보 외·중복 id 제거. 내용이 비면 None."""
    t = b["type"]
    dup = t in _DUP_ALLOWED
    if t == "book_cards":
        # 상세 양식의 "다음에 읽을 책"은 상세 대상과 겹치지만 않으면 됨
        b["items"] = _filter_refs(b["items"], allowed, used, dup, stats)
        return b if b["items"] else None
    if t == "level_ladder":
        for s in b["steps"]:
            s["items"] = _filter_refs(s["items"], allowed, used, dup, stats)
        b["steps"] = [s for s in b["steps"] if s["items"]]
        return b if b["steps"] else None
    if t == "roadmap":
        for s in b["stages"]:
            s["items"] = _filter_refs(s["items"], allowed, used, dup, stats)
        b["stages"] = [s for s in b["stages"] if s["items"]]
        for n, s in enumerate(b["stages"], 1):
            s["order"] = n
        return b if b["stages"] else None
    if t == "cert_kit":
        for s in b["sections"]:
            s["items"] = _filter_refs(s["items"], allowed, used, True, stats)
        b["sections"] = [s for s in b["sections"] if s["items"]]
        for st in b["sets"]:
            st["book_list_ids"] = [i for i in dict.fromkeys(st["book_list_ids"]) if i in allowed]
        b["sets"] = [st for st in b["sets"] if len(st["book_list_ids"]) >= 2]
        return b if b["sections"] else None
    if t == "book_detail":
        if b["book_list_id"] not in allowed:
            stats["ids"] += 1
            return None
        used.add(b["book_list_id"])
        return b
    if t == "toc_match":
        b["matches"] = _filter_refs(b["matches"], allowed, used, dup, stats)
        return b if b["matches"] else None
    if t == "comparison":
        ids = list(dict.fromkeys(b["book_list_ids"]))
        if len(ids) != len(b["book_list_ids"]) or any(i not in allowed for i in ids):
            stats["ids"] += 1
            return None
        used.update(ids)
        return b
    return b


def _order_blocks(blocks: list[dict], order: tuple[str, ...]) -> list[dict]:
    """레지스트리 순서대로 슬롯을 채움. 같은 타입이 여러 슬롯이면 LLM이 쓴 순서대로 배정."""
    pool = list(blocks)
    out = []
    for slot in order:
        t = slot.rstrip("?")
        for i, b in enumerate(pool):
            if b["type"] == t:
                out.append(pool.pop(i))
                break
    return out


def _declined(blocks_in: list, main: str) -> bool:
    """LLM이 핵심 블록을 비워 두고 text로 '맞는 책이 없다'고 설명한 경우."""
    has_empty_main = any(
        isinstance(b, dict) and b.get("type") == main
        and not any(isinstance(v, list) and v for k, v in b.items() if k != "type")
        for b in blocks_in
    )
    has_text = any(isinstance(b, dict) and b.get("type") == "text" for b in blocks_in)
    return has_empty_main and has_text


def sanitize(raw: dict, fmt: str, allowed: set[int]) -> tuple[list[dict], dict]:
    spec = FORMATS[fmt]
    permitted = {s.rstrip("?") for s in spec.order}
    stats = {"ids": 0, "blocks": 0}
    blocks_in = raw.get("blocks") if isinstance(raw.get("blocks"), list) else []
    if _declined(blocks_in, spec.main):
        # 빈 핵심 블록 대신 설명 문구를 notice로 바꿔 정상 응답 처리 (공통 규칙 9와 같은 의미)
        text = next(b for b in blocks_in if isinstance(b, dict) and b.get("type") == "text")
        blocks_in = [{"type": "notice", "level": "info", "content": text.get("content", "")}] + [
            b for b in blocks_in if isinstance(b, dict) and b.get("type") == "followups"
        ]
        permitted = permitted | {"notice"}
    used: set[int] = set()
    clean: list[dict] = []
    for item in blocks_in[:10]:
        if not isinstance(item, dict) or item.get("type") not in permitted:
            stats["blocks"] += 1
            continue
        try:
            block = BlockAdapter.validate_python(item).model_dump()
        except ValidationError:
            stats["blocks"] += 1
            continue
        block = _sanitize_block(block, allowed, used, stats)
        if block is None:
            stats["blocks"] += 1
            continue
        # 정리 후 다시 검증 (최소 개수 조건 등)
        try:
            clean.append(BlockAdapter.validate_python(block).model_dump())
        except ValidationError:
            stats["blocks"] += 1
    order = spec.order if "notice" in {o.rstrip("?") for o in spec.order} else spec.order + ("notice?",)
    return _order_blocks(clean, ("notice?",) + order if clean and clean[0]["type"] == "notice" else order), stats


def fallback_cards(intent: str, candidates: list[dict], note: str | None = None) -> dict:
    items = [{"book_list_id": c["book_list_id"], "reason": ""} for c in candidates[:3]]
    blocks: list[dict] = [{"type": "text", "content": "질문과 관련도가 높은 라운지 도서를 골랐습니다."}]
    if items:
        blocks.append({"type": "book_cards", "title": None, "items": items})
    if note:
        blocks.append({"type": "notice", "level": "info", "content": note})
    return {"schema_version": SCHEMA_VERSION, "intent": intent, "format": "book_cards", "blocks": blocks}


# ── 실행 ─────────────────────────────────────────────────────

async def compose(question: str, a: QueryAnalysis, res: SearchResult, intent: str, history: list[dict],
                  on_text: Callable[[str], None] | None = None) -> ComposeResult:
    fmt = res.format
    spec = FORMATS[fmt]
    system = _COMMON + "\n\n" + _FORMAT_PROMPTS[fmt]
    user = render_user_block(question, a, res, intent, history)
    allowed = {c["book_list_id"] for c in res.candidates}
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    result = ComposeResult(envelope={})

    for attempt in range(2):
        try:
            raw = await invoke_json("answer", messages, on_text)
            blocks, stats = sanitize(raw, fmt, allowed)
            result.dropped_ids += stats["ids"]
            result.dropped_blocks += stats["blocks"]
            types = {b["type"] for b in blocks}
            # 핵심 블록이 있거나, 후보가 맞지 않아 notice로 안내한 경우(공통 규칙 9)는 정상 응답
            if spec.main in types or "notice" in types:
                result.envelope = {"schema_version": SCHEMA_VERSION, "intent": intent, "format": fmt, "blocks": blocks[:6]}
                return result
            error = f"{spec.main} 블록이 없거나 형식이 잘못되었습니다."
        except RateLimitError:
            raise
        except Exception as exc:
            error = f"JSON 파싱 실패: {str(exc)[:200]}"
        result.errors.append(error)
        logger.warning("작성기 출력 오류 (format=%s, attempt=%d): %s", fmt, attempt + 1, error)
        if attempt == 0:
            result.retried = True
            messages = messages + [HumanMessage(content=(
                f"직전 출력이 규칙에 맞지 않습니다: {error}\n"
                f"[양식 명세]의 블록 순서({' → '.join(spec.order)})와 필드를 지켜 JSON 객체 하나만 다시 출력하세요."
            ))]

    result.fallback = True
    result.envelope = fallback_cards(intent, res.candidates)
    return result
