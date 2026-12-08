"""같은 시리즈의 여러 연도판·개정판 중 최신판만 남기기.

연도가 중요한 도서(자격증 수험서 등)는 출제 기준이 해마다 바뀌므로, 벡터 유사도가 더 높더라도
옛 판을 추천하면 안 됩니다. 예)
  "2024 시나공 정보처리기사 필기 기본서"(1권·2권·부록)
  "2025 시나공 정보처리기사 필기 기본서"(1권·2권·부록)
  "2026 시나공 정보처리기사 필기 기본서"(1권·2권·기출문제집)  → 2026판만 남김
  "2024 이지패스 ADsP …" / "이지패스 2026 ADsP …"              → 2026판만 남김
  "AWS … 어소시에이트 2/e" / "… 4/e"                          → 4/e만 남김
분권(1권·2권·부록)은 제목이 같으므로 같은 연도 안에서는 모두 유지됩니다.
"""

import re

_YEAR_RE = re.compile(r"(?<!\d)(20[1-3]\d)(?!\d)")
_EDITION_RE = re.compile(r"(\d+)\s*/\s*e\b|개정\s*(\d+)\s*판|제?\s*(\d+)\s*판", re.IGNORECASE)
# 판 표시는 제목이 아니라 edition 칸에 있으므로 제목 검색어에서 뺌
_EDITION_STRIP_RE = re.compile(r"\(?\s*(?:개정\s*\d*\s*판|개정|최신판|증보판|제?\d+\s*판|\d+\s*/\s*e)\s*\)?", re.IGNORECASE)
_NOISE_RE = re.compile(r"최신판|개정판|개정|최신|\(\s*\)|[\s\-·:,()\[\]]+")


def strip_edition(title: str) -> str:
    """제목에서 판 표시("개정판", "3/E", "(2판)" 등)를 빼고 공백을 정리."""
    return " ".join(_EDITION_STRIP_RE.sub(" ", title).split())


def year_of(book: dict) -> int:
    y = book.get("publication_year")
    if y:
        return int(y)
    m = _YEAR_RE.search(book.get("title") or "")
    return int(m.group(1)) if m else 0


def _edition_no(title: str) -> int:
    m = _EDITION_RE.search(title)
    if not m:
        return 0
    return int(next(g for g in m.groups() if g))


def series_key(title: str) -> str:
    t = _YEAR_RE.sub("", title or "")
    t = _EDITION_RE.sub("", t)
    return _NOISE_RE.sub("", t).lower()


def version_of(book: dict) -> tuple[int, int]:
    """(연도, 판차) — 제목에 연도가 있는 책만 연도를 비교에 사용."""
    title = book.get("title") or ""
    year = year_of(book) if _YEAR_RE.search(title) else 0
    return year, _edition_no(title)


def latest_editions(books: list[dict]) -> tuple[list[dict], int]:
    """시리즈별 최신판만 남김 (입력 순서 유지). Returns: (남은 책, 제외된 수)."""
    best: dict[str, tuple[int, int]] = {}
    for b in books:
        k = series_key(b.get("title") or "")
        v = version_of(b)
        if k and v > best.get(k, (-1, -1)):
            best[k] = v
    kept = [b for b in books if version_of(b) == best.get(series_key(b.get("title") or ""), version_of(b))]
    return kept, len(books) - len(kept)
