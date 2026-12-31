"""챗봇 응답 파이프라인: 분석 → 검색 → (작성기 | 서버 블록) → 정리.

라우터(routers/chat.py)는 이 모듈의 respond()만 호출합니다.
"""

import time
from itertools import chain, zip_longest
from collections.abc import Callable
from dataclasses import dataclass

from chains.composer import PROMPT_VERSIONS, compose
from chains.query_analyzer import ANALYZER_PROMPT_VERSION, analyze_question, is_list_question, is_plain_find
from chains.search import SearchResult, book_toc, book_toc_target, gather_candidates, topic_terms, wants_full_toc
from chains.toc import match_toc, toc_tree
from chains.trace import Trace, error_text
from chains import broad, clarify, server_blocks
from chains.keywords import expand_terms, mentions, normalize_question
from formats.registry import BOOK_GROUPS_FORMAT, FORMATS, pick_format
from schemas.analysis import PendingClarify
import usage

RECOMMENDATION_LIMIT = 10


@dataclass
class ChatResult:
    envelope: dict
    summary: str
    recommendations: list[dict]
    meta: dict


def _collect_ids(blocks: list[dict]) -> list[int]:
    """블록에 등장한 book_list_id를 화면 순서대로 (중복 제거)."""
    ids: list[int] = []

    def add(i):
        if isinstance(i, int) and i not in ids:
            ids.append(i)

    def walk(node):
        if isinstance(node, dict):
            add(node.get("book_list_id"))
            for i in node.get("book_list_ids") or []:
                add(i)
            for v in node.values():
                if isinstance(v, (list, dict)):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(blocks)
    return ids


def _recommended_ids(blocks: list[dict]) -> list[int]:
    """추천 기록에 남길 도서. 갈래별 묶음은 한 갈래로 쏠리지 않게 묶음마다 번갈아 뽑음."""
    groups = next((b["groups"] for b in blocks if b["type"] == "book_groups"), None)
    if groups is None:
        return _collect_ids(blocks)[:RECOMMENDATION_LIMIT]
    rounds = chain.from_iterable(zip_longest(*([r["book_list_id"] for r in g["rows"]] for g in groups)))
    return list(dict.fromkeys(i for i in rounds if i is not None))[:RECOMMENDATION_LIMIT]


def _summary(envelope: dict, titles: dict[int, str]) -> str:
    """대화 기록·관리자 화면·다음 턴 분석용 평문 요약."""
    parts: list[str] = []
    for b in envelope["blocks"]:
        t = b["type"]
        if t in ("text", "notice"):
            parts.append(b["content"])
        elif t == "clarify":
            parts.append(f"{b['question']} ({' / '.join(b['options'])})")
        elif t == "book_table":
            parts.append(f"'{b['keyword']}' 관련 도서 {b['total']}종 목록")
        elif t == "book_groups":
            parts.append(f"{b['topic']} 도서를 {b['axis']}별로: " + ", ".join(f"{g['label']} {g['total']}종" for g in b["groups"]))
        elif t == "comparison":
            parts.append(b["verdict"])
        elif t == "book_detail":
            parts.append(b["summary"])
        elif t == "toc_full":
            parts.append("목차: " + " / ".join(ch["title"] for ch in b["chapters"][:12] if ch["title"]))
    named = [titles[i] for i in _collect_ids(envelope["blocks"]) if i in titles][:6]
    if named:
        parts.append("추천 도서: " + ", ".join(named))
    return "\n".join(p for p in parts if p)[:1500]


async def _resolve(message: str, history: list[dict], pending: PendingClarify | None, trace: Trace) -> clarify.Resolution | None:
    """되묻기에 대한 답(또는 앞 대화에서 이미 말한 답)이면 그 결과. 새 질문이면 None."""
    if pending:
        with trace.node("resolve", "analyzer") as node:
            found = await clarify.resolve(message, pending)
            node["output"] = {"result": found.result, "values": found.values, "by": found.by, "question": found.question}
            if found.by == "rule":
                node.update(provider="", model="")
        if found.result != "new_question":
            return found
    if is_list_question(message) or is_plain_find(message, broad.ALL_TERMS):       # 목록은 되묻지 않고 나눠 보여줌
        return None
    if found := clarify.from_history(message, history):
        with trace.node("resolve") as node:
            node["output"] = {"result": found.result, "values": found.values, "by": found.by, "question": found.question}
    return found


async def _values_without_books(resolved: clarify.Resolution, candidates: list[dict]) -> list[str]:
    """답한 값 중 이 주제의 책이 없는 것 ("C++"). 사전에 없는 값("Scala")은 찾은 책 제목에 나오는지로 봄."""
    if resolved.topic not in broad.TOPICS:
        return []
    have = {g.value for g in await broad.group_books(resolved.topic)}
    known = {b.get("answer") or b["value"]: b["value"] for b in broad.TOPICS[resolved.topic]["branches"]}
    out = []
    for v in resolved.values:
        value = known.get(v.split("/")[0])
        if value not in have if value else not any(mentions(c["title"], w) for c in candidates for w in expand_terms([v])):
            out.append(v)
    return out


