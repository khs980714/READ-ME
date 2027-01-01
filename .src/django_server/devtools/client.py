"""FastAPI /models/* 호출. 실패는 모두 ModelApiError(code, message)로 바꿉니다."""

import logging

import httpx
from django.conf import settings

from config import model_server


logger = logging.getLogger(__name__)


class ModelApiError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def _call(method: str, path: str, payload: dict | None, timeout: float) -> dict:
    try:
        resp = httpx.request(method, f"{settings.MODEL_SERVER_URL}/models/{path}", json=payload,
                             headers=model_server.headers(), timeout=httpx.Timeout(timeout, connect=5.0))
    except httpx.TimeoutException as exc:
        raise ModelApiError("TIMEOUT", "모델 서버(FastAPI) 응답 시간 초과") from exc
    except httpx.HTTPError as exc:
        raise ModelApiError("CONNECTION", f"모델 서버(FastAPI)에 연결할 수 없습니다: {exc}"[:500]) from exc
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code != 200:
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, dict):
            raise ModelApiError(str(detail.get("code", ""))[:60], str(detail.get("message", ""))[:500])
        raise ModelApiError(f"HTTP {resp.status_code}", str(detail or "모델 서버 오류")[:500])
    return data


def catalog() -> dict:
    return _call("GET", "catalog", None, 20)


def check(targets: list[dict] | None = None) -> list[dict]:
    return _call("POST", "check", {"targets": targets or []}, 270)["results"]


_sync_failed = False


def sync_local(force: bool = False) -> bool:
    """로컬 모델 서버를 지금 선택에 맞춤 (Local 임베딩을 골랐으면 올리고, 아니면 내림). 실패해도 다음 주기에 다시 시도.

    True면 FastAPI와 로컬 모델 서버가 모두 응답한 것 (monitor_models가 서버 준비 여부로 씀).
    """
    global _sync_failed
    try:
        _call("PUT", "local", {"force": force}, 15)
        _sync_failed = False
        return True
    except ModelApiError as exc:
        if not _sync_failed:        # 서버가 꺼져 있는 동안 같은 로그가 쌓이지 않게 처음 한 번만
            logger.warning("로컬 모델 맞추기 실패: %s", exc)
        _sync_failed = True
        return False


def embed(provider: str, model: str, texts: list[str], input_type: str, normalize: bool = False) -> tuple[list[list[float]], int]:
    """normalize: 질문을 서비스와 같은 함수로 다듬은 뒤 임베딩 (모델 평가)."""
    data = _call("POST", "embed", {"provider": provider, "model": model, "texts": texts, "input_type": input_type,
                                   "normalize": normalize}, 260)
    return data["vectors"], data["latency_ms"]


def flow(text: str, models: dict[str, dict], pending: dict | None = None) -> dict:
    """질문 1개를 챗봇 전체 과정에 넣은 결과 {nodes, error, latency_ms, intent, format, summary, pending}.

    pending: 직전 응답이 되묻기였을 때 그 응답의 pending (이번 입력을 그 답으로 이어 감).
    """
    return _call("POST", "flow", {"input": text, "models": models, "pending": pending}, 200)


def rank(question: str, keywords: list[str], vector: list[tuple[int, float]]) -> list[int]:
    """벡터 순위에 서비스의 순위 규칙을 적용한 book_list_id 순서."""
    return _call("POST", "rank", {"question": question, "keywords": keywords, "vector": vector}, 30)["ranked"]


def run(role: str, provider: str, model: str, text: str, retry: bool = True) -> tuple[dict, int]:
    """retry=False: 실패했을 때 FastAPI가 곧바로 다시 보내지 않음 (평가는 기다렸다가 다시 보냄)."""
    data = _call("POST", "run", {"role": role, "provider": provider, "model": model, "input": text, "retry": retry}, 150)
    return data["output"], data["latency_ms"]
