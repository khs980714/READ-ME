"""벡터 검색 순위를 제목 일치로 조정하는 규칙 (순수 함수 — DB·LLM 없음).

벤치마크(POST /models/rank)의 "규칙 적용" 결과를 만듭니다. 검증용 문항에서 정답 밀집도가 떨어져 서비스 검색에는 아직 쓰지 않습니다.
모델마다 유사도 값의 범위가 다르므로 점수가 아니라 순위로 계산합니다.

    조정 순위 = 벡터 순위 / (1 + (TITLE_BOOST - 1) × r)
    r = 제목·부제에 있는 키워드 수 / 전체 키워드 수 (동의어·개념 사전 포함)
"""

import re
from collections.abc import Sequence

from chains.keywords import mentions

TITLE_BOOST = 4     # 임베딩 문항 30개에서 2~5 중 정답 밀집도가 가장 높았던 값

# 주제가 아닌 말 (수준·형식)
GENERIC = re.compile(
    r"^(?:입문|기초|기본|초급|중급|고급|심화|개요|실습|실전|문법|활용|준비|이해|핵심|정리|공부|학습|"
    r"및|과|와|책|도서|프로젝트|포트폴리오|튜닝|최적화|전략|방법|실무)$"
)


def core_terms(text: str) -> list[str]:
    """'SQL 중급 튜닝' → ['SQL'], '백엔드 프로젝트 및 포트폴리오' → ['백엔드']."""
    return [w for w in re.split(r"[\s·/,()]+", text) if w and not GENERIC.match(w)]


def topic_keywords(keywords: Sequence[str]) -> list[str]:
    """수준·형식만 뜻하는 키워드를 뺌."""
    return [k for k in dict.fromkeys(keywords) if core_terms(k)]


def title_ratio(book: dict, groups: Sequence[Sequence[str]]) -> float:
    """제목·부제에 있는 키워드 비율 (0~1). groups: 키워드마다 [키워드, 동의어, …] (chains/concepts.keyword_groups)."""
    if not groups:
        return 0.0
    text = [book.get("title") or "", book.get("subtitle") or ""]
    return sum(any(mentions(t, w) for t in text for w in g) for g in groups) / len(groups)


def rerank(ranked: Sequence[int], books: dict[int, dict], groups: Sequence[Sequence[str]],
           boost: float = TITLE_BOOST) -> list[tuple[int, float]]:
    """벡터 순위대로 놓인 book_list_id → 조정한 순위의 (book_list_id, r). 조정 순위가 같으면 r이 큰 책, 그다음 벡터 순위."""
    rows = [(n / (1 + (boost - 1) * r), -r, n, i, r)
            for n, i in enumerate(ranked, 1) for r in [title_ratio(books.get(i, {}), groups)]]
    return [(i, r) for *_, i, r in sorted(rows)]
