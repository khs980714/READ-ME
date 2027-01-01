"""Django 설정.

환경 변수는 모두 여기서 읽습니다 (목록: 루트 .env.example, CLAUDE.md 환경 변수 표).
구역: 보안·호스트 → 앱·미들웨어 → DB → 정적·미디어 파일 → 캐시 → JWT → 챗봇 → Discord → 외부 서비스
"""

import logging
import os
import socket
import urllib.parse as urlparse
import warnings
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_list(name: str, default: str = "") -> list[str]:
    """쉼표로 구분한 환경 변수 → 공백 제거한 목록 (빈 항목 제외)."""
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


# ── 보안 · 호스트 ─────────────────────────────────────────────
_django_secret_env = os.getenv("DJANGO_SECRET_KEY", "")
if not _django_secret_env:
    warnings.warn(
        "DJANGO_SECRET_KEY 환경변수가 설정되지 않았습니다. "
        "개발용 기본값으로 폴백합니다. 프로덕션 환경에서는 반드시 설정하세요.",
        stacklevel=2,
    )
SECRET_KEY = _django_secret_env or "dev-insecure-key-change-in-production"
DEBUG = os.getenv("DJANGO_DEBUG", "True") == "True"

ALLOWED_HOSTS = _env_list("ALLOWED_HOSTS", "localhost,127.0.0.1")

# Cloudflare Tunnel 등 리버스 프록시 뒤에서 실행 시 필요
# (프록시가 TLS를 종단하고 내부로는 HTTP로 전달하므로, 이 설정이 없으면
#  Django가 요청을 비보안(HTTP)으로 인식해 HTTPS Origin 기반 CSRF 검사가 실패한다)
CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS")
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

# Docker 내부 IP 자동 허용 (헬스체크 등)
try:
    _container_ip = socket.gethostbyname(socket.gethostname())
    if _container_ip not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_container_ip)
except socket.gaierror as exc:
    logging.getLogger(__name__).debug("컨테이너 IP 조회 실패 (무시됨): %s", exc)

# ── 앱 · 미들웨어 · 템플릿 ─────────────────────────────────────
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",   # 사용량 화면 숫자 천 단위 구분(intcomma)
    # 프로젝트 앱
    "books.apps.BooksConfig",
    "chat.apps.ChatConfig",
    "data_pipeline.apps.DataPipelineConfig",
    "accounts.apps.AccountsConfig",
    "devtools.apps.DevtoolsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.JWTAuthMiddleware",  # JWT 쿠키 → request.user (세션 인증 후)
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "accounts.context_processors.jwt_settings",
                "accounts.context_processors.discord_account",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# ── Database (PostgreSQL) ─────────────────────────────────────
DATABASE_URL = os.getenv("DATABASE_URL", "")

if DATABASE_URL:
    url = urlparse.urlparse(DATABASE_URL)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": url.path.lstrip("/"),
            "USER": url.username,
            "PASSWORD": url.password,
            "HOST": url.hostname,
            "PORT": url.port or 5432,
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

LOGIN_URL = "/accounts/login/"
# 브라우저를 닫으면 Django 세션(관리자 페이지 /admin/ 로그인 등)도 만료
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

# ── Password validation ───────────────────────────────────────
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ── Internationalisation ──────────────────────────────────────
LANGUAGE_CODE = "ko-kr"
TIME_ZONE = "Asia/Seoul"
USE_I18N = True
USE_TZ = True

# ── Static files ──────────────────────────────────────────────
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# ── Media / Storage ───────────────────────────────────────────
# 로컬: FileSystemStorage (Docker 볼륨)
# 배포: R2_BUCKET_NAME 환경변수 설정 시 Cloudflare R2 (S3 호환) 사용
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

_R2_BUCKET = os.getenv("R2_BUCKET_NAME", "")

STORAGES = {
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
}

if _R2_BUCKET:
    _r2_custom_domain = os.getenv("R2_CUSTOM_DOMAIN", "")
    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3boto3.S3Boto3Storage",
        "OPTIONS": {
            "bucket_name": _R2_BUCKET,
            "endpoint_url": os.getenv("R2_ENDPOINT_URL", ""),
            "access_key": os.getenv("R2_ACCESS_KEY_ID", ""),
            "secret_key": os.getenv("R2_SECRET_ACCESS_KEY", ""),
            "custom_domain": _r2_custom_domain or None,
            "default_acl": "public-read",
            "file_overwrite": False,
        },
    }
    if _r2_custom_domain:
        MEDIA_URL = f"https://{_r2_custom_domain}/"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ── Cache ──────────────────────────────────────────────────────
_REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": _REDIS_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "IGNORE_EXCEPTIONS": True,   # Redis 장애 시 캐시 miss로 처리 (서비스 유지)
        },
        "KEY_PREFIX": "readme",
    }
}

