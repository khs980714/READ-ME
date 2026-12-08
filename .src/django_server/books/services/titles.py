"""도서 제목에서 판차·출판 연도 추출."""

import re


_EDITION_RE = re.compile(
    r"(?:"
    r"\s*[\(\[（［][^\)\]）］]*?(?:판|편|개정|증보|완전개정|전면개정)\w*[\)\]）］]"  # (제2판), (심화편) 등
    r"|\s+개정증보판"                          # 개정증보판 (괄호 없음)
    r"|\s+(?:전면개정|완전개정|개정)\d*판"     # 개정판, 개정2판
    r"|\s+제\d+판"                             # 제2판, 제3판
    r"|\s+\d+판\b"                             # 2판, 3판
    r"|\s+\d+권$"                              # 1권, 2권 (끝)
    r"|\s+부록$"                               # 부록 (끝)
    r"|\s+기출(?:문제집|공략)$"               # 기출문제집, 기출공략 (끝)
    r"|\s+(?:이론|실기)편\s+\d+$"             # 이론편 1, 실기편 2 (끝)
    r")",
    re.IGNORECASE,
)

_YEAR_RE = re.compile(r"20[2-3]\d")


def extract_edition_info(title: str) -> tuple[str, str]:
    """(edition_str, base_title) 반환. 패턴 없으면 ('', title)."""
    m = _EDITION_RE.search(title)
    if not m:
        return "", title
    edition = m.group().strip()
    base = (title[: m.start()] + title[m.end() :]).strip()
    return edition, base


def extract_publication_year(title: str, description: str = "") -> int | None:
    """제목(1차) → 설명(2차) 순으로 연도 추출. 없으면 None."""
    m = _YEAR_RE.search(title)
    if m:
        return int(m.group())
    if description:
        m = _YEAR_RE.search(description)
        if m:
            return int(m.group())
    return None
