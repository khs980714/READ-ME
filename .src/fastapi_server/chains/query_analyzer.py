"""질문 분석기 — intent·키워드·수준·목표 등을 JSON으로 추출 (docs/chatbot-design.md §5-1).

LLM 실패 시에도 대화가 끊기지 않도록 정규식 기반 최소 분석으로 대체합니다.
"""

import hashlib
import logging
import re
from collections.abc import Callable, Iterable

from langchain_core.messages import HumanMessage
from openai import RateLimitError

from chains.keywords import expand_terms, known_terms
from chains.llm_json import invoke_json, load_prompt_file, prompt_version, render_prompt
from chains.search import BOOK_CODE_RE
from constants import CATEGORIES, INTENTS, LEVELS
from schemas.analysis import QueryAnalysis

logger = logging.getLogger(__name__)


# 상수 자리표시자는 서버 시작 시 1회 채우고, {{history}}·{{question}}은 요청마다 채움
_PROMPT = render_prompt(load_prompt_file("analyzer.md"), {
    "intent_count": str(len(INTENTS)),
    "intents": " | ".join(INTENTS),
    "category_count": str(len(CATEGORIES)),
    "categories": ", ".join(CATEGORIES),
    "levels": " | ".join(LEVELS),
})
ANALYZER_PROMPT_VERSION = prompt_version(_PROMPT)
# 평가 기록용: 버전 글자를 올리지 않고 프롬프트만 고쳐도 달라지게 내용의 해시를 붙임
ANALYZER_PROMPT_ID = f"{ANALYZER_PROMPT_VERSION}+{hashlib.sha256(_PROMPT.encode()).hexdigest()[:8]}"

_LIST_RE = re.compile(r"(?:도서|책)\s*(?:조회|목록)|조회|(?:도서|책)\s*(?:이\s*)?있(?:어|나요|나|습니까|는지)|보여")
# "순서대로·뭐부터" — LLM이 wants_order를 놓쳐도 단계형(roadmap)으로 답하도록 보완
_ORDER_RE = re.compile(r"순서|차례대로|단계별|로드맵|(?:뭐|무엇|무슨\s*책|어디(?:서|에서)?)\s*부터|어디서\s*시작")
# "장고 책 찾아줘" — 주제 말고 다른 조건이 없는 모양 (공백·문장부호를 뺀 글자로 비교)
_FIND_RE = re.compile(r"(.+?)(?:에대한|에관한|관련(?:된|한)?)?(?:책|도서|서적)들?(?:을|를|좀|한번|다|모두|전부)*(?:찾아|검색해)"
                      r"(?:봐)?(?:줘|주라|주세요|주실래요?|줄래|주십시오)요?")
_LEVEL_WORDS = {"입문": "입문", "초보": "입문", "기초": "입문", "초급": "초급", "중급": "중급", "고급": "고급", "심화": "고급"}


def _format_history(history: list[dict], limit: int = 4) -> str:
    lines = []
    for h in history[-limit:]:
        role = "사용자" if h.get("role") == "user" else "챗봇"
        content = " ".join((h.get("content") or "").split())[:300]
        lines.append(f"{role}: {content}")
    return "\n".join(lines) if lines else "(없음)"


def is_list_question(question: str) -> bool:
    """"있어?", "목록"처럼 무엇이 있는지만 묻는 질문인가 (LLM 없이 판단할 때)."""
    return bool(_LIST_RE.search(question))


def is_plain_find(question: str, terms: Iterable[str]) -> bool:
    """"장고 책 찾아줘"처럼 terms 중 하나만 대고 찾아 달라는 질문인가. "입문자용 장고 책 찾아줘"는 조건이 있으므로 아님."""
    squash = lambda t: re.sub(r"[\s.,!?~]+", "", t).lower()      # noqa: E731
    m = _FIND_RE.fullmatch(squash(question))
    return bool(m) and m.group(1) in {squash(t) for t in terms}


def fallback_analysis(question: str) -> QueryAnalysis:
    """LLM 없이 만드는 최소 분석 (분석기 장애 대비)."""
    if BOOK_CODE_RE.search(question):
        return QueryAnalysis(intent="book_detail", mentioned_books=[m.group(1) for m in BOOK_CODE_RE.finditer(question)])
    if is_list_question(question):
        return QueryAnalysis(intent="keyword_search")
    level = next((v for k, v in _LEVEL_WORDS.items() if k in question), None)
    if level:
        return QueryAnalysis(intent="level_based", level=level)
    return QueryAnalysis(intent="specific_search", confidence=0.7)


def _complete(analysis: QueryAnalysis, question: str) -> QueryAnalysis:
    """LLM이 놓친 값을 규칙으로 보완 (정상 경로·대체 경로 공통)."""
    analysis.wants_order = analysis.wants_order or bool(_ORDER_RE.search(question))
    # "찾아줘"는 추천으로도 목록으로도 읽혀, 직전 대화에 따라 LLM의 판단이 달라짐 → 조건이 없으면 항상 목록
    if analysis.intent == "specific_search" and is_plain_find(question, expand_terms(analysis.keywords[:1]) or known_terms()):
        analysis.intent = "keyword_search"
    return analysis


async def analyze_with_raw(question: str, history: list[dict]) -> tuple[QueryAnalysis, dict]:
    """LLM 분석만 (실패하면 예외). (서비스가 쓰는 분석, 모델이 낸 JSON 그대로) — 평가는 규칙이 고치기 전 값도 봄."""
    prompt = render_prompt(_PROMPT, {"history": _format_history(history), "question": question})
    data = await invoke_json("analyzer", [HumanMessage(content=prompt)])
    return _complete(QueryAnalysis.model_validate(data), question), data


async def analyze_with_llm(question: str, history: list[dict]) -> QueryAnalysis:
    return (await analyze_with_raw(question, history))[0]


async def analyze_question(question: str, history: list[dict],
                           on_fallback: Callable[[Exception], None] | None = None) -> QueryAnalysis:
    try:
        return await analyze_with_llm(question, history)
    except RateLimitError:
        raise
    except Exception as exc:  # 파싱·검증·네트워크 오류 → 규칙 기반 대체
        logger.warning("질문 분석 실패, 규칙 기반으로 대체: %s", exc)
        if on_fallback:
            on_fallback(exc)
        return _complete(fallback_analysis(question), question)