async def respond(message: str, history: list[dict], exclude_ids: list[int],
                  emit: Callable[[dict], None] | None = None, trace: Trace | None = None,
                  pending: PendingClarify | None = None) -> ChatResult:
    """emit이 있으면(스트리밍) 진행 단계 {"type": "stage"}와 답변 첫 문단 {"type": "text"}를 만들어지는 대로 넘김.

    pending: 직전 응답이 되묻기였으면 그때 남긴 값 → 이번 메시지가 그 답인지 확인해 이전 질문을 이어 감.
    trace를 주면 거친 노드와 노드별 결과가 담김 (중간에 예외가 나도 그때까지의 기록이 남음).
    """
    trace = trace or Trace()
    stage = (lambda name: emit({"type": "stage", "stage": name})) if emit else (lambda name: None)
    on_text = (lambda text: emit({"type": "text", "content": text})) if emit else None
    stage("analyze")
    t0 = time.perf_counter()
    llm_usage = usage.start()
    raw_question = message.strip()
    resolved = await _resolve(raw_question, history, pending, trace)
    prev = pending.analysis if pending and resolved and resolved.by != "history" else None
    asked: list[str] = pending.asked if prev else []
    if resolved:
        raw_question = resolved.question
        if prev:
            history = history[:-2]      # 원래 질문과 되묻기는 합친 질문에 이미 들어 있음
    question = normalize_question(raw_question)
    undecided = resolved.topic if resolved and resolved.result == "unknown" else ""
    if undecided:       # 못 정했으면 다시 분석하지 않고 갈래별로 나눠 보여줌
        analysis = prev
    else:
        with trace.node("analyze", "analyzer") as node:
            analysis = await analyze_question(question, history, lambda exc: node.update(error=error_text(exc)))
            if resolved:
                analysis = clarify.apply_answer(analysis, resolved, prev)
            analysis.must_ask = analysis.must_ask and broad.may_ask(question)
            node["output"] = analysis.model_dump()
    t_analyze = time.perf_counter()

    intent = analysis.intent
    exclude = set(exclude_ids) if (analysis.is_rephrase or analysis.dissatisfaction_signal) else set()

    meta = {
        "analysis": analysis.model_dump(),
        "prompt_version": {"analyzer": ANALYZER_PROMPT_VERSION},
        "excluded_ids": sorted(exclude),
    }
    if resolved:
        meta["clarify"] = resolved.record
    titles: dict[int, str] = {}
    scores: dict[int, float] = {}

    # 특정 도서의 목차를 묻는 질문은 DB 목차로 직접 답함 (LLM이 목차를 요약·추측하지 않게)
    #  - "○○ 목차 알려줘" → 전체 목차
    #  - "○○에 클래스 나와?" (toc_lookup + 책 지목) → 그 책 목차에서만 찾고, 찾은 장을 펼쳐 강조
    toc_target, other_editions = None, []
    groups: list[broad.Group] = []      # 넓은 질문을 갈래별로 나눠 보여줄 때만
    options: list[str] = []             # 되물을 때만 (라운지에 책이 있는 갈래)
    full_toc = wants_full_toc(question)
    with trace.node("route") as node:
        fmt = pick_format(analysis)
        if intent != "out_of_scope" and (full_toc or (intent == "toc_lookup" and (analysis.mentioned_books or "목차" in question))):
            toc_target, other_editions = await book_toc_target(question, analysis)
        node["output"] = {"format": fmt if toc_target is None else "toc_full"}
        if undecided:
            wide = broad.Decision(undecided, "group")
        elif toc_target is None:
            wide = broad.decide(question, analysis, asked, resolved.topic if resolved else "")
        else:
            wide = None
        if wide:
            node["output"]["broad"] = {"topic": wide.topic, "action": wide.action}
            if wide.action in ("ask", "group"):
                found = await broad.group_books(wide.topic, analysis.level)
                if broad.branch_count(found) < 2:      # 묻거나 나눠도 답이 달라지지 않음 → 평소처럼
                    fmt = pick_format(analysis.model_copy(update={"must_ask": False}))
                elif wide.action == "group":
                    groups, fmt = found, BOOK_GROUPS_FORMAT
                else:
                    options = [g.label for g in found if g.value != broad.COMMON][:4] + [clarify.UNKNOWN_OPTION]
                    fmt = "clarify"
            elif fmt == "clarify":      # 사전이 분석기 판단보다 우선
                fmt = pick_format(analysis.model_copy(update={"must_ask": False}))
            if toc_target is None:
                node["output"]["format"] = fmt

    if intent == "out_of_scope":
        with trace.node("server"):
            envelope = server_blocks.out_of_scope()
        res = None
    elif toc_target is not None:
        with trace.node("toc"):
            book = await book_toc(toc_target)
        tree = toc_tree(book["toc"]) if book else []
        name = (book["title"] + (f" {book['edition']}" if book.get("edition") and book["edition"] not in book["title"] else "")) if book else "도서"
        terms = [] if full_toc else topic_terms(analysis, name)
        hits = match_toc(book["toc"], terms, max_matches=8) if (book and terms) else []
        envelope = server_blocks.toc_full(toc_target, name, tree, other_editions,
                                          topic=", ".join(k for k in analysis.keywords if k in terms), terms=terms, hits=hits)
        fmt = "toc_full"
        titles = {toc_target: name}
        scores = {toc_target: 1.0}
        res = None
    elif options:
        topic = broad.TOPICS[wide.topic]
        with trace.node("server"):
            envelope = server_blocks.clarify(topic, options, intent)
        envelope["pending"] = clarify.make_pending(wide.topic, topic["need"], [*asked, wide.topic], raw_question, options, analysis)
        meta["clarify"] = {"topic": wide.topic, "result": "ask", "values": [], "by": "dict"}
        res = None
    elif groups:
        with trace.node("server"):
            need = broad.TOPICS[wide.topic]["need"]
            envelope = server_blocks.book_groups(wide.topic, need, groups, intent, **(
                {"rows": 2, "lead": f"아직 정하지 않았다면 {need}별 첫 책을 비교해 보세요."} if undecided else {}))
        titles = {b["book_list_id"]: b["title"] for g in groups for b in g.books}
        res = None
    else:
        stage("search")
        with trace.node("search", "embedding") as node:
            unwanted = clarify.rejected_books(resolved, await broad.all_books()) if resolved and resolved.answered else set()
            res: SearchResult | None = await gather_candidates(question, analysis, fmt, exclude | unwanted)
            fmt = res.format
            if resolved and resolved.answered:
                res.notices += clarify.answer_notice(resolved, await _values_without_books(resolved, res.candidates))
            node["output"] = {
                "format": fmt, "notices": res.notices,
                "books": [{"book_list_id": i} for i in res.table_ids] or [
                    {"book_list_id": c["book_list_id"], "score": c.get("score", 0.0)} for c in res.candidates],
            }
            if not llm_usage.get("embed_calls"):    # 제목·카테고리 검색만으로 끝나 임베딩을 쓰지 않음
                node.update(provider="", model="")
        if fmt == "book_table":
            with trace.node("server"):
                envelope = server_blocks.book_table(res.keyword, res.table_ids, res.table_total, res.hidden_old,
                                                    all_ids=res.table_all_ids, intent=intent,
                                                    followups=res.followups)
        elif not res.candidates:
            with trace.node("server"):
                envelope = server_blocks.no_results(intent, analysis.keywords[0] if analysis.keywords else "")
        else:
            stage("compose")
            if wide and wide.action == "answer":
                res.notices.append(await broad.answer_notice(wide.topic))
            with trace.node("compose", "answer") as node:
                out = await compose(question, analysis, res, intent, history, on_text)
                node["output"] = {"retried": out.retried, "fallback": out.fallback, "errors": out.errors}
            envelope = out.envelope
            meta.update({
                "prompt_version": {**meta["prompt_version"], "composer": PROMPT_VERSIONS.get(fmt, "")},
                "retried": out.retried, "fallback": out.fallback,
                "dropped_ids": out.dropped_ids, "dropped_blocks": out.dropped_blocks,
                "errors": out.errors,
            })
            if ask := next((b for b in envelope["blocks"] if b["type"] == "clarify"), None):   # 분석기 판단으로 되물음
                need = ask["need"] = ask.get("need") or analysis.missing_info[0][:20]
                envelope["pending"] = clarify.make_pending("", need, [*asked, ""], raw_question, ask["options"], analysis)
                meta["clarify"] = {"topic": "", "result": "ask", "values": [], "by": "llm"}
            if res.clarify_options and fmt == "book_detail":
                envelope["blocks"].insert(len(envelope["blocks"]) - 1 if envelope["blocks"][-1]["type"] == "followups" else len(envelope["blocks"]), {
                    "type": "notice", "level": "info",
                    "content": "같은 제목의 다른 판도 있어요: " + ", ".join(res.clarify_options[:3]),
                })
        titles = {
            c["book_list_id"]: c["title"] + (f" {c['edition']}" if c.get("edition") and c["edition"] not in c["title"] else "")
            for c in (res.candidates if res else [])
        }
        scores = {c["book_list_id"]: c.get("score", 0.0) for c in (res.candidates if res else [])}

    ids = _recommended_ids(envelope["blocks"])
    recommendations = [
        {"book_list_id": i, "score": float(scores.get(i, 1.0 if fmt in ("book_table", BOOK_GROUPS_FORMAT) else 0.0)), "rank": n}
        for n, i in enumerate(ids, 1)
    ]
    t_end = time.perf_counter()
    meta["timing_ms"] = {"analyze": round((t_analyze - t0) * 1000), "total": round((t_end - t0) * 1000)}
    meta["candidate_count"] = len(res.candidates) if res else 0
    meta["usage"] = dict(llm_usage)
    summary = _summary(envelope, titles)
    trace.nodes[-1]["output"].update(format=envelope["format"], summary=summary, books=[{"book_list_id": i} for i in ids])
    return ChatResult(envelope=envelope, summary=summary, recommendations=recommendations, meta=meta)


__all__ = ["respond", "ChatResult", "FORMATS"]
