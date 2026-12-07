"""LLM JSON 응답 호출·파싱 공통."""

import json
import re
from pathlib import Path

from langchain_core.messages import BaseMessage

from llm import get_llm

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_VERSION_RE = re.compile(r"<!--\s*prompt_version:\s*([\w.-]+)\s*-->")


def load_prompt_file(rel: str) -> str:
    return (PROMPTS_DIR / rel).read_text(encoding="utf-8")


def prompt_version(text: str) -> str:
    m = _VERSION_RE.search(text)
    return m.group(1) if m else ""


def parse_json_object(text: str) -> dict:
    """코드펜스·앞뒤 잡음을 제거하고 첫 JSON 객체를 파싱. 실패 시 ValueError."""
    text = _FENCE_RE.sub("", (text or "").strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("JSON 객체 없음")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("JSON 최상위가 객체가 아님")
    return data


async def invoke_json(role: str, messages: list[BaseMessage]) -> dict:
    llm = get_llm(role).bind(response_format={"type": "json_object"})
    resp = await llm.ainvoke(messages)
    return parse_json_object(resp.content if isinstance(resp.content, str) else str(resp.content))
