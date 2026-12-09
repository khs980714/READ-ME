"""도서 코드(D-001 등) 정규화·파싱·표시."""

import re


def normalize_book_code(code: str) -> str:
    """도서 코드 정규화. 숫자만 입력되면 'D-nnn' 형식으로 변환합니다.

    이미 접두사(D-, 하이픈 등)가 포함되어 있으면 그대로 반환합니다.
    """
    code = code.strip()
    if code.isdigit():
        return f"D-{code}"
    return code


def parse_book_codes(raw: str) -> list[str]:
    """쉼표로 구분된 도서 코드 문자열을 정규화된 코드 목록으로 변환합니다.

    각 항목의 앞뒤 공백을 제거하고 normalize_book_code를 적용하며,
    중복 코드는 입력 순서를 유지한 채 제거합니다.
    """
    codes = [normalize_book_code(c) for c in raw.split(",") if c.strip()]
    return list(dict.fromkeys(codes))


def code_label(codes: list[str]) -> str:
    """["D-021", "D-022", "D-023"] → "D-021~D-023" (연속이 아니면 "D-021 외 2권")."""
    if not codes:
        return ""
    if len(codes) == 1:
        return codes[0]
    nums = []
    for c in codes:
        m = re.match(r"^([A-Z]+)-(\d+)$", c)
        nums.append((m.group(1), int(m.group(2))) if m else None)
    if all(nums) and len({p for p, _ in nums}) == 1 and nums[-1][1] - nums[0][1] == len(nums) - 1:
        return f"{codes[0]}~{codes[-1]}"
    return f"{codes[0]} 외 {len(codes) - 1}권"


# ── 여러 코드 검색 (도서 목록 검색창 · 챗봇 "도서 목록에서 더 보기") ──
_CODE_RE = re.compile(r"^([A-Za-z]{1,4})-(\d+)$")
_RANGE_MAX = 200   # "D-001~D-999" 같은 과도한 범위 방지


def _split_code(code: str) -> tuple[str, int, int] | None:
    """"D-021" → ("D", 21, 3) — (접두사, 번호, 자릿수)."""
    m = _CODE_RE.match(normalize_book_code(code))
    return (m.group(1).upper(), int(m.group(2)), len(m.group(2))) if m else None


def parse_code_query(raw: str) -> list[str] | None:
    """검색어가 여러 도서 코드("D-021~D-023, D-090", "331, 332")면 펼친 코드 목록, 아니면 None.

    쉼표나 ~가 있고 모든 항목이 도서 코드 형식일 때만 코드 검색으로 봅니다
    (한 개짜리 "D-021"은 기존처럼 일반 검색).
    """
    if "," not in raw and "~" not in raw:
        return None
    out: list[str] = []
    for token in (t.strip() for t in raw.split(",")):
        if not token:
            continue
        start, _, end = (p.strip() for p in token.partition("~"))
        a = _split_code(start)
        if a is None:
            return None
        if not end:
            out.append(f"{a[0]}-{a[1]:0{a[2]}d}")
            continue
        b = _split_code(end)
        if b is None or b[0] != a[0] or not 0 <= b[1] - a[1] < _RANGE_MAX:
            return None
        out.extend(f"{a[0]}-{n:0{a[2]}d}" for n in range(a[1], b[1] + 1))
    return list(dict.fromkeys(out)) or None


def compact_codes(codes: list[str]) -> list[str]:
    """연속 번호는 범위로: ["D-021", "D-022", "D-023", "D-090"] → ["D-021~D-023", "D-090"] (입력 순서 유지)."""
    out: list[str] = []
    run: list[tuple[str, tuple[str, int, int]]] = []

    def flush():
        if run:
            out.append(run[0][0] if len(run) == 1 else f"{run[0][0]}~{run[-1][0]}")
            run.clear()

    for c in codes:
        p = _split_code(c)
        if p and run and run[-1][1][0] == p[0] and run[-1][1][1] + 1 == p[1]:
            run.append((c, p))
            continue
        flush()
        if p:
            run.append((c, p))
        else:
            out.append(c)
    flush()
    return out
