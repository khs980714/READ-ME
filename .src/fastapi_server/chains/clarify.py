"""되묻기에 대한 답 확인과 이어 가기 (docs/chatbot-design.md §6-8).

되물은 응답은 envelope["pending"]에 원래 질문과 분석을 남기고, 다음 메시지가 오면 Django가 그대로 돌려줍니다.
  resolve()      : 되물은 것에 대한 답인가? 규칙으로 확실한 것만 판정하고 나머지는 LLM에 물음
  from_history() : 앞 대화에서 이미 말한 값이 있으면 묻지 않고 그 값을 씀
  apply_answer() : 답을 넣어 다시 분석한 결과를 이전 질문의 의도로 보정
"""

import logging
import re
from dataclasses import dataclass, field

from langchain_core.messages import HumanMessage
from openai import RateLimitError

from chains import broad
from chains.keywords import mentions
from chains.llm_json import invoke_json, load_prompt_file, render_prompt
from schemas.analysis import PendingClarify, QueryAnalysis

logger = logging.getLogger(__name__)

UNKNOWN_OPTION = "아직 모르겠어요"
MAX_VALUES = 2
_PROMPT = load_prompt_file("clarify_check.md")

_NEGATION = re.compile(r"말고|빼고|제외|아니|싫")
_UNKNOWN = re.compile(r"모르|몰라|상관\s*없|아무거나|못\s*정|안\s*정|골라\s*줘|글쎄")
# 갈래 말을 지운 뒤 남아도 되는 조사·어미·군말 (긴 것부터 지움)
_FILLER = sorted((
    "저는 나는 전 난 제가 내가 지금 요즘 현재 일단 우선 먼저 둘다 모두 전부 다 "
    "로할게요 으로할게요 할게요 할래요 하려고요 하려고해요 할거예요 할거에요 할예정이에요 하고싶어요 하고싶습니다 해보고싶어요 배우고싶어요 "
    "공부하고있어요 공부하고있습니다 공부중이에요 공부중입니다 공부할래요 공부할게요 공부하려고요 공부하고싶어요 "
    "배우고있어요 배우고있습니다 배우는중이에요 쓰고있어요 하고있어요 하고있습니다 하는중이에요 "
    "선택할게요 선택 부탁해요 부탁드려요 좋아요 좋겠어요 관심있어요 관심이있어요 궁금해요 생각중이에요 생각하고있어요 "
    "공부 개발 언어 쪽 분야 그리고 또는 하고 이랑 랑 이나 나 와 과 을 를 은 는 이 가 에 로 으로 도 만 요 이요 예요 이에요 입니다 네 넵"
).split(), key=len, reverse=True)


@dataclass
class Resolution:
    result: str                                         # answer | unknown | new_question
    by: str                                             # rule | llm | history
    question: str                                       # 이후 단계가 쓸 질문 (답이면 원래 질문 + 답)
    values: list[str] = field(default_factory=list)
    topic: str = ""
    need: str = ""

    @property
    def answered(self) -> bool:
        return self.result == "answer"

    @property
    def record(self) -> dict:
        return {"topic": self.topic, "result": self.result, "values": self.values, "by": self.by}


# ── 갈래 낱말 ─────────────────────────────────────────────────

def _answer_of(branch: dict) -> str:
    return branch.get("answer") or branch["value"]


def _words(branch: dict) -> list[str]:
    """이 갈래를 골랐다고 볼 수 있는 말."""
    out = [branch["value"], *branch.get("strong", []), *branch.get("weak", [])]
    out += [p for p in re.split(r"[·()]", branch["label"]) if p.strip()]
    if sub := branch.get("topic"):
        out += broad.TOPICS[sub]["terms"]
    return [w.strip() for w in out]


def _match(topic: str, text: str) -> tuple[list[str], list[str]]:
    """text가 고른 갈래의 (답으로 쓸 값, 찾은 낱말). 갈래 순서대로."""
    values, words = [], []
    for b in broad.TOPICS[topic]["branches"]:
        hit = [w for w in _words(b) if mentions(text, w)]
        value = _answer_of(b)
        if sub := b.get("topic"):
            # "개발 분야"를 물었는데 "스프링"이라고 답하면 분야(백엔드)와 언어(Java)를 함께 정한 것
            for s in broad.TOPICS[sub]["branches"]:
                if deep := [w for w in s.get("strong", []) if mentions(text, w)]:
                    hit += deep
                    value = f"{_answer_of(b)}/{s['value']}"
        if hit:
            values.append(value)
            words += hit
    return values, words


