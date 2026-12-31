"""AI 챗봇 채팅 저장 비즈니스 로직 (로그인·비로그인 공통).

응답 블록 보강은 envelope.py, 사용량 제한은 limits.py.

소유자(Owner)는 로그인 사용자 또는 비로그인 익명 키(쿠키 readme_anon) 중 하나입니다.
보존 정책 — docs/accounts-chat.md §4:
  - 소유자당 세션 최대 settings.CHAT_MAX_SESSIONS 개 (초과 시 새 세션 생성 차단)
  - 마지막 대화 후 비로그인 CHAT_ANON_TTL, 로그인 CHAT_USER_TTL 지나면 삭제
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

import httpx
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from books.models import Book
from books.services import book_cards_payload
from config import model_server

from .envelope import collect_book_ids, enrich_envelope  # noqa: F401  (기존 import 경로 유지)
from .limits import RateLimited, check_rate_limit  # noqa: F401
from . import query_stats, usage
from .models import ChatMessage, ChatRecommendation, ChatSession

logger = logging.getLogger(__name__)

TITLE_MAX = 30
HISTORY_MESSAGES = 6          # FastAPI에 넘길 직전 대화 수 (user+assistant)
SUPPORTED_SCHEMA = "rf-1"


class ModelServerError(Exception):
    """FastAPI 모델 서버 호출 실패 (연결·시간 초과·5xx)."""


class ModelServerBusy(ModelServerError):
    """모델 서버·LLM 공급자 레이트 리밋 (429)."""


class SessionLimitExceeded(Exception):
    """소유자의 세션 수가 한도에 도달해 새 세션을 만들 수 없음."""


class SessionNotFound(Exception):
    """세션이 없거나, 만료됐거나, 다른 소유자의 세션."""


@dataclass(frozen=True)
class Owner:
    user: object | None = None
    anon_key: uuid.UUID | None = None

    @property
    def is_anonymous(self) -> bool:
        return self.user is None

    @property
    def filter(self) -> dict:
        if self.user is not None:
            return {"user": self.user}
        return {"anon_key": self.anon_key}

    @property
    def cutoff(self) -> datetime:
        """이 시각 이전에 마지막 대화가 있었던 세션은 만료."""
        ttl = settings.CHAT_ANON_TTL if self.is_anonymous else settings.CHAT_USER_TTL
        return timezone.now() - ttl

    @property
    def lock_key(self) -> str:
        return f"chat:user:{self.user.pk}" if self.user is not None else f"chat:anon:{self.anon_key}"

    @property
    def hashed_key(self) -> str:
        """외부(FastAPI 레이트 리밋 키)에 넘기는 소유자 식별자 — 사용자 id·쿠키 값을 그대로 노출하지 않음."""
        return hashlib.sha256(f"{settings.SECRET_KEY}:{self.lock_key}".encode()).hexdigest()[:32]


def _live_sessions(owner: Owner):
    return ChatSession.objects.filter(**owner.filter, last_active_at__gte=owner.cutoff)


def make_title(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= TITLE_MAX else text[:TITLE_MAX] + "…"


# ── 조회 ──────────────────────────────────────────────────────

def list_sessions(owner: Owner):
    """소유자의 세션 목록 (마지막 대화 최신순). 만료 세션은 먼저 삭제합니다."""
    if owner.anon_key is None and owner.user is None:
        return ChatSession.objects.none()
    purge_expired(owner)
    return _live_sessions(owner).only("id", "title", "last_active_at").order_by("-last_active_at")


def get_session_with_messages(owner: Owner, session_id: uuid.UUID) -> tuple[ChatSession, list[ChatMessage]]:
    session = _live_sessions(owner).filter(pk=session_id).first()
    if session is None:
        raise SessionNotFound
    messages = list(session.messages.order_by("created_at", "id").only("role", "content", "blocks", "created_at"))
    return session, messages


def message_json(m: ChatMessage, books: dict[int, dict] | None = None) -> dict:
    """프런트 전달 형식. assistant 메시지는 블록에 도서 정보를 채워 함께 보냄."""
    data = {"role": m.role, "content": m.content}
    if m.role == ChatMessage.Role.ASSISTANT and isinstance(m.blocks, dict):
        data["envelope"] = enrich_envelope(m.blocks, books)
    return data


def messages_json(messages: list[ChatMessage]) -> list[dict]:
    """여러 메시지의 도서 정보를 한 번에 조회해 직렬화 (N+1 방지)."""
    ids: set[int] = set()
    for m in messages:
        if isinstance(m.blocks, dict):
            ids.update(collect_book_ids(m.blocks.get("blocks", [])))
    books = book_cards_payload(ids)
    return [message_json(m, books) for m in messages]


# ── 생성·전송 ─────────────────────────────────────────────────

def _lock_owner(owner: Owner) -> None:
    """같은 소유자의 동시 세션 생성을 직렬화 (트랜잭션 종료 시 자동 해제)."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [owner.lock_key])


