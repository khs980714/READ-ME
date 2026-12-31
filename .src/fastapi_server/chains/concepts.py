"""한 방향 개념 사전 — 질문의 말이 책 제목에는 다른 말로 나올 때 더할 검색어.

"좋은 코드" 질문에는 "클린 코드" 책이 맞지만 반대로 "클린 코드" 질문을 "좋은 코드"로 넓히지는 않습니다.
양쪽이 같은 뜻이면 여기가 아니라 동의어(search_synonyms)에 넣습니다. 사람마다 답이 달라지는 말도 넣지 않고
되묻기(broad_topics.json)로 보냅니다. 추가할 때는 더할 검색어가 제목에 있는 책이 실제로 있는지 확인하세요.
"""

from collections.abc import Sequence

from chains.keywords import expand_terms, mentions
from chains.ranking import topic_keywords

_CONCEPTS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("좋은 코드", "깨끗한 코드"), ("클린 코드", "코딩의 기술", "코딩의기술", "심플 소프트웨어")),
    (("리팩터링", "리팩토링"), ("클린 코드", "유지보수")),
    (("동시 접속", "대용량 트래픽"), ("시스템 설계",)),
    (("실시간 처리", "메시지 큐"), ("카프카",)),
    (("컨테이너",), ("도커", "쿠버네티스")),
    (("ORM",), ("JPA",)),
    (("IDE", "개발 도구"), ("인텔리제이", "IntelliJ")),
    (("OS",), ("운영체제",)),
    (("데이터 시각화",), ("D3.js", "데이터 스토리")),
    (("자연어 처리", "NLP"), ("임베딩", "챗봇", "LLM")),
    (("바이브 코딩", "AI 코딩 도구"), ("클로드 코드",)),
    (("업무 자동화",), ("RPA",)),
    (("게임", "VR", "AR", "메타버스"), ("유니티",)),
    (("IT 상식", "IT 교양"), ("IT 지식", "IT 5분", "IT 사용설명서")),
    (("이력서",), ("자소서",)),
    (("PM", "기획자"), ("프로덕트 매니저", "서비스 기획")),
    (("창업", "스타트업"), ("린 스타트업",)),
    (("목표 관리", "성과 관리"), ("OKR",)),
    (("물류", "창고 관리"), ("WMS",)),
    (("노트 정리", "메모"), ("옵시디언",)),
]


def concept_terms(text: str) -> list[str]:
    """text에 있는 개념어에 더할 검색어."""
    return list(dict.fromkeys(t for words, extra in _CONCEPTS if any(mentions(text, w) for w in words) for t in extra))


def keyword_groups(question: str, keywords: Sequence[str]) -> list[list[str]]:
    """순위 규칙에 쓸 키워드 묶음. 묶음의 말 중 하나라도 제목에 있으면 그 키워드가 맞은 것으로 봄.

    키워드마다 동의어와 더할 검색어를 묶고, 질문에만 있는 개념어("좋은 코드")는 묶음을 하나 더 만듦.
    """
    groups = [list(dict.fromkeys([*expand_terms([k], 8), *expand_terms(concept_terms(k), 12)])) for k in topic_keywords(keywords)]
    covered = {w for g in groups for w in g}
    for words, extra in _CONCEPTS:
        if any(mentions(question, w) for w in words) and not covered & set(extra):
            groups.append([*words, *expand_terms(list(extra), 12)])
    return groups
