"""챗봇 API — Django(chat/services.py)만 호출합니다 (main.py의 내부 토큰 검사 대상).

POST /chat/respond : 질문 → 응답 블록 봉투(일괄 응답, workspace/1207_chatbot.md §4-4 B안)
"""

import logging

from fastapi import APIRouter, HTTPException, Request
from openai import RateLimitError
from pydantic import BaseModel, Field, field_validator

from chains.respond import respond
from config import settings
from limiter import limiter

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


@router.post("/respond", response_model=RespondResponse)
@limiter.limit(settings.CHAT_RATE_LIMIT)
async def chat_respond(request: Request, req: RespondRequest):
    try:
        result = await respond(req.message, [h.model_dump() for h in req.history], req.exclude_book_list_ids)
    except RateLimitError:
        logger.warning("NVIDIA NIM 429 Rate Limit")
        raise HTTPException(status_code=429, detail=_RATE_LIMIT_MSG)
    env = result.envelope
    return RespondResponse(
        envelope=env,
        question_type=env["intent"],
        format=env["format"],
        summary=result.summary,
        recommendations=result.recommendations,
        meta=result.meta,
    )
