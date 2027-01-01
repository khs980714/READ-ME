"""모델 목록 · 상태 점검 · 벤치마크 실행 API — Django 개발자 페이지(devtools)만 호출합니다.

GET  /models/catalog : 공급자별 모델 목록 + 역할별 현재 모델
POST /models/check   : 모델마다 짧은 요청을 보내 동작 확인
POST /models/embed   : 지정한 모델로 임베딩 (저장하지 않음)
POST /models/flow    : 질문 1개를 챗봇 전체 과정에 넣고 거친 노드별 결과를 반환
PUT  /models/local   : 로컬 모델 서버를 지금 선택에 맞춤 (Local을 고르면 올리고, 아니면 내림)
POST /models/rank    : 벡터 순위에 서비스와 같은 순위 규칙을 적용
POST /models/run     : 지정한 모델로 분석기·분류기·답변 작성기를 1회 실행
"""

import asyncio
import contextlib
import time
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from chains import classify
from chains.concepts import keyword_groups
from chains.keywords import normalize_question
from chains.query_analyzer import ANALYZER_PROMPT_ID, analyze_with_raw
from chains.ranking import rerank
from chains.respond import respond
from chains.trace import Trace, error_text
from config import settings
from db import fetch_book_context
from llm import embed_texts, get_llm, llm_retries
from model_config import ROLES, ModelRef, clear_cache, get_model, override
from providers import PROVIDERS, describe_error, embedding_space, list_models
from schemas.analysis import parse_pending

router = APIRouter()

Role = Literal[ROLES]
ProviderId = Literal[tuple(PROVIDERS)]
CHECK_TIMEOUT = 45.0
LOCAL_CHECK_TIMEOUT = 240.0     # 꺼져 있던 로컬 모델은 올리는 데 1~2분 걸림


class Target(BaseModel):
    role: Role
    provider: ProviderId
    model: str = Field(min_length=1, max_length=200)

    @property
    def ref(self) -> ModelRef:
        return ModelRef(self.provider, self.model)

    @property
    def probe_key(self) -> tuple[str, ModelRef]:
        return ("embedding" if self.role == "embedding" else "llm", self.ref)


class CheckRequest(BaseModel):
    targets: list[Target] = Field(default_factory=list, max_length=20)   # 비우면 지금 쓰는 모델 전부


class EmbedRequest(BaseModel):
    provider: ProviderId
    model: str = Field(min_length=1, max_length=200)
    texts: list[str] = Field(min_length=1, max_length=16)
    input_type: Literal["query", "passage"]
    normalize: bool = False     # 질문을 서비스와 같은 함수로 다듬은 뒤 임베딩


class RunRequest(Target):
    role: Literal["answer", "analyzer", "classifier"]
    input: str = Field(min_length=1, max_length=8000)
    retry: bool = True          # False면 실패했을 때 곧바로 다시 보내지 않음 (평가는 Django가 기다렸다가 보냄)


class FlowModel(BaseModel):
    provider: ProviderId
    model: str = Field(min_length=1, max_length=200)


class FlowRequest(BaseModel):
    input: str = Field(min_length=1, max_length=4000)
    models: dict[Literal["analyzer", "answer", "embedding"], FlowModel]      # 빠진 역할은 현재 설정을 씀
    pending: dict | None = None     # 직전 응답이 되묻기였을 때 그 응답의 pending


class RankRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    vector: list[tuple[int, float]] = Field(max_length=5000)      # (book_list_id, 유사도) 높은 순


def _current() -> dict[str, dict]:
    out = {}
    for role in ROLES:
        ref = get_model(role)
        out[role] = {"provider": ref.provider, "model": ref.model}
        if role == "embedding":
            out[role]["space"] = embedding_space(*ref)
    return out


@router.get("/catalog")
async def catalog():
    clear_cache()   # 설정을 바꾼 직후 화면에 옛 값이 보이지 않게
    providers = await asyncio.gather(*(list_models(p) for p in PROVIDERS))
    return {"providers": providers, "current": _current(), "prompt_version": ANALYZER_PROMPT_ID}


async def _probe(kind: str, ref: ModelRef) -> dict:
    t0 = time.perf_counter()
    code = message = ""
    limit = LOCAL_CHECK_TIMEOUT if ref.provider == "local" else CHECK_TIMEOUT
    try:
        async with asyncio.timeout(limit):
            if kind == "embedding":
                vector = (await embed_texts(ref, ["상태 확인"], "query", timeout=limit))[0]
                if len(vector) != settings.EMBEDDING_DIM:
                    raise RuntimeError(f"임베딩 차원 불일치: 모델={len(vector)}, DB={settings.EMBEDDING_DIM}")
            else:
                with override("answer", ref):
                    llm = get_llm("answer")
                await llm.bind(max_tokens=16).ainvoke([HumanMessage(content="'네'라고만 답하세요.")])
    except Exception as exc:
        code, message = describe_error(exc)
    return {"ok": not code, "error_code": code, "error_message": message,
            "latency_ms": round((time.perf_counter() - t0) * 1000)}


