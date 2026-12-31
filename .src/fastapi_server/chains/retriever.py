"""
검색 보조 규칙 — 자격증명·필기/실기 필터, 조회 키워드 추출, 질문 유형별 유사도 임계값.

실제 intent별 검색 전략은 chains/search.py 가 담당합니다.
"""

import re

from config import settings

# ── 자격증명 추출 패턴 ─────────────────────────────────────────
# 우선순위: 산업기사 > 기술사 > 기능사 > 기사 (긴 접미사 먼저 → 오매칭 방지)
_CERT_NAME_RE = re.compile(
    r'[가-힣]+(?:산업기사|기술사|기능사|기사)',
)


def extract_certification_name(question: str) -> str | None:
    """질문에서 자격증명을 추출합니다.

    예) "정보처리기사 실기 대비 도서" → "정보처리기사"
        "정보처리산업기사 추천해줘"  → "정보처리산업기사"
        "파이썬 도서 추천"           → None (자격증명 없음)
    """
    m = _CERT_NAME_RE.search(question)
    return m.group() if m else None


def filter_by_certification(cert_name: str, books: list[dict]) -> list[dict]:
    """자격증명과 다른 등급의 자격증 도서를 필터링합니다.

    도서 제목에서 자격증명을 추출한 뒤, 질문에 언급된 자격증명과 다르면 제외합니다.
    제목에 자격증명이 없는 도서(일반 도서)는 유지합니다.

    예) cert_name="정보처리기사" → "정보처리산업기사 실기" 제목의 도서 제외
        cert_name="정보처리기사" → "파이썬 완벽 가이드" 제목의 도서 유지

    필터링 결과가 비어있으면 원본 목록을 반환합니다 (안전 fallback).
    """
    filtered = []
    for book in books:
        title_cert = _CERT_NAME_RE.search(book["title"])
        if title_cert is None:
            filtered.append(book)
        elif title_cert.group() == cert_name:
            filtered.append(book)

    return filtered if filtered else books


def extract_exam_type(question: str) -> str | None:
    """질문에서 시험 유형(실기/필기)을 추출합니다.

    둘 다 포함되거나 둘 다 없으면 None 반환 (필터링 불필요).
    """
    has_silgi = "실기" in question
    has_pilgi = "필기" in question
    if has_silgi and not has_pilgi:
        return "실기"
    if has_pilgi and not has_silgi:
        return "필기"
    return None


def filter_by_exam_type(exam_type: str, books: list[dict]) -> list[dict]:
    """시험 유형(실기/필기)과 맞지 않는 도서를 필터링합니다.

    판단 기준 (제목 기준):
      - 요청 유형만 포함 → 유지
      - 요청 유형 + 반대 유형 모두 포함 (예: '필기 + 실기 올인원') → 유지
      - 반대 유형만 포함 → 제외
      - 둘 다 없음 (일반 도서) → 유지

    예) exam_type="실기"
      "정보처리기사 실기"             → 유지 (실기 있음)
      "정보처리기사 필기"             → 제외 (필기만 있음)
      "정보처리기사 필기 + 실기 올인원" → 유지 (둘 다 있음)
      "파이썬 완벽 가이드"            → 유지 (둘 다 없음)

    필터링 결과가 비어있으면 원본 목록을 반환합니다 (안전 fallback).
    """
    opposite = "필기" if exam_type == "실기" else "실기"
    filtered = []
    for book in books:
        title = book["title"]
        has_target = exam_type in title
        has_opposite = opposite in title
        if has_opposite and not has_target:
            # 반대 유형만 있음 → 제외
            continue
        filtered.append(book)

    return filtered if filtered else books

# 조회 의도 질문에서 기술·주제 키워드를 추출하기 위한 패턴 목록
# 우선순위 순으로 적용 (앞 패턴이 먼저 매칭)
_KEYWORD_EXTRACT_PATTERNS = [
    # "AWS 도서 조회해줘" / "파이썬 책 있어?" 형태
    re.compile(r'^(.+?)\s+(?:도서|책)\s*(?:조회|목록|있어|있나|보여|알려)', re.IGNORECASE),
    # "AWS 관련 도서" / "파이썬 관련 책"
    re.compile(r'^(.+?)\s+관련\s+(?:도서|책)', re.IGNORECASE),
    # "AWS에 대한 도서" / "파이썬에 관한 책"
    re.compile(r'^(.+?)\s*(?:에\s*대한|에\s*관한|에\s*관련된)\s+(?:도서|책)', re.IGNORECASE),
    # "도서 목록 조회해줘" 같은 순수 조회 (기술명 없음)
    re.compile(r'^(.+?)\s+(?:조회|목록)', re.IGNORECASE),
]

