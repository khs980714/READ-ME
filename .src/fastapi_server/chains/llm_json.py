"""LLM JSON 응답 호출·파싱 공통."""

import json
import re
from collections.abc import Callable
from pathlib import Path

from langchain_core.messages import BaseMessage

import usage
from llm import get_llm

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_VERSION_RE = re.compile(r"<!--\s*prompt_version:\s*([\w.-]+)\s*-->")


def load_prompt_file(rel: str) -> str:
    return (PROMPTS_DIR / rel).read_text(encoding="utf-8")


_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")


def render_prompt(template: str, values: dict[str, str]) -> str:
    """{{이름}} 자리표시자를 values로 채움. 없는 이름은 그대로 둠 (다음 단계에서 채울 수 있도록).

    한 번의 치환으로 끝나므로, 넣은 값(사용자 질문 등) 안의 {{...}}는 다시 치환되지 않습니다.
    """
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), template)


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


_TEXT_BLOCK_RE = re.compile(r'"type"\s*:\s*"text"\s*,\s*"content"\s*:\s*"((?:[^"\\]|\\.)*)')


def partial_text(raw: str) -> str:
    """아직 다 오지 않은 블록 JSON에서 첫 text 블록의 내용만 꺼냄 (없거나 이스케이프가 잘렸으면 "")."""
    m = _TEXT_BLOCK_RE.search(raw)
    if not m:
        return ""
    try:
        return json.loads(f'"{m.group(1)}"', strict=False)
    except ValueError:
        return ""


async def _stream(llm, messages: list[BaseMessage], on_text: Callable[[str], None]):
    """스트리밍으로 받으면서 첫 문단이 길어질 때마다 on_text(지금까지의 전체 문단). 합친 응답을 반환."""
    full, sent = None, ""
    async for chunk in llm.astream(messages):
        full = chunk if full is None else full + chunk
        text = partial_text(full.content) if isinstance(full.content, str) else ""
        if len(text) > len(sent):
            sent = text
            on_text(text)
    if full is None:
        raise ValueError("빈 응답")
    return full


async def invoke_json(role: str, messages: list[BaseMessage], on_text: Callable[[str], None] | None = None) -> dict:
    llm = get_llm(role).bind(response_format={"type": "json_object"})
    resp = await (_stream(llm, messages, on_text) if on_text else llm.ainvoke(messages))
    usage.record(resp)
    return parse_json_object(resp.content if isinstance(resp.content, str) else str(resp.content))
