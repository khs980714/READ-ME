"""도서 난이도·카테고리 자동 분류 체인 (Django 도서 등록·데이터 관리 파이프라인이 호출).

프롬프트: prompts/classify/difficulty.md, prompts/classify/category.md
"""

from langchain_core.messages import HumanMessage
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from chains.llm_json import load_prompt_file, render_prompt
from constants import CATEGORIES, LEVELS
from llm import get_llm

# LLM이 난이도를 알아듣지 못했을 때 기본값
DEFAULT_DIFFICULTY = "중급"
# LLM이 유효한 카테고리를 하나도 못 고르면 쓰는 값
DEFAULT_CATEGORY = "IT 교양"

_DIFFICULTY_PROMPT = render_prompt(load_prompt_file("classify/difficulty.md").rstrip("\n"), {
    "level_count": str(len(LEVELS)),
    "levels": ", ".join(LEVELS),
    "levels_slash": "/".join(LEVELS),
})
_CATEGORY_PROMPT = render_prompt(load_prompt_file("classify/category.md").rstrip("\n"), {
    "categories": "\n".join(f"- {c}" for c in CATEGORIES),
})


def _is_rate_limit(exc: BaseException) -> bool:
    msg = str(exc)
    return "429" in msg or "Too Many Requests" in msg or "RateLimitError" in type(exc).__name__


_retry_on_rate_limit = retry(
    retry=retry_if_exception(_is_rate_limit),
    wait=wait_exponential(multiplier=2, min=4, max=60),
    stop=stop_after_attempt(5),
    reraise=True,
)


@_retry_on_rate_limit
async def _call_llm(prompt: str) -> str:
    """Rate-limit 재시도 포함 LLM 단일 호출. 응답 텍스트를 반환."""
    response = await get_llm().ainvoke([HumanMessage(content=prompt)])
    return response.content.strip()


def difficulty_prompt(title: str, description: str, reviews: list[str]) -> str:
    reviews_text = "\n".join(f"- {r}" for r in reviews[:10]) if reviews else "리뷰 없음"
    return render_prompt(_DIFFICULTY_PROMPT, {
        "title": title, "description": description[:500], "reviews": reviews_text,
    })


def category_prompt(title: str, description: str) -> str:
    return render_prompt(_CATEGORY_PROMPT, {"title": title, "description": description[:500]})


def parse_difficulty(raw: str) -> str:
    """LLM 응답에서 처음 맞는 난이도(낮은 순으로 확인)를 고름. 없으면 DEFAULT_DIFFICULTY."""
    return next((v for v in LEVELS if v in raw), DEFAULT_DIFFICULTY)


def parse_categories(raw: str) -> list[str]:
    """쉼표(또는 、)로 나눈 응답 중 유효한 카테고리만. 하나도 없으면 [DEFAULT_CATEGORY]."""
    result = [
        name
        for token in raw.replace("、", ",").split(",")
        if (name := token.strip()) in CATEGORIES
    ]
    return result or [DEFAULT_CATEGORY]


async def classify_difficulty(title: str, description: str, reviews: list[str]) -> str:
    return parse_difficulty(await _call_llm(difficulty_prompt(title, description, reviews)))


async def classify_category(title: str, description: str) -> list[str]:
    return parse_categories(await _call_llm(category_prompt(title, description)))