@router.post("/check")
async def check(req: CheckRequest):
    """같은 모델을 여러 역할에 쓰면 한 번만 호출하고 결과를 나눠 씀."""
    clear_cache()
    targets = req.targets or [Target(role=r, **get_model(r)._asdict()) for r in ROLES]
    keys = list(dict.fromkeys(t.probe_key for t in targets))
    results = dict(zip(keys, await asyncio.gather(*(_probe(*k) for k in keys))))
    return {"results": [{**t.model_dump(), **results[t.probe_key]} for t in targets]}


class LocalSyncRequest(BaseModel):
    force: bool = False     # False면 벤치마크가 쓰는 중인 모델은 그대로 둠


@router.put("/local")
async def sync_local(req: LocalSyncRequest):
    clear_cache()
    ref = get_model("embedding")    # 로컬 서버는 임베딩만 제공
    model = ref.model if ref.provider == "local" else None
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.put(f"{settings.LOCAL_MODEL_URL.rstrip('/')}/models/selected",
                                    json={"model": model, "force": req.force})
            resp.raise_for_status()
    except Exception as exc:
        raise _bench_error(exc) from exc
    return {"model": model, **resp.json()}


def _bench_error(exc: Exception) -> HTTPException:
    code, message = describe_error(exc)
    return HTTPException(502, {"code": code, "message": message})


@router.post("/embed")
async def embed(req: EmbedRequest):
    t0 = time.perf_counter()
    texts = [normalize_question(t) for t in req.texts] if req.normalize else req.texts
    try:
        vectors = await embed_texts(ModelRef(req.provider, req.model), texts, req.input_type, timeout=240)
    except Exception as exc:
        raise _bench_error(exc) from exc
    return {"vectors": vectors, "latency_ms": round((time.perf_counter() - t0) * 1000)}


@router.post("/run")
async def run(req: RunRequest):
    """실제 서비스와 같은 프롬프트로 실행. 지정한 역할만 모델을 바꾸고 나머지는 현재 설정을 씀."""
    if not req.retry:
        llm_retries.set(0)      # 요청마다 컨텍스트가 따로라 다른 요청에는 영향 없음
    t0 = time.perf_counter()
    try:
        with override(req.role, req.ref):
            if req.role == "analyzer":
                a, raw = await analyze_with_raw(normalize_question(req.input), [])
                output = {"intent": a.intent, "keywords": a.keywords, "analysis": a.model_dump(), "raw": raw,
                          "prompt_version": ANALYZER_PROMPT_ID}
            elif req.role == "classifier":
                title, _, description = req.input.partition("\n")
                output = {"difficulty": await classify.classify_difficulty(title, description, [])}
            else:
                result = await respond(req.input, [], [])
                output = {"summary": result.summary, "format": result.envelope["format"],
                          "fallback": bool(result.meta.get("fallback"))}
    except Exception as exc:
        raise _bench_error(exc) from exc
    return {"output": output, "latency_ms": round((time.perf_counter() - t0) * 1000)}


@router.post("/flow")
async def flow(req: FlowRequest):
    """실제 챗봇과 같은 respond()를 실행. 노드가 실패해도 그때까지의 기록을 함께 돌려줌."""
    trace, result, error = Trace(), None, ""
    t0 = time.perf_counter()
    with contextlib.ExitStack() as stack:
        for role, m in req.models.items():
            stack.enter_context(override(role, ModelRef(m.provider, m.model)))
        try:
            result = await respond(req.input, [], [], trace=trace, pending=parse_pending(req.pending))
        except Exception as exc:
            error = error_text(exc)
    return {
        "nodes": trace.nodes, "error": error, "latency_ms": round((time.perf_counter() - t0) * 1000),
        "intent": result.envelope["intent"] if result else "", "format": result.envelope["format"] if result else "",
        "summary": result.summary if result else "",
        "pending": result.envelope.get("pending") if result else None,
    }


@router.post("/rank")
async def rank(req: RankRequest):
    """벡터 순위에 서비스와 같은 순위 규칙을 적용 (벤치마크의 '규칙 적용' 결과용)."""
    ids = [i for i, _ in req.vector]
    books = await fetch_book_context(ids, desc_len=0)
    return {"ranked": [i for i, _ in rerank(ids, books, keyword_groups(req.question, req.keywords))]}
