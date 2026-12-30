import json
import logging
import uuid

from django.conf import settings
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from devtools.conf import streaming_enabled

from . import services as chat_services

logger = logging.getLogger(__name__)


def chatbot_page(request):
    """AI 챗봇 페이지. 채팅은 서버(DB)에 저장되며 아래 챗봇 API로 읽고 씁니다.

    응답은 FastAPI 모델 서버가 만든 블록 봉투(docs/chatbot-design.md §3)를 chatbot.js가 렌더링합니다.
    """
    return render(request, "chat/chatbot.html", {
        "chat_max_sessions": settings.CHAT_MAX_SESSIONS,
        "chat_streaming": streaming_enabled(),
    })


# ── 챗봇 API (로그인·비로그인 공통) ─────────────────────────────
# 소유자: 로그인 사용자 또는 익명 키 쿠키(readme_anon). 보존 정책은 chat/services.py 참고.

def _anon_key_from_cookie(request):
    raw = request.COOKIES.get(settings.CHAT_ANON_COOKIE)
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def _resolve_owner(request, create_anon: bool = False) -> chat_services.Owner:
    if request.user.is_authenticated:
        return chat_services.Owner(user=request.user)
    key = _anon_key_from_cookie(request)
    if key is None and create_anon:
        key = uuid.uuid4()
    return chat_services.Owner(anon_key=key)


def _client_ip(request) -> str:
    """Cloudflare Tunnel 뒤에서는 CF-Connecting-IP, 아니면 REMOTE_ADDR (사용량 제한 전용)."""
    return (request.META.get("HTTP_CF_CONNECTING_IP") or request.META.get("REMOTE_ADDR") or "")[:64]


def _set_anon_cookie(response, owner: chat_services.Owner) -> None:
    """익명 키 쿠키 수명을 메시지 전송 시점부터 다시 24시간으로 (슬라이딩)."""
    if owner.is_anonymous and owner.anon_key:
        response.set_cookie(
            settings.CHAT_ANON_COOKIE,
            str(owner.anon_key),
            max_age=int(settings.CHAT_ANON_TTL.total_seconds()),
            httponly=True,
            samesite="Lax",
            secure=not settings.DEBUG,
            path="/",
        )


def _session_json(session) -> dict:
    return {"id": str(session.pk), "title": session.title, "last_active_at": session.last_active_at.isoformat()}


def _session_not_found() -> JsonResponse:
    return JsonResponse({"error": "not_found", "message": "채팅을 찾을 수 없습니다."}, status=404)


@require_GET
def api_sessions(request):
    owner = _resolve_owner(request)
    sessions = chat_services.list_sessions(owner)
    return JsonResponse({
        "sessions": [_session_json(s) for s in sessions],
        "limit": settings.CHAT_MAX_SESSIONS,
        "authenticated": request.user.is_authenticated,
    })


@require_http_methods(["GET", "PATCH", "DELETE"])
def api_session_detail(request, session_id):
    owner = _resolve_owner(request)
    if request.method == "DELETE":
        if not chat_services.delete_session(owner, session_id):
            return _session_not_found()
        return HttpResponse(status=204)
    if request.method == "PATCH":
        return _rename(request, owner, session_id)

    try:
        session, messages = chat_services.get_session_with_messages(owner, session_id)
    except chat_services.SessionNotFound:
        return _session_not_found()
    return JsonResponse({
        **_session_json(session),
        "messages": chat_services.messages_json(messages),
    })


def _rename(request, owner, session_id):
    try:
        title = json.loads(request.body).get("title")
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"error": "bad_request", "message": "잘못된 요청입니다."}, status=400)
    if not isinstance(title, str):
        title = ""
    try:
        session = chat_services.rename_session(owner, session_id, title)
    except chat_services.InvalidTitle:
        return JsonResponse({
            "error": "invalid_title",
            "message": f"채팅 이름은 1~{chat_services.RENAME_MAX}자로 입력해 주세요.",
        }, status=400)
    except chat_services.SessionNotFound:
        return _session_not_found()
    return JsonResponse(_session_json(session))


_BUSY = {"error": "busy", "message": "AI 서버가 잠시 바빠요. 잠시 후 다시 시도해 주세요."}
_MODEL_ERROR = {"error": "model_error", "message": "답변을 만들지 못했어요. 잠시 후 다시 시도해 주세요."}


def _sse(events):
    """stream_message 이벤트 → SSE. 이미 200으로 시작한 뒤의 실패는 error 이벤트로 알림."""
    def line(data: dict) -> str:
        return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
    try:
        for event in events:
            if event["type"] == "done":
                event = {**event, "session": _session_json(event["session"])}
            yield line(event)
    except chat_services.ModelServerBusy:
        yield line({"type": "error", **_BUSY})
    except Exception as exc:
        if not isinstance(exc, chat_services.ModelServerError):
            logger.exception("챗봇 스트리밍 응답 실패")
        yield line({"type": "error", **_MODEL_ERROR})


@require_POST
def api_send_message(request, session_id):
    try:
        text = (json.loads(request.body).get("message") or "").strip()
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"error": "bad_request", "message": "잘못된 요청입니다."}, status=400)
    if not text:
        return JsonResponse({"error": "empty", "message": "메시지를 입력해주세요."}, status=400)
    if len(text) > settings.CHAT_MESSAGE_MAX_LENGTH:
        return JsonResponse({
            "error": "too_long",
            "message": f"메시지는 {settings.CHAT_MESSAGE_MAX_LENGTH}자까지 보낼 수 있어요.",
        }, status=400)

    owner = _resolve_owner(request, create_anon=True)
    streaming = "text/event-stream" in request.headers.get("Accept", "") and streaming_enabled()
    try:
        if streaming:
            events = chat_services.stream_message(owner, session_id, text, client_ip=_client_ip(request))
            response = StreamingHttpResponse(_sse(events), content_type="text/event-stream")
            response["Cache-Control"] = "no-cache"
            response["X-Accel-Buffering"] = "no"
            _set_anon_cookie(response, owner)
            return response
        session, reply = chat_services.send_message(owner, session_id, text, client_ip=_client_ip(request))
    except chat_services.SessionLimitExceeded:
        return JsonResponse({
            "error": "session_limit",
            "limit": settings.CHAT_MAX_SESSIONS,
            "message": f"채팅은 최대 {settings.CHAT_MAX_SESSIONS}개까지 만들 수 있어요. 기존 채팅을 삭제해 주세요.",
        }, status=409)
    except chat_services.SessionNotFound:
        return _session_not_found()
    except chat_services.RateLimited as exc:
        message = ("오늘 사용할 수 있는 질문 수를 모두 썼어요. 내일 다시 이용해 주세요." if exc.daily
                   else "질문이 너무 빨라요. 잠시 후 다시 보내 주세요.")
        response = JsonResponse({"error": "rate_limited", "message": message}, status=429)
        response["Retry-After"] = str(exc.retry_after)
        return response
    except chat_services.ModelServerBusy:
        return JsonResponse(_BUSY, status=503)
    except chat_services.ModelServerError:
        return JsonResponse(_MODEL_ERROR, status=502)

    response = JsonResponse({"session": _session_json(session), "reply": reply})
    _set_anon_cookie(response, owner)
    return response
