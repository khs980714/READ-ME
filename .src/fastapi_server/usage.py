"""요청 한 건의 LLM 토큰 사용량 집계 (챗봇 사용량 화면용).

respond()가 start()로 집계용 dict를 열면, 그 요청 안에서 호출되는 LLM 응답(record)이 누적됩니다.
asyncio 작업은 ContextVar를 복사하지만 dict는 같은 객체를 가리키므로 gather한 하위 작업도 합산됩니다.
start() 없이(파이프라인 분류 등) 호출된 record는 무시합니다.
"""

from contextvars import ContextVar

_current: ContextVar[dict | None] = ContextVar("llm_usage", default=None)


def start() -> dict:
    usage = {"input_tokens": 0, "output_tokens": 0, "llm_calls": 0}
    _current.set(usage)
    return usage


def record_embedding() -> None:
    usage = _current.get()
    if usage is not None:
        usage["embed_calls"] = usage.get("embed_calls", 0) + 1


def record(message) -> None:
    usage = _current.get()
    if usage is None:
        return
    meta = getattr(message, "usage_metadata", None) or {}
    usage["llm_calls"] += 1
    usage["input_tokens"] += int(meta.get("input_tokens") or 0)
    usage["output_tokens"] += int(meta.get("output_tokens") or 0)
