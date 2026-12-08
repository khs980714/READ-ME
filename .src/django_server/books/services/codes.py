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