@transaction.atomic
def _get_or_create_session(owner: Owner, session_id: uuid.UUID, first_text: str) -> tuple[ChatSession, bool]:
    _lock_owner(owner)

    existing = ChatSession.objects.select_for_update().filter(pk=session_id).first()
    if existing is not None:
        owned = (existing.user_id == getattr(owner.user, "pk", None)
                 and existing.anon_key == owner.anon_key)
        if not owned or existing.last_active_at < owner.cutoff:
            raise SessionNotFound
        return existing, False

    purge_expired(owner)
    if _live_sessions(owner).count() >= settings.CHAT_MAX_SESSIONS:
        raise SessionLimitExceeded
    return ChatSession.objects.create(id=session_id, title=make_title(first_text), **owner.filter), True


def send_message(owner: Owner, session_id: uuid.UUID, text: str, client_ip: str = "") -> tuple[ChatSession, dict]:
    """사용자 메시지에 대한 AI 응답을 생성·저장합니다. 세션이 없으면 새로 만듭니다.

    순서: 사용량 확인 → 세션 확보 → FastAPI 호출 → (성공 시에만) 질문·응답·추천 저장.
    응답 생성에 실패하면 아무것도 저장하지 않고, 이번 요청으로 만든 빈 세션은 지웁니다
    (프런트는 실패 시 입력창에 원문을 되돌려 재전송하게 함).
    """
    check_rate_limit(owner, client_ip)
    session, created = _get_or_create_session(owner, session_id, text)
    try:
        reply = _finish(owner, session, text, _call_model_server(owner, session, text))
    except Exception:
        if created:
            session.delete()
        raise
    return session, reply


def stream_message(owner: Owner, session_id: uuid.UUID, text: str, client_ip: str = "") -> Iterator[dict]:
    """send_message의 스트리밍판. 사용량·세션 확인은 바로 하고(예외 발생), 응답은 이벤트를 차례로 내는 이터레이터로 반환.

    이벤트: stage · text (FastAPI가 보낸 그대로) → done {session, reply}. 생성에 실패하면 이터레이터가 예외를 냄.
    """
    check_rate_limit(owner, client_ip)
    session, created = _get_or_create_session(owner, session_id, text)

    def events():
        saved = False
        try:
            for event in _stream_model_server(owner, session, text):
                if event["type"] == "final":
                    reply = _finish(owner, session, text, event["data"])
                    saved = True
                    yield {"type": "done", "session": session, "reply": reply}
                    return
                yield event
            raise ModelServerError("응답이 끝나기 전에 연결이 끊김")
        finally:
            if created and not saved:   # 실패했거나 사용자가 중간에 나감
                session.delete()

    return events()


def _finish(owner: Owner, session: ChatSession, text: str, data: dict) -> dict:
    """질문·응답·추천 저장 + 사용량·통계 기록 → 프런트에 보낼 응답 메시지."""
    reply = _save_reply(session, text, data, data.get("envelope") or {})
    usage.record(owner.user, data.get("meta"))
    query_stats.record(data.get("meta"), data.get("recommendations"), owner.user)   # 채팅을 지워도 남는 통계
    return message_json(reply)


def _save_reply(session: ChatSession, text: str, data: dict, envelope: dict) -> ChatMessage:
    with transaction.atomic():
        ChatMessage.objects.create(session=session, role=ChatMessage.Role.USER, content=text)
        reply = ChatMessage.objects.create(
            session=session,
            role=ChatMessage.Role.ASSISTANT,
            content=(data.get("summary") or "")[:4000],
            question_type=_valid_question_type(data.get("question_type", "")),
            blocks=envelope if isinstance(envelope, dict) else None,
        )
        _save_recommendations(reply, data.get("recommendations") or [])
        session.touch()
    return reply


def _valid_question_type(value: str) -> str:
    return value if value in ChatMessage.QuestionType.values else ""


def _history(session: ChatSession) -> list[dict]:
    recent = list(
        session.messages.order_by("-created_at", "-id").values("role", "content")[:HISTORY_MESSAGES]
    )
    return [{"role": m["role"], "content": m["content"][:1000]} for m in reversed(recent)]


def _last_reply(session: ChatSession) -> ChatMessage | None:
    return session.messages.filter(role=ChatMessage.Role.ASSISTANT).order_by("-created_at", "-id").first()


def _recommended_ids(last: ChatMessage | None) -> list[int]:
    """직전 응답에서 추천한 책 — "그거 말고 다른 거"일 때 FastAPI가 제외합니다."""
    if last is None:
        return []
    return list(
        ChatRecommendation.objects.filter(message=last).order_by("rank").values_list("book__book_list_id", flat=True)[:30]
    )


def _pending(last: ChatMessage | None) -> dict | None:
    """직전 응답이 되묻기였으면 그때 남긴 값. 직전 것만 보므로 다른 질문을 하면 자연히 버려짐."""
    pending = last.blocks.get("pending") if last and isinstance(last.blocks, dict) else None
    return pending if isinstance(pending, dict) else None


