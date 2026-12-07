"""목차(toc) 분할·매칭 — workspace/1207_chatbot.md §6-6.

실제 데이터의 목차는 줄 단위이며 다음 패턴이 섞여 있습니다.
  - 장: "Chapter 01 …", "CHAPTER 1 …", "1장 …", "제1장 …", "PART 1 …", "1부: …", "01 …"
  - 절: "__ …", "_ …", 전각 공백(　) 들여쓰기, "01-1 …", "1.1 | …", "아이템 1. …"
  - 끝에 쪽 번호가 붙는 경우가 있음 ("1.2 | 집약형과 분할형 아키텍처 4")
목차 전체를 LLM에 넣지 않고, 키워드와 일치한 줄만 "장 > 절" 경로로 잘라 전달합니다.
"""

import re

_SECTION_PREFIX = re.compile(r"^(?:_+|　+|\s{2,}|-\s)")
_SECTION_NUM = re.compile(r"^(?:\d+[-.]\d+|아이템\s*\d+|Item\s*\d+)", re.IGNORECASE)
_PAGE_SUFFIX = re.compile(r"\s+\d{1,4}$")
_SPLIT_ONE_LINE = re.compile(r"(?=(?:Chapter|CHAPTER|PART|Part)\s*\d+|\d+장[.\s]|■)")


def split_toc(toc: str) -> list[tuple[int, str]]:
    """목차 → [(depth, 제목)] (depth 1=장, 2=절)."""
    if not toc:
        return []
    lines = toc.splitlines()
    if len(lines) <= 2 and len(toc) > 300:  # 줄바꿈 없는 목차
        lines = [x for x in _SPLIT_ONE_LINE.split(toc) if x.strip()]
    out: list[tuple[int, str]] = []
    for raw in lines:
        if not raw.strip():
            continue
        is_section = bool(_SECTION_PREFIX.match(raw))
        text = raw.strip().lstrip("_　-■ ").strip()
        text = _PAGE_SUFFIX.sub("", text)
        if not text:
            continue
        if _SECTION_NUM.match(text):
            is_section = True
        out.append((2 if is_section else 1, text[:120]))
    return out


def _compact(s: str) -> str:
    return "".join(s.lower().split())


_ASCII_RE = re.compile(r"^[A-Za-z0-9.+#\- ]+$")


def _matcher(term: str):
    """영문 용어는 단어 경계로("Rust"가 "Trust"에 걸리지 않게), 한글은 공백 무시 부분 일치로."""
    term = term.strip()
    if _ASCII_RE.match(term):
        rx = re.compile(r"(?<![A-Za-z])" + r"\s*".join(map(re.escape, term.split())) + r"(?![A-Za-z])", re.IGNORECASE)
        return lambda text: bool(rx.search(text))
    needle = _compact(term)
    return lambda text: needle in _compact(text)


def match_toc(toc: str, terms: list[str], max_matches: int = 4) -> list[str]:
    """terms 중 하나라도 포함한 목차 줄을 "장 > 절" 경로 문자열로 반환."""
    matchers = [_matcher(t) for t in terms if t and len(_compact(t)) >= 2]
    if not matchers:
        return []
    matches: list[str] = []
    chapter = ""
    for depth, text in split_toc(toc):
        if depth == 1:
            chapter = text
        if any(m(text) for m in matchers):
            path = f"{chapter} > {text}" if depth == 2 and chapter else text
            if path not in matches:
                matches.append(path)
            if len(matches) >= max_matches:
                break
    return matches


def toc_outline(toc: str, max_items: int = 12) -> list[str]:
    """장 제목 위주 요약 (book_detail 후보 컨텍스트용)."""
    chapters = [t for d, t in split_toc(toc) if d == 1]
    return chapters[:max_items]


# ── 전체 목차 트리 (목차 요청 응답용, LLM 미사용) ─────────────────────
# 도서마다 목차 표기가 제각각이라 (Chapter 01/01-1, 1장/01, PART/CHAPTER/Section, ▣ 01장:,
# === 1부 ===, Better way 1, "__"·"- " 들여쓰기, 끝의 쪽 번호 등) 줄 패턴으로 책별 구조를 추정합니다.

