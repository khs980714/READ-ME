"""AI 챗봇 채팅 저장 비즈니스 로직 (로그인·비로그인 공통).

소유자(Owner)는 로그인 사용자 또는 비로그인 익명 키(쿠키 readme_anon) 중 하나입니다.
보존 정책 — workspace/chat-server-storage-db-design.md 5-5절:
  - 소유자당 세션 최대 settings.CHAT_MAX_SESSIONS 개 (초과 시 새 세션 생성 차단)
  - 마지막 대화 후 비로그인 CHAT_ANON_TTL, 로그인 CHAT_USER_TTL 지나면 삭제
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .models import ChatMessage, ChatSession

# 프로토타입: LLM 연동 전까지 고정 응답 (feature/AI-Search 브랜치에서 FastAPI 연동 예정)
PROTOTYPE_REPLY = "안녕하세요."
TITLE_MAX = 30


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
    messages = list(session.messages.order_by("created_at", "id").only("role", "content", "created_at"))
    return session, messages


# ── 생성·전송 ─────────────────────────────────────────────────

def _lock_owner(owner: Owner) -> None:
    """같은 소유자의 동시 세션 생성을 직렬화 (트랜잭션 종료 시 자동 해제)."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [owner.lock_key])


@transaction.atomic
def _get_or_create_session(owner: Owner, session_id: uuid.UUID, first_text: str) -> ChatSession:
    _lock_owner(owner)

    existing = ChatSession.objects.select_for_update().filter(pk=session_id).first()
    if existing is not None:
        owned = (existing.user_id == getattr(owner.user, "pk", None)
                 and existing.anon_key == owner.anon_key)
        if not owned or existing.last_active_at < owner.cutoff:
            raise SessionNotFound
        return existing

    purge_expired(owner)
    if _live_sessions(owner).count() >= settings.CHAT_MAX_SESSIONS:
        raise SessionLimitExceeded
    return ChatSession.objects.create(id=session_id, title=make_title(first_text), **owner.filter)


def send_message(owner: Owner, session_id: uuid.UUID, text: str) -> tuple[ChatSession, ChatMessage]:
    """사용자 메시지를 저장하고 응답을 생성·저장합니다. 세션이 없으면 새로 만듭니다."""
    session = _get_or_create_session(owner, session_id, text)
    ChatMessage.objects.create(session=session, role=ChatMessage.Role.USER, content=text)
    reply = ChatMessage.objects.create(session=session, role=ChatMessage.Role.ASSISTANT, content=PROTOTYPE_REPLY)
    session.touch()
    return session, reply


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