# 키워드 추출 후 제거할 후처리 패턴
_KEYWORD_CLEANUP = re.compile(
    r'\s*(?:도서|책|조회해줘?|조회해줄래\??|조회|있어\??|있나요\??|있나\??|'
    r'있습니까\??|있는지|보여줘?|알려줘?|알려주세요|목록|관련|관한|어떤|뭐가|뭐)\s*',
    re.IGNORECASE,
)


def extract_search_keyword(question: str) -> str:
    """조회 질문에서 검색 키워드를 추출합니다.

    예) "AWS 도서 조회해줘" → "AWS"
        "파이썬 관련 책 있어?" → "파이썬"
        "aws 책 보여줘" → "aws"
    """
    for pattern in _KEYWORD_EXTRACT_PATTERNS:
        m = pattern.match(question.strip())
        if m:
            keyword = m.group(1).strip()
            keyword = _KEYWORD_CLEANUP.sub(' ', keyword).strip()
            if keyword:
                return keyword

    # 패턴 미매칭 시: 불필요한 단어 제거 후 반환
    cleaned = _KEYWORD_CLEANUP.sub(' ', question).strip()
    return cleaned if cleaned else question.strip()

THRESHOLD_MAP: dict[str, float] = {
    "specific_search": settings.RECOMMENDATION_THRESHOLD_SPECIFIC_SEARCH,
    "goal_oriented": settings.RECOMMENDATION_THRESHOLD_GOAL_ORIENTED,
    "career_certification": settings.RECOMMENDATION_THRESHOLD_CAREER_CERTIFICATION,
    "level_based": settings.RECOMMENDATION_THRESHOLD_LEVEL_BASED,
}


_CERTIFICATION_KEYWORDS = re.compile(
    r'자격증|수험서|기출(?:문제)?|필기\s*(?:시험|준비|대비)|실기\s*(?:시험|준비|대비)|'
    r'SQLD|ITQ|MOS|CISA|리눅스마스터|정보보안기사|컴퓨터활용|컴활|워드프로세서',
    re.IGNORECASE,
)


# 시험 이름 판별 (앞에서부터 먼저 맞는 것). 산업기사를 기사보다 먼저 검사합니다.
_EXAM_PATTERNS: list[tuple[str, re.Pattern]] = [(name, re.compile(p, re.IGNORECASE)) for name, p in [
    ("정보처리산업기사", r"정보처리\s*산업기사|정처산기"),
    ("정보처리기사", r"정보처리\s*기사|정처기"),
    ("정보보안기사", r"정보보안\s*(?:산업)?기사"),
    ("빅데이터분석기사", r"빅데이터\s*분석\s*기사|빅분기"),
    ("ADsP", r"ADsP|데이터\s*분석\s*준전문가"),
    ("SQLD", r"SQLD|SQL\s*개발자|SQL\s*자격"),
    ("AWS 자격증", r"AWS\s*(?:공인|SAA|솔루션|자격)"),
    ("리눅스마스터", r"리눅스\s*마스터"),
    ("컴퓨터활용능력", r"컴퓨터\s*활용|컴활"),
    ("AI 비즈니스 TEST", r"AI\s*비즈니스\s*TEST"),
    ("ITQ", r"\bITQ\b"),
    ("MOS", r"\bMOS\b"),
]]


EXAM_NAMES = [name for name, _ in _EXAM_PATTERNS]


def exam_of(text: str) -> str | None:
    """제목·질문에서 시험 이름을 찾습니다. 없으면 None.

    예) "2025 시대에듀 유선배 SQL개발자(SQLD) 과외노트" → "SQLD"
        "자격증 대비 책 추천해줘" → None (특정 시험 없음)
    """
    for name, pat in _EXAM_PATTERNS:
        if pat.search(text or ""):
            return name
    m = _CERT_NAME_RE.search(text or "")
    return m.group() if m else None


def is_certification_query(question: str) -> bool:
    """질문이 자격증 취득 관련인지 판별합니다 (취업·포트폴리오와 구분)."""
    return bool(
        _CERTIFICATION_KEYWORDS.search(question) or extract_certification_name(question)
    )