def _strip(text: str, words: list[str]) -> str:
    for w in sorted({broad.squash(w) for w in words}, key=len, reverse=True):
        text = text.replace(w, " ")
    out = []
    for part in text.split():       # 갈래 말이 있던 자리마다 따로 지움
        for f in _FILLER:
            part = part.replace(f, "")
        out.append(part)
    return "".join(out)


# ── 답 확인 ───────────────────────────────────────────────────

def _by_rule(reply: str, pending: PendingClarify) -> tuple[str, list[str]] | None:
    """확실한 것만 (판정, 값). 애매하면 None."""
    squashed = broad.squash(reply)
    if squashed == broad.squash(UNKNOWN_OPTION) or squashed == broad.squash(pending.question):
        return "unknown", []        # 같은 질문을 다시 보낸 것도 못 정한 것으로 봄
    option = next((o for o in pending.options if broad.squash(o) == squashed), None)
    if option:
        if _UNKNOWN.search(option):
            return "unknown", []
        for b in broad.TOPICS.get(pending.topic, {}).get("branches", []):
            if b["label"] == option:
                return "answer", [_answer_of(b)]
        return "answer", [option]
    if _NEGATION.search(reply):
        return None
    values, words = _match(pending.topic, reply) if pending.topic else ([], [])
    if values:
        return ("answer", values[:MAX_VALUES]) if not _strip(squashed, words) else None
    if len(reply) <= 20 and _UNKNOWN.search(reply):
        return "unknown", []
    return None


async def _by_llm(reply: str, pending: PendingClarify) -> tuple[str, list[str]]:
    prompt = render_prompt(_PROMPT, {"question": pending.question, "need": pending.need,
                                     "options": " / ".join(pending.options), "reply": reply})
    try:
        data = await invoke_json("analyzer", [HumanMessage(content=prompt)])
    except RateLimitError:
        raise
    except Exception as exc:
        logger.warning("되묻기 답 확인 실패, 새 질문으로 처리: %s", exc)
        return "new_question", []
    result = data.get("result")
    if result not in ("answer", "unknown", "new_question"):
        return "new_question", []
    raw = data.get("values") if result == "answer" and isinstance(data.get("values"), list) else []
    values: list[str] = []
    for v in raw:
        if not isinstance(v, str) or not v.strip():
            continue
        known = _match(pending.topic, v)[0] if pending.topic else []
        for x in known[:1] or [" ".join(v.split())[:30]]:
            if x not in values:
                values.append(x)
    if result == "answer" and not values:
        return "unknown", []
    return result, values[:MAX_VALUES]


def merge_question(question: str, need: str, values: list[str]) -> str:
    return f"{question} ({need}: {', '.join(values)})"


async def resolve(reply: str, pending: PendingClarify) -> Resolution:
    by, found = "rule", _by_rule(reply, pending)
    if found is None:
        by, found = "llm", await _by_llm(reply, pending)
    result, values = found
    question = {"answer": merge_question(pending.question, pending.need, values), "unknown": pending.question}.get(result, reply)
    return Resolution(result, by, question, values, pending.topic, pending.need)


def from_history(question: str, history: list[dict]) -> Resolution | None:
    """되물을 질문인데 같은 대화의 앞 메시지에 답이 있으면 가장 최근에 말한 값을 씀."""
    m = broad.find_topic(question)
    if m is None or m.specific or broad.TOPICS[m.topic]["recommend"] != "ask":
        return None
    for h in reversed(history):
        text = h.get("content") or ""
        if h.get("role") != "user" or _NEGATION.search(text):
            continue
        if values := _match(m.topic, text)[0][:MAX_VALUES]:
            need = broad.TOPICS[m.topic]["need"]
            return Resolution("answer", "history", merge_question(question, need, values), values, m.topic, need)
    return None


# ── 답 반영 ───────────────────────────────────────────────────

def _chosen(topic: str, values: list[str]) -> list[dict]:
    return [b for b in broad.TOPICS[topic]["branches"] if any(v.split("/")[0] == _answer_of(b) for v in values)]