def _model_payload(session: ChatSession, text: str) -> dict:
    # 직전 대화는 클라이언트가 아니라 DB에서 읽음 → 조작된 "assistant" 발화를 끼워 넣을 수 없음
    last = _last_reply(session)
    return {
        "message": text,
        "history": _history(session),
        "exclude_book_list_ids": _recommended_ids(last),
        "pending": _pending(last),
    }


def _stream_model_server(owner: Owner, session: ChatSession, text: str) -> Iterator[dict]:
    """/chat/respond/stream 의 NDJSON 이벤트. 오류 이벤트·연결 실패는 예외로 바꿈."""
    try:
        with model_server.stream(
            "/chat/respond/stream", _model_payload(session, text),
            timeout=httpx.Timeout(settings.CHAT_MODEL_TIMEOUT, connect=5.0),
            owner_key=owner.hashed_key,
        ) as resp:
            if resp.status_code == 429:
                raise ModelServerBusy
            if resp.status_code != 200:
                logger.error("모델 서버 스트리밍 오류 %s", resp.status_code)
                raise ModelServerError
            for line in resp.iter_lines():
                event = json.loads(line)
                if event["type"] == "error":
                    raise ModelServerBusy if event.get("status") == 429 else ModelServerError
                yield event
    except (httpx.HTTPError, ValueError) as exc:
        logger.error("모델 서버 스트리밍 실패: %s", exc)
        raise ModelServerError from exc


def _call_model_server(owner: Owner, session: ChatSession, text: str) -> dict:
    try:
        resp = model_server.post(
            "/chat/respond", _model_payload(session, text),
            timeout=httpx.Timeout(settings.CHAT_MODEL_TIMEOUT, connect=5.0),
            owner_key=owner.hashed_key,
        )
    except httpx.HTTPError as exc:
        logger.error("모델 서버 연결 실패: %s", exc)
        raise ModelServerError from exc
    if resp.status_code == 429:
        raise ModelServerBusy
    if resp.status_code != 200:
        logger.error("모델 서버 오류 %s: %s", resp.status_code, resp.text[:300])
        raise ModelServerError
    try:
        data = resp.json()
    except ValueError as exc:
        raise ModelServerError from exc
    if not isinstance(data, dict) or not isinstance(data.get("envelope"), dict):
        raise ModelServerError
    return data


def _save_recommendations(message: ChatMessage, recs: list[dict]) -> None:
    ids = [r.get("book_list_id") for r in recs if isinstance(r.get("book_list_id"), int)]
    first_copy: dict[int, Book] = {}
    for b in Book.objects.filter(book_list_id__in=ids, is_active=True).order_by("book_code"):
        first_copy.setdefault(b.book_list_id, b)
    rows = []
    for r in recs:
        book = first_copy.get(r.get("book_list_id"))
        if book is None:
            continue
        rows.append(ChatRecommendation(
            message=message, book=book,
            similarity_score=float(r.get("score") or 0.0), rank=int(r.get("rank") or len(rows) + 1),
        ))
    ChatRecommendation.objects.bulk_create(rows, ignore_conflicts=True)


# ── 이름 변경 ─────────────────────────────────────────────────

RENAME_MAX = 50


class InvalidTitle(Exception):
    """빈 제목이거나 너무 긴 제목."""


def rename_session(owner: Owner, session_id: uuid.UUID, title: str) -> ChatSession:
    """세션 제목 변경. 마지막 대화 시각(목록 순서·보존 기한)은 바꾸지 않습니다."""
    title = " ".join((title or "").split())
    if not title or len(title) > RENAME_MAX:
        raise InvalidTitle
    session = _live_sessions(owner).filter(pk=session_id).first()
    if session is None:
        raise SessionNotFound
    ChatSession.objects.filter(pk=session.pk).update(title=title)
    session.title = title
    return session


# ── 삭제 ──────────────────────────────────────────────────────

def delete_session(owner: Owner, session_id: uuid.UUID) -> bool:
    deleted, _ = ChatSession.objects.filter(pk=session_id, **owner.filter).delete()
    return deleted > 0


def purge_expired(owner: Owner | None = None) -> int:
    """만료 세션 삭제 (메시지·추천은 CASCADE). owner가 없으면 전체 대상. 삭제된 세션 수 반환."""
    if owner is not None:
        qs = ChatSession.objects.filter(**owner.filter, last_active_at__lt=owner.cutoff)
        return qs.delete()[1].get("chat.ChatSession", 0)

    now = timezone.now()
    # 소유자 없는 구 /chat/old 세션(user·anon_key 모두 NULL)은 분석용 기존 데이터라 자동 삭제 대상에서 제외
    anon = ChatSession.objects.filter(anon_key__isnull=False, last_active_at__lt=now - settings.CHAT_ANON_TTL)
    users = ChatSession.objects.filter(user__isnull=False, last_active_at__lt=now - settings.CHAT_USER_TTL)
    return (anon.delete()[1].get("chat.ChatSession", 0)
            + users.delete()[1].get("chat.ChatSession", 0))
