"""
LLM / Embedding 클라이언트 (모든 공급자를 OpenAI 호환 API로 호출)
- 공급자(Local · NVIDIA NIM · Groq): providers.py
- 역할별 모델 선택: model_config.py (개발자 페이지 > 관리, 없으면 .env 기본값)
"""

import logging
from contextvars import ContextVar
from functools import lru_cache

from langchain_openai import ChatOpenAI
from openai import AsyncOpenAI

import usage
from config import settings
from model_config import ModelRef, get_model
from providers import PROVIDERS, Provider

logger = logging.getLogger(__name__)

# ── 토큰 한도 설정 ────────────────────────────────────────────
# llama-nemotron-embed-1b-v2 의 최대 시퀀스 길이는 8,192 토큰.
# 한국어 음절 1자 ≈ 1 토큰 기준으로 안전 한도를 8,000자로 설정.
_MAX_EMBED_CHARS = 8_000


def _truncate(text: str, max_chars: int = _MAX_EMBED_CHARS) -> str:
    """토큰 한도 초과를 방지하기 위해 텍스트를 잘라냅니다.
    단어/문장 중간에 잘리지 않도록 마지막 공백 이전까지 유지합니다.
    """
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars]
    # 단어 중간에 자르지 않도록 마지막 공백 기준으로 재조정
    last_space = truncated.rfind(" ")
    if last_space > max_chars * 0.8:  # 공백이 80% 이후에 있으면 사용
        truncated = truncated[:last_space]
    logger.debug("텍스트 잘림: %d → %d자 (토큰 한도 초과 방지)", len(text), len(truncated))
    return truncated


# 실패했을 때 라이브러리가 곧바로 다시 보내는 횟수. 평가는 0 (429에 바로 다시 보내면 챗봇과 나눠 쓰는 한도를 더 씀)
llm_retries: ContextVar[int] = ContextVar("llm_retries", default=1)

# 역할별 (temperature, max_tokens)
_LLM_PARAMS = {"answer": (0.3, 2048), "analyzer": (0.0, 512), "classifier": (0.3, 2048)}


def get_llm(role: str = "answer") -> ChatOpenAI:
    """역할에 지정된 공급자·모델의 LLM 클라이언트.

    role: "answer"(답변 작성기) · "analyzer"(질문 분석기) · "classifier"(난이도·카테고리·동의어 분류)
    """
    ref = get_model(role)
    return _build_llm(ref.provider, ref.model, *_LLM_PARAMS[role], llm_retries.get())


@lru_cache(maxsize=32)
def _build_llm(provider_id: str, model: str, temperature: float, max_tokens: int, max_retries: int) -> ChatOpenAI:
    provider = _provider(provider_id)
    extra = {}
    if provider_id == "nvidia":   # 다른 공급자는 모르는 필드를 거부하므로 NIM에만 보냄
        extra["extra_body"] = {"chat_template_kwargs": {"enable_thinking": settings.LLM_ENABLE_THINKING}}
    return ChatOpenAI(
        model=model,
        api_key=provider.api_key,
        base_url=provider.base_url,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=45,
        max_retries=max_retries,
        stream_usage=True,        # 스트리밍 응답에서도 토큰 사용량을 받음
        **extra,
    )


def _provider(provider_id: str) -> Provider:
    provider = PROVIDERS[provider_id]
    if not provider.ready:
        raise RuntimeError(f"{provider.label} 공급자를 쓸 수 없습니다: .env에 {provider.key_name}가 없습니다.")
    return provider


@lru_cache(maxsize=8)
def _embed_client(provider_id: str) -> AsyncOpenAI:
    provider = _provider(provider_id)
    # openai 기본 대기는 10분 → 엔드포인트가 응답하지 않으면 챗봇이 멈춘 것처럼 보이므로 짧게
    return AsyncOpenAI(api_key=provider.api_key, base_url=provider.base_url,
                       timeout=provider.embed_timeout, max_retries=0)


async def embed_texts(ref: ModelRef, texts: list[str], input_type: str, timeout: float | None = None) -> list[list[float]]:
    """지정한 모델로 여러 텍스트를 임베딩 (차원 검사 없음 — 벤치마크는 차원이 다른 모델도 비교)."""
    client = _embed_client(ref.provider)
    if timeout:
        client = client.with_options(timeout=timeout)
    response = await client.embeddings.create(
        model=ref.model,
        input=[_truncate(t) for t in texts],
        encoding_format="float",
        extra_body={"input_type": input_type},
    )
    return [d.embedding for d in sorted(response.data, key=lambda d: d.index)]


async def get_embeddings(text: str, input_type: str = "passage") -> list[float]:
    """서비스에 지정된 임베딩 모델로 벡터 생성.

    Args:
        text: 임베딩할 텍스트 (_MAX_EMBED_CHARS 자에서 자름)
        input_type: "passage" (도서 저장용) | "query" (검색 쿼리용)
    """
    usage.record_embedding()
    vector = (await embed_texts(get_model("embedding"), [text], input_type))[0]
    if len(vector) != settings.EMBEDDING_DIM:
        raise RuntimeError(f"임베딩 차원 불일치: 모델={len(vector)}, DB={settings.EMBEDDING_DIM}")
    return vector