MAX_TOC_LINES = 400

_DECOR = re.compile(r"^[▣■□●◆◇▶•·★☆\s]+|^=+\s*|\s*=+$")
_MARK = re.compile(r"^(?:_+|-\s|　+|\s{2,}|\t+)")
_PAGE_TAIL = re.compile(r"\s*(?:_\s*)?\.{0,}\s*\d{1,4}\s*$")
_NOISE = re.compile(
    r"^\[?\s*(?:확인\s*문제|도전\s*문제|정리하기|자주\s*하는\s*질문|핵심\s*패키지와\s*함수"
    r"|(?:\d+\s*가지\s*)?키워드로\s*(?:끝내는|정리하는)\s*핵심\s*포인트)\s*\]?$"
)
_PART = re.compile(
    r"^\[?\s*(?:part\s*[\dIVX]+(?![a-z])|\d+\s*부\s*\]?(?=[\s:.\]]|$)|제\s*\d+\s*편|\d+\s*마당"
    r"|(?:첫|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열)째\s*마당|[〈<]\s*vol|\d+\.\s[^\]]*\]$)",
    re.IGNORECASE,
)
_CHAPTER = re.compile(r"^\[?\s*(?:chapter\s*\d+|제?\s*\d+\s*장(?=[\s:.\]]|$)|패턴\s*\d+\]|부록\s*[A-Z\d]\b)", re.IGNORECASE)
_EXERCISE = re.compile(r"(?:되새김|연습|확인|복습|실전)\s*문제|문제\s*풀이")
_TWO_DIGIT, _DASHED = 3, 1   # _SECTION_PATTERNS 인덱스
# 절 번호 패턴 — 앞에 있을수록 상위 (책에 있는 것 중 가장 상위를 절로, 나머지는 항목으로)
_SECTION_PATTERNS = [
    re.compile(r"^(?:section|섹션)\s*\d+", re.IGNORECASE),
    re.compile(r"^\d+[-.]\d+(?![-.]\d)"),
    re.compile(r"^(?:아이템|item|better\s*way|에피소드|lesson|unit|레슨)\s*\d+", re.IGNORECASE),
    re.compile(r"^\d{2}\s"),
    re.compile(r"^\d+\.\s"),
    re.compile(r"^\d+[-.]\d+[-.]\d+"),
]


def _section_pat(text: str) -> int | None:
    for n, pat in enumerate(_SECTION_PATTERNS):
        if pat.match(text):
            return n
    return None


def _parse_lines(toc: str) -> list[dict]:
    lines = (toc or "").splitlines()
    if len(lines) <= 2 and len(toc or "") > 300:
        lines = [x for x in _SPLIT_ONE_LINE.split(toc) if x.strip()]
    raw = [l for l in lines if l.strip()][:MAX_TOC_LINES]
    # 끝에 쪽 번호가 붙은 줄이 많은 책만 쪽 번호 제거 ("스프링 부트 3" 같은 제목 숫자 보호)
    strip_pages = sum(bool(re.search(r"\d\s*$", l)) for l in raw) > len(raw) * 0.4
    out = []
    for l in raw:
        marked = bool(_MARK.match(l))
        depth = len(l) - len(l.lstrip("_ \t\u3000")) if marked else 0
        text = _DECOR.sub("", l.strip().lstrip("_-·•").strip()).strip()
        if strip_pages:
            text = _PAGE_TAIL.sub("", text).strip()
        text = text[:120]
        if not text or _NOISE.match(text):
            continue
        kind = "part" if _PART.match(text) else "chapter" if _CHAPTER.match(text) else None
        if kind == "chapter" and _EXERCISE.search(text):   # "01장 되새김 문제"는 장 제목이 아님
            kind = None
        out.append({"text": text, "marked": marked, "depth": depth, "kind": kind,
                    "pat": None if kind else _section_pat(text)})
    # "01 데이터베이스 / 01-1 …" (Do it! 시리즈): 장 표기가 없으면 두 자리 번호 줄이 장
    if not any(r["kind"] == "chapter" for r in out):
        pats = {r["pat"] for r in out}
        if _TWO_DIGIT in pats and _DASHED in pats:
            for r in out:
                if r["pat"] == _TWO_DIGIT:
                    r["kind"], r["pat"] = "chapter", None
    return out


