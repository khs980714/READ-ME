"""
Rate limiter 인스턴스 (slowapi)
main.py와 라우터에서 공유합니다.

모든 챗봇 요청은 Django를 거쳐 들어오므로 원격 IP는 항상 Django 컨테이너 하나입니다.
IP 기준으로 제한하면 전체 사용자가 한도 하나를 나눠 쓰게 되므로, 내부 토큰으로 인증된
요청은 Django가 넘겨준 소유자 키(X-Owner-Key)를 기준으로 제한합니다.
"""
import hmac

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

from config import settings


def is_internal_request(request: Request) -> bool:
    token = settings.INTERNAL_API_TOKEN
    if not token:
        return False
    return hmac.compare_digest(request.headers.get("x-internal-token", ""), token)


def rate_limit_key(request: Request) -> str:
    owner = request.headers.get("x-owner-key", "")
    if owner and is_internal_request(request):
        return f"owner:{owner[:64]}"
    return f"ip:{get_remote_address(request)}"


limiter = Limiter(key_func=rate_limit_key)