def _all_words(branch: dict) -> set[str]:
    out = set(branch.get("strong", []) + branch.get("weak", []))
    if sub := branch.get("topic"):
        out |= set(broad.TOPICS[sub]["terms"])
        for b in broad.TOPICS[sub]["branches"]:
            out |= _all_words(b)
    return out


def rejected_words(topic: str, values: list[str]) -> tuple[set[str], set[str]]:
    """(고르지 않은 갈래의 낱말, 고른 갈래의 낱말). 두 쪽에 다 있는 낱말은 고른 쪽."""
    if topic not in broad.TOPICS:
        return set(), set()
    chosen = _chosen(topic, values)
    keep = set().union(*(_all_words(b) for b in chosen), *(v.split("/") for v in values))
    drop = set().union(*(_all_words(b) for b in broad.TOPICS[topic]["branches"] if b not in chosen))
    return drop - keep, keep


def apply_answer(a: QueryAnalysis, res: Resolution, prev: QueryAnalysis | None = None) -> QueryAnalysis:
    """답을 넣어 다시 분석한 결과를 보정. prev = 되묻기 전 질문의 분석 (앞 대화에서 찾은 답이면 없음)."""
    a = a.model_copy(deep=True)
    if prev:
        a.intent = prev.intent
        a.wants_order = a.wants_order or prev.wants_order
        a.level = a.level or prev.level
        a.level_range = a.level_range or prev.level_range
        a.goal = a.goal or prev.goal
        a.is_followup, a.is_rephrase, a.dissatisfaction_signal = True, False, False
        a.missing_info = []
    a.must_ask = False
    if not res.answered:
        return a
    drop, keep = rejected_words(res.topic, res.values)

    def ok(text: str) -> bool:
        return any(mentions(text, w) for w in keep) or not any(mentions(text, w) for w in drop)

    broad_word = [res.topic] if mentions(res.question, res.topic) else []
    merged = list(dict.fromkeys([*broad_word, *(p for v in res.values for p in v.split("/")), *(k for k in a.keywords if ok(k))]))
    a.keywords = merged[:6]
    a.stage_queries = [q for q in a.stage_queries if ok(q)]
    return a


def rejected_books(res: Resolution, books: list[dict]) -> set[int]:
    """제목에 고르지 않은 갈래의 말만 있는 책 ("파이썬"이라고 답했는데 자바 책이 나오지 않게 검색에서 뺌).

    분야(개발 전반 → 백엔드)처럼 갈래가 다시 나뉘는 경우는 겹치는 책이 많아 거르지 않음.
    """
    if res.topic not in broad.TOPICS or any("topic" in b for b in broad.TOPICS[res.topic]["branches"]):
        return set()
    drop, keep = rejected_words(res.topic, res.values)
    return {b["book_list_id"] for b in books
            if any(mentions(b["title"], w) for w in drop) and not any(mentions(b["title"], w) for w in keep)}


def answer_notice(res: Resolution, missing: list[str]) -> list[str]:
    """작성기에 줄 [서버 안내]. missing = 라운지에 책이 없는 답."""
    said = "앞 대화에서" if res.by == "history" else "되묻기에"
    out = [f"사용자가 {said} '{res.need}: {', '.join(res.values)}'(이)라고 답했습니다. 첫 text에서 이 조건에 맞췄다고 한 번 언급하세요."]
    if missing:
        subject = f"{res.need}와 무관한 {res.topic} 책" if res.topic else "질문에 맞는 책"
        out.append(f"라운지에 {', '.join(missing)}{'(으)로 된 ' + res.topic if res.topic else ''} 책이 없습니다. notice로 알리고 {subject}만 고르세요.")
    return out


def make_pending(topic: str, need: str, asked: list[str], question: str, options: list[str], a: QueryAnalysis) -> dict:
    """다음 메시지에서 이어 가기 위해 응답에 남기는 값 (화면에는 전달되지 않음)."""
    # 목록 질문("백엔드")에서 되물었으면 답을 받은 뒤 제목 목록이 아니라 추천이 나오게 함
    intent = "specific_search" if a.intent == "keyword_search" else a.intent
    return {"topic": topic, "need": need, "asked": asked, "question": question, "options": options,
            "analysis": {"intent": intent, "level": a.level, "level_range": a.level_range, "goal": a.goal,
                         "keywords": a.keywords, "wants_order": a.wants_order}}