MAX_ITEMS = 60


def _cap_items(chapters: list[dict]) -> list[dict]:
    for ch in chapters:
        for sec in ch["sections"]:
            if len(sec["items"]) > MAX_ITEMS:
                extra = len(sec["items"]) - MAX_ITEMS
                sec["items"] = sec["items"][:MAX_ITEMS] + [f"… 외 {extra}개 항목"]
    return chapters


def toc_tree(toc: str) -> list[dict]:
    """목차 → [{title, kind?, sections: [{title, items}]}]. kind="part"는 장 묶음 제목(펼침 없음)."""
    rows = _parse_lines(toc)
    if not rows:
        return []
    has_chapter = any(r["kind"] == "chapter" for r in rows)
    has_part = any(r["kind"] == "part" for r in rows)
    pats = sorted({r["pat"] for r in rows if r["pat"] is not None})

    if has_chapter:
        top = lambda r: r["kind"] == "chapter"          # noqa: E731
        part = lambda r: r["kind"] == "part"            # noqa: E731
        sec_pat = pats[0] if pats else None
    elif has_part:
        top = lambda r: r["kind"] == "part"             # noqa: E731
        part = lambda r: False                          # noqa: E731
        sec_pat = pats[0] if pats else None
    elif pats:                                          # 장 표기 없이 번호만: 가장 상위 번호 = 장
        top_pat = pats[0]
        top = lambda r: r["pat"] == top_pat             # noqa: E731
        part = lambda r: False                          # noqa: E731
        sec_pat = pats[1] if len(pats) > 1 else None
    elif any(r["marked"] for r in rows) and not all(r["marked"] for r in rows):
        top = lambda r: not r["marked"]                 # noqa: E731
        part = lambda r: False                          # noqa: E731
        sec_pat = None
    else:                                               # 구조 없는 목록
        return _cap_items([{"title": "", "kind": "chapter", "sections": [{"title": "", "items": [r["text"] for r in rows]}]}])

    # 번호 없는 일반 줄: 번호 절이 있으면 항목, 없고 "__"·"- " 줄이 따로 있으면 절, 아니면 항목
    has_marked_plain = any(r["marked"] and not r["kind"] and r["pat"] is None for r in rows)
    plain_is_section = sec_pat is None and has_marked_plain
    # "__절 / ____항목"처럼 들여쓰기 깊이가 두 단계면 얕은 쪽이 절
    depths = sorted({r["depth"] for r in rows if r["marked"] and not r["kind"] and r["pat"] is None})
    plain_rows = any(not r["marked"] and not r["kind"] and r["pat"] is None for r in rows)
    sec_depth = depths[0] if (sec_pat is None and len(depths) >= 2 and not plain_rows) else None

    chapters: list[dict] = []
    for r in rows:
        text = r["text"]
        if part(r):
            chapters.append({"title": text, "kind": "part", "sections": []})
            continue
        if top(r):
            chapters.append({"title": text, "kind": "chapter", "sections": []})
            continue
        if not chapters or chapters[-1]["kind"] == "part":
            chapters.append({"title": "", "kind": "chapter", "sections": []})
        ch = chapters[-1]
        is_section = (sec_pat is not None and r["pat"] == sec_pat) or (
            plain_is_section and not r["marked"] and r["pat"] is None and not text.startswith("[")
        ) or (sec_depth is not None and r["marked"] and r["pat"] is None and r["depth"] == sec_depth)
        if is_section:
            ch["sections"].append({"title": text, "items": []})
            continue
        if not ch["sections"]:
            ch["sections"].append({"title": "", "items": []})
        ch["sections"][-1]["items"].append(text)
    return _cap_items(chapters)


def toc_counts(tree: list[dict]) -> tuple[int, int]:
    """(장 수, 절 수) — 부(part) 제목은 세지 않음"""
    chs = [c for c in tree if c.get("kind") != "part" and (c["title"] or c["sections"])]
    return len(chs), sum(len([s for s in c["sections"] if s["title"]]) for c in chs)
