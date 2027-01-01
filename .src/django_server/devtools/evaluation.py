"""모델 평가 채점 — 저장된 응답(BenchmarkResult.output)을 지금 정답으로 채점합니다.

점수를 저장하지 않고 볼 때마다 계산하므로, 정답을 고치면 모델을 다시 실행하지 않아도 점수가 바뀝니다.
DB나 네트워크를 쓰지 않는 함수만 둡니다.
"""

import math
from collections.abc import Iterable

from chat.models import ChatMessage

from .benchmark import coverage

# 채점할 수 있는 항목 (FastAPI schemas/analysis.QueryAnalysis의 필드)
FIELDS = {"intent": "의도", "keywords": "키워드", "domains": "분야", "level": "수준", "goal": "목표",
          "mentioned_books": "언급한 책", "exam_type": "시험 종류", "missing_info": "부족한 정보"}
SENTENCE_FIELDS = ("goal", "missing_info")      # 정답의 낱말이 모두 들어 있으면 맞음


# ── 질문 분석 ─────────────────────────────────────────────────

def norm(s: str) -> str:
    return "".join(s.lower().split())


def values_of(field: str, analysis: dict) -> list[str]:
    """분석 결과에서 채점할 값 목록."""
    if field == "level":
        return analysis.get("level_range") or ([analysis["level"]] if analysis.get("level") else [])
    v = analysis.get(field)
    return v if isinstance(v, list) else [v] if v else []


def same(field: str, alt: str, got: str) -> bool:
    if field in SENTENCE_FIELDS:
        return all(norm(w) in norm(got) for w in alt.split())
    return norm(alt) == norm(got)


def items_of(answer: list[list[str]], rule: str) -> list[list[str]]:
    """채점 단위. all(복수) = 값마다 하나, any(단일) = 전부 합쳐 하나."""
    if not answer:
        return []
    return [[w for item in answer for w in item]] if rule == "any" else answer


def grade(field: str, answer: list[list[str]], rule: str, analysis: dict) -> dict:
    """{"hits": 채점 단위마다 맞았는지, "extra": 정답 밖 값}. 정답이 없으면 hits가 비어 점수에 들어가지 않음."""
    got, items = values_of(field, analysis), items_of(answer, rule)
    hits = [any(same(field, alt, g) for alt in item for g in got) for item in items]
    extra = [g for g in got if not any(same(field, alt, g) for item in items for alt in item)]
    return {"hits": hits, "extra": extra}


def analysis_of(output: dict) -> dict:
    """채점할 분석 결과. 형식 오류로 분석이 없으면 {} (모든 항목이 빠진 응답).

    의도는 모델이 낸 원본으로 봄: 서비스는 모르는 값을 specific_search로 바꾸고 "찾아줘" 질문을 keyword_search로 고치므로,
    고친 값으로 채점하면 틀린 모델이 맞은 것이 됨. 원본이 목록에 없는 값이면 빈 값.
    """
    analysis = output.get("analysis") or {}
    if not analysis:
        return {}
    intent = (output.get("raw") or {}).get("intent")
    return {**analysis, "intent": intent if intent in ChatMessage.QuestionType.values else None}


def grade_result(case, result, columns: Iterable[str], rules: dict[str, str]) -> dict[str, dict] | None:
    """응답 1건을 지금 정답으로 채점 {항목: grade()}. 실행 뒤 질문이 바뀌었으면 None (미평가)."""
    if result.input != case.input:
        return None
    answers, analysis = case.expected.get("answers", {}), analysis_of(result.output)
    return {f: grade(f, answers.get(f, []), rules.get(f, "all"), analysis) for f in columns}


def tally(grades: Iterable[dict[str, dict]]) -> dict[str, tuple[int, int]]:
    """응답 여러 건의 {항목: (맞은 수, 전체 수)}와 "total". 질문별 평균이 아니라 모두 합쳐서 셈."""
    out = {"total": (0, 0)}
    for g in grades:
        for field, r in g.items():
            for key in (field, "total"):
                hit, total = out.get(key, (0, 0))
                out[key] = (hit + sum(r["hits"]), total + len(r["hits"]))
    return out


# ── 임베딩 검색 ───────────────────────────────────────────────

def ranking_of(output: dict, searchable: set[int], by: str) -> list[int]:
    """저장된 도서 순서. 실행한 뒤 검색 대상에서 빠진 도서(비활성, 지움)는 뺌."""
    return [i for i in (output["rules"] if by == "rules" else (pk for pk, _ in output["ranked"])) if i in searchable]


def score_ranking(case, result, answer_ids: set[int], searchable: set[int], by: str = "vector") -> dict | None:
    """질문 하나의 정답 비율 {found, until, ratio, threshold, skipped}. 미평가면 None.

    answer_ids: 지금 정답의 book_list_id (종 단위). searchable: 지금 검색 대상인 도서.
    by: "vector"(임베딩만) 또는 "rules"(규칙 적용). 규칙 순서는 유사도순이 아니어서 threshold가 None.
    """
    if result.input != case.input:
        return None
    sims = {i: s for i, s in result.output["ranked"]}
    if (answer_ids & searchable) - sims.keys():     # 실행한 뒤 새로 들어온 책이 정답
        return None
    relevant = answer_ids & searchable
    if not relevant:
        return None
    ranked = ranking_of(result.output, searchable, by)
    c = coverage(ranked, relevant)
    return {**c, "threshold": sims[ranked[c["until"] - 1]] if by == "vector" else None,
            "skipped": len(answer_ids - relevant)}


# ── 화면 표시 ─────────────────────────────────────────────────

def percent(hit: float, total: float) -> int | None:
    """정수 %. 하나라도 빠졌으면 반올림해도 100이 되지 않게 함 (199/200 → 99)."""
    if not total:
        return None
    return 100 if hit >= total else min(99, round(100 * hit / total))


def floor3(x: float) -> float:
    """임계값 표시. 반올림으로 커지면 그 값으로 검색할 때 마지막 정답이 빠지므로 버림 (0.5529 → 0.552)."""
    return math.floor(round(x * 1000, 6)) / 1000