# ── JWT ───────────────────────────────────────────────────────
_jwt_secret_env = os.getenv("JWT_SECRET_KEY", "")
if not _jwt_secret_env:
    warnings.warn(
        "JWT_SECRET_KEY 환경변수가 설정되지 않았습니다. "
        "DJANGO_SECRET_KEY를 fallback으로 사용합니다. "
        "프로덕션 환경에서는 별도의 JWT_SECRET_KEY를 반드시 설정하세요.",
        stacklevel=2,
    )
JWT_SECRET_KEY = _jwt_secret_env or SECRET_KEY
# Access token: 요청마다 검증, 짧게 유지
JWT_ACCESS_TOKEN_LIFETIME = timedelta(minutes=_env_int("JWT_ACCESS_TOKEN_LIFETIME_MINUTES", 60))
# Refresh token: Access token 만료 시 재발급용, 길게 유지
JWT_REFRESH_TOKEN_LIFETIME = timedelta(days=_env_int("JWT_REFRESH_TOKEN_LIFETIME_DAYS", 7))
# 유휴 타임아웃(분): JS 측에서 이 시간 동안 활동 없으면 자동 로그아웃
JWT_IDLE_TIMEOUT_MINUTES = _env_int("JWT_IDLE_TIMEOUT_MINUTES", 30)

# ── AI 챗봇 채팅 보존 정책 ─────────────────────────────────────
# docs/accounts-chat.md §4 참고
CHAT_MAX_SESSIONS = _env_int("CHAT_MAX_SESSIONS", 5)          # 소유자당 최대 세션 수
CHAT_ANON_TTL = timedelta(hours=24)                                    # 비로그인: 마지막 대화 후 24시간
CHAT_USER_TTL = timedelta(days=183)                                    # 로그인: 마지막 대화 후 약 6개월
CHAT_MESSAGE_MAX_LENGTH = 2000                                         # 메시지 1건 최대 글자 수
CHAT_ANON_COOKIE = "readme_anon"                                       # 비로그인 익명 키 쿠키
# 챗봇 사용량 제한 — LLM 비용·남용 방지. 소유자(계정/익명 키)와 IP 각각에 적용
# (익명 쿠키를 지워 가며 우회하는 경우를 IP 한도로 막음, IP 한도는 소유자 한도의 3배)
CHAT_RATE_PER_MINUTE = _env_int("CHAT_RATE_PER_MINUTE", 10)
CHAT_RATE_PER_DAY = _env_int("CHAT_RATE_PER_DAY", 200)

# ── Discord OAuth2 (일반 사용자 로그인) ─────────────────────────
# https://discord.com/developers/applications → OAuth2 에서 발급.
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
# 로그인 후 돌아올 주소. 쉼표로 여러 개 지정 가능 → 접속한 주소(host:port)와 같은 항목을 사용,
# 맞는 항목이 없으면 첫 번째 항목. 각 주소는 Discord 앱의 Redirects 목록에도 똑같이 등록해야 합니다.
#   예) DISCORD_REDIRECT_URI=http://localhost:8000/accounts/discord/callback/,http://192.168.0.161:8000/accounts/discord/callback/
DISCORD_REDIRECT_URIS = _env_list("DISCORD_REDIRECT_URI", "http://localhost:8000/accounts/discord/callback/")
# 관리자 로그인(/accounts/login/)을 할 수 있는 Discord username (쉼표 구분, 대소문자 무시).
# 이 Discord 계정으로 로그인한 상태에서 관리자 계정 로그인까지 해야 관리자 권한이 생깁니다.
ADMIN_DISCORD_USERNAMES = {name.lower() for name in _env_list("ADMIN_DISCORD_USERNAMES")}

# ── External services ─────────────────────────────────────────
MODEL_SERVER_URL = os.getenv("MODEL_SERVER_URL", "http://localhost:8001")
# 도서 정보 수집 대상 사이트 도메인 (search./product. 하위 도메인 사용). 비우면 수집 기능 비활성
BOOK_SCRAP_DOMAIN = os.getenv("BOOK_SCRAP_DOMAIN", "")
# Django → FastAPI 내부 호출 인증 토큰 (FastAPI와 같은 값). config/model_server.py 참고
INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN", "")
# 로컬 임베딩 서버 (개발자 페이지 > 서버 상태에서 확인)
LOCAL_MODEL_URL = os.getenv("LOCAL_MODEL_URL", "http://local_models:8002").rstrip("/")
# 모델 이상·복구 알림을 보낼 Discord 웹훅 주소. 비우면 알림을 보내지 않고 로그만 남김
DISCORD_ALERT_WEBHOOK_URL = os.getenv("DISCORD_ALERT_WEBHOOK_URL", "")
EVAL_CALL_INTERVAL_SEC = float(os.getenv("EVAL_CALL_INTERVAL_SEC", "2"))    # 모델 평가의 호출 사이 간격(초)
CHAT_MODEL_TIMEOUT = float(os.getenv("CHAT_MODEL_TIMEOUT", "60"))      # 챗봇 응답 대기 상한(초)

