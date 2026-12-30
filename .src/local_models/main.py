"""로컬 임베딩 서버 — 공개 가중치(Hugging Face)를 CPU로 직접 돌려 OpenAI 호환 API로 제공합니다.

NVIDIA NIM 컨테이너는 NVIDIA GPU가 필수라 이 프로젝트의 노트북에서는 돌릴 수 없습니다.
대신 같은 모델의 공개 가중치를 sentence-transformers로 실행합니다 (workspace/embedding/nim-self-host.md).

  GET  /health          현재 올라온 모델·오류 (docker healthcheck)
  GET  /v1/models       쓸 수 있는 모델 목록 (CATALOG)
  PUT  /models/selected {"model": 이름 | null, "force": bool}
  POST /v1/embeddings   {"model", "input": str | [str], "input_type": "query" | "passage"}

- 모델은 처음 쓸 때 내려받아 볼륨에 저장하고, 메모리에는 하나만 둡니다.
- 개발자 페이지에서 Local 모델을 고르면 올리고 다른 공급자를 고르면 내립니다. 선택은 FastAPI가 PUT /models/selected로 전달합니다
  (저장할 때, 벤치마크가 끝날 때, 그리고 model_monitor가 20초마다 — 이 서버가 재시작돼도 다시 맞춰짐).
"""

import gc
import logging
import threading
import time
from dataclasses import dataclass

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

logger = logging.getLogger("uvicorn.error")

BATCH_SIZE = 8


@dataclass(frozen=True)
class LocalModel:
    query_prefix: str = ""
    passage_prefix: str = ""
    max_tokens: int = 1024


CATALOG: dict[str, LocalModel] = {
    "nvidia/Nemotron-3-Embed-1B-BF16": LocalModel("query: ", "passage: ", 2048),
    "Qwen/Qwen3-Embedding-0.6B": LocalModel(
        "Instruct: Given a question about IT books, retrieve book descriptions that answer it\nQuery: "),
    "BAAI/bge-m3": LocalModel(),
    "nlpai-lab/KURE-v1": LocalModel(),
}

DEFER_SECONDS = 120               # 선택하지 않은 모델이라도 이 시간 안에 쓰였으면(벤치마크 중) 자동으로 내리지 않음

_lock = threading.Lock()          # 로딩·추론을 한 번에 하나씩 (CPU를 나눠 쓰면 둘 다 느려짐)
_loaded: dict[str, object] = {}   # 최대 1개 (함께 올리면 메모리가 모자라 디스크 스왑으로 크게 느려짐)
_state: dict = {"loading": None, "error": None}
_selected: str | None = None      # 마지막으로 전달받은 선택 모델
_last_used = 0.0


def _unload() -> None:
    """_lock을 잡은 상태에서 호출."""
    for name in list(_loaded):
        del _loaded[name]         # 모델을 변수로 받지 않음: 참조가 남으면 메모리가 비워지지 않음
        gc.collect()
        logger.info("모델 내림: %s", name)


def _load(name: str):
    """_lock을 잡은 상태에서 호출. 이미 올라와 있으면 그대로, 아니면 다른 모델을 내리고 올림."""
    if name in _loaded:
        return _loaded[name]

    import torch
    from sentence_transformers import SentenceTransformer

    _unload()
    spec = CATALOG[name]
    _state.update(loading=name, error=None)
    t0 = time.perf_counter()
    try:
        # 기본값 bfloat16은 가속 명령이 없는 CPU에서 매우 느림 → float32
        model = SentenceTransformer(name, device="cpu", model_kwargs={"dtype": torch.float32})
        model.max_seq_length = spec.max_tokens
        model.eval()
    except Exception as exc:
        _state["error"] = f"{type(exc).__name__}: {exc}"[:500]
        raise
    finally:
        _state["loading"] = None
    logger.info("모델 준비: %s (%.1f초)", name, time.perf_counter() - t0)
    _loaded[name] = model
    return model


def _apply_selection() -> None:
    try:
        with _lock:     # 기다리는 동안 선택이 또 바뀌었으면 마지막 선택을 따름
            if _selected is None:
                _unload()
                _state["error"] = None
            else:
                _load(_selected)
    except Exception:
        logger.exception("모델 올리기 실패: %s", _selected)


def select(name: str | None, force: bool) -> str:
    """name만 올려 둠 (None이면 모두 내림). 시간이 걸리는 일은 뒤에서 하고 바로 반환.

    force=False는 주기적인 맞춤용: 올리는 중이거나 벤치마크가 다른 모델을 쓰는 중이면 건드리지 않음.
    """
    global _selected
    _selected = name
    if not _state["loading"] and list(_loaded) == ([name] if name else []):
        return "ready"
    if not force and (_state["loading"] or (_loaded and time.monotonic() - _last_used < DEFER_SECONDS)):
        return "deferred"
    threading.Thread(target=_apply_selection, daemon=True).start()
    return "switching"


def embed(name: str, texts: list[str], input_type: str) -> list[list[float]]:
    global _last_used
    spec = CATALOG[name]
    prefix = spec.query_prefix if input_type == "query" else spec.passage_prefix
    with _lock:
        model = _load(name)
        # prompt=""로 모델에 저장된 접두어가 또 붙지 않게 함 (접두어는 CATALOG 한 곳에서만 관리)
        vectors = model.encode([prefix + t for t in texts], prompt="", batch_size=BATCH_SIZE,
                               normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
        _last_used = time.monotonic()
    return vectors.tolist()


app = FastAPI(title="READ:ME Local Models")


class EmbeddingRequest(BaseModel):
    model: str
    input: str | list[str]
    input_type: str = Field(default="passage", pattern="^(query|passage)$")
    encoding_format: str = "float"


class SelectRequest(BaseModel):
    model: str | None
    force: bool = False


@app.get("/health")
def health():
    return {"status": "ok", "loaded": list(_loaded), "selected": _selected, **_state}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [
        {"id": name, "object": "model", "loaded": name in _loaded} for name in CATALOG
    ]}


@app.put("/models/selected")
def selected(req: SelectRequest):
    if req.model is not None and req.model not in CATALOG:
        raise HTTPException(404, f"로컬 서버에 없는 모델입니다: {req.model}")
    return {"status": select(req.model, req.force)}


@app.post("/v1/embeddings")
def embeddings(req: EmbeddingRequest):   # def → 스레드풀에서 실행 (이벤트 루프를 막지 않음)
    if req.model not in CATALOG:
        raise HTTPException(404, f"로컬 서버에 없는 모델입니다: {req.model}")
    texts = [req.input] if isinstance(req.input, str) else req.input
    if not texts or len(texts) > 64:
        raise HTTPException(422, "input은 1~64개여야 합니다.")
    if req.encoding_format != "float":
        raise HTTPException(422, "encoding_format은 float만 지원합니다.")
    try:
        vectors = embed(req.model, texts, req.input_type)
    except Exception as exc:
        logger.exception("임베딩 실패")
        raise HTTPException(503, f"{type(exc).__name__}: {exc}"[:500]) from exc
    return {
        "object": "list", "model": req.model,
        "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
        "usage": {"prompt_tokens": 0, "total_tokens": 0},
    }
