"""챗봇 API — Django(chat/services.py)만 호출합니다 (main.py의 내부 토큰 검사 대상).

POST /chat/respond        : 질문 → 응답 블록 봉투(일괄 응답, docs/chatbot-design.md §4-4 B안)
POST /chat/respond/stream : 같은 응답을 진행 단계·첫 문단부터 스트리밍 (개발자 페이지에서 켰을 때)
"""

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from openai import RateLimitError
from pydantic import BaseModel, Field, ValidationError, field_validator

from chains.respond import ChatResult, respond
from config import settings
from limiter import limiter
from schemas.analysis import PendingClarify

logger = logging.getLogger(__name__)

router = APIRouter()

_RATE_LIMIT_MSG = "AI 서버가 잠시 바쁩니다. 잠시 후 다시 시도해주세요."


class HistoryItem(BaseModel):
    role: str
    content: str = Field(max_length=4000)


class RespondRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[HistoryItem] = Field(default_factory=list, max_length=20)
    exclude_book_list_ids: list[int] = Field(default_factory=list, max_length=30)

    pending: PendingClarify | None = None       # 직전 응답이 되묻기였을 때만

    @field_validator("pending", mode="before")
    @classmethod
    def _pending(cls, v):
        """저장된 값이 깨져 있어도 대화가 계속되게 422 대신 없는 것으로 처리."""
        try:
            return PendingClarify.model_validate(v) if v else None
        except ValidationError:
            logger.warning("되묻기 정보(pending)를 읽을 수 없어 무시")
            return None

    @field_validator("history")
    @classmethod
    def _roles(cls, v):
        return [h for h in v if h.role in ("user", "assistant")]


class RecItem(BaseModel):
    book_list_id: int
    score: float
    rank: int


class RespondResponse(BaseModel):
    envelope: dict
    question_type: str
    format: str
    summary: str
    recommendations: list[RecItem]
    meta: dict


def _payload(result: ChatResult) -> RespondResponse:
    env = result.envelope
    return RespondResponse(
        envelope=env,
        question_type=env["intent"],
        format=env["format"],
        summary=result.summary,
        recommendations=result.recommendations,
        meta=result.meta,
    )


@router.post("/respond", response_model=RespondResponse)
@limiter.limit(settings.CHAT_RATE_LIMIT)
async def chat_respond(request: Request, req: RespondRequest):
    try:
        result = await respond(req.message, [h.model_dump() for h in req.history], req.exclude_book_list_ids,
                               pending=req.pending)
    except RateLimitError:
        logger.warning("LLM 공급자 429 Rate Limit")
        raise HTTPException(status_code=429, detail=_RATE_LIMIT_MSG)
    return _payload(result)


@router.post("/respond/stream")
@limiter.limit(settings.CHAT_RATE_LIMIT)
async def chat_respond_stream(request: Request, req: RespondRequest):
    """/respond와 같은 응답을 한 줄에 JSON 하나씩(NDJSON) 흘려보냄.

    stage(진행 단계) · text(첫 문단, 지금까지의 전체) → 마지막에 final(= /respond 응답) 또는 error(status) 한 번.
    """
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def run():
        try:
            result = await respond(req.message, [h.model_dump() for h in req.history],
                                   req.exclude_book_list_ids, emit=queue.put_nowait, pending=req.pending)
            queue.put_nowait({"type": "final", "data": _payload(result).model_dump()})
        except RateLimitError:
            logger.warning("LLM 공급자 429 Rate Limit")
            queue.put_nowait({"type": "error", "status": 429})
        except Exception:
            logger.exception("챗봇 스트리밍 응답 실패")
            queue.put_nowait({"type": "error", "status": 500})
        finally:
            queue.put_nowait(None)

    async def lines():
        task = asyncio.create_task(run())
        try:
            while (event := await queue.get()) is not None:
                yield json.dumps(event, ensure_ascii=False) + "\n"
        finally:
            task.cancel()   # 연결이 끊기면 LLM 호출도 중단

    return StreamingResponse(lines(), media_type="application/x-ndjson")
