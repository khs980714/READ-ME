"""역할별로 어떤 공급자·모델을 쓸지 정합니다.

우선순위: 벤치마크 임시 지정(override) → DB dev_settings (개발자 페이지 > 관리) → .env 기본값.
DB는 짧게 캐시하므로 화면에서 바꾸면 재시작 없이 TTL 안에 반영됩니다. 조회에 실패하면 직전 값(없으면 .env)을 씁니다.
"""

import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

from config import settings
from providers import PROVIDERS

logger = logging.getLogger(__name__)

# Django devtools.models.Role 과 같은 값
ROLES: tuple[str, ...] = ("answer", "analyzer", "classifier", "embedding")
CACHE_TTL = 10.0


class ModelRef(NamedTuple):
    provider: str
    model: str


_cache: dict[str, ModelRef] = {}
_cached_at: float | None = None
_override: ContextVar[dict[str, ModelRef]] = ContextVar("model_override", default={})


def default_model(role: str) -> ModelRef:
    if role == "embedding":
        return ModelRef("nvidia", settings.NVIDIA_EMBEDDING_MODEL)
    if role == "analyzer" and settings.NVIDIA_ANALYZER_MODEL:
        return ModelRef("nvidia", settings.NVIDIA_ANALYZER_MODEL)
    return ModelRef("nvidia", settings.NVIDIA_LLM_MODEL)


def _saved() -> dict[str, ModelRef]:
    global _cache, _cached_at
    now = time.monotonic()
    if _cached_at is not None and now - _cached_at < CACHE_TTL:
        return _cache
    _cached_at = now      # 실패해도 TTL 동안은 다시 조회하지 않음
    try:
        from db import fetch_dev_settings
        rows = fetch_dev_settings("model.")
    except Exception as exc:
        logger.warning("모델 설정 조회 실패 — 직전 값 또는 .env 기본값 사용: %s", exc)
        return _cache
    found = {}
    for key, value in rows.items():
        role = key.removeprefix("model.")
        if role in ROLES and isinstance(value, dict) and value.get("provider") in PROVIDERS and value.get("model"):
            found[role] = ModelRef(value["provider"], value["model"])
    _cache = found
    return _cache


def clear_cache() -> None:
    global _cached_at
    _cached_at = None


def get_model(role: str) -> ModelRef:
    return _override.get().get(role) or _saved().get(role) or default_model(role)


@contextmanager
def override(role: str, ref: ModelRef):
    """이 요청 안에서만 role의 모델을 바꿈 (벤치마크용 — 서비스 설정은 그대로)."""
    token = _override.set({**_override.get(), role: ref})
    try:
        yield
    finally:
        _override.reset(token)
