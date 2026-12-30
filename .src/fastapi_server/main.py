import os
from contextlib import asynccontextmanager

import hmac
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from config import settings
from limiter import limiter

# LangSmith 트레이싱 환경변수 설정 (import 전에 적용)
os.environ.setdefault("LANGCHAIN_API_KEY", settings.LANGCHAIN_API_KEY)
os.environ.setdefault("LANGCHAIN_TRACING_V2", str(settings.LANGCHAIN_TRACING_V2).lower())
os.environ.setdefault("LANGCHAIN_PROJECT", settings.LANGCHAIN_PROJECT)

from routers import chat, embed, models  # noqa: E402


def _verify_embedding_dim() -> None:
    """DB의 book_embeddings 컬럼 차원이 config.EMBEDDING_DIM과 일치하는지 검증합니다.

    불일치 시 임베딩 저장·검색이 모두 실패하므로 서버 시작 단계에서 조기에 감지합니다.
    book_embeddings 테이블이 비어 있으면 검증을 건너뜁니다.
    """
    import logging
    from db import get_conn

    logger = logging.getLogger(__name__)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT vector_dims(embedding) FROM book_embeddings LIMIT 1;"
                )
                row = cur.fetchone()
                if row is None:
                    logger.info("book_embeddings 테이블이 비어 있어 차원 검증을 건너뜁니다.")
                    return
                actual_dim = row[0]
                expected_dim = settings.EMBEDDING_DIM
                if actual_dim != expected_dim:
                    raise RuntimeError(
                        f"임베딩 차원 불일치: DB={actual_dim}, config={expected_dim}. "
                        "마이그레이션 또는 EMBEDDING_DIM 설정을 확인하세요."
                    )
                logger.info("임베딩 차원 검증 완료: %d차원", actual_dim)
    except RuntimeError:
        raise
    except Exception as exc:
        logger.warning("임베딩 차원 검증 중 오류 (무시됨): %s", exc)


def _verify_categories() -> None:
    """DB categories 테이블과 constants.CATEGORIES가 같은지 확인합니다 (다르면 경고만).

    카테고리는 Django(DB)와 FastAPI(분석기 프롬프트·자동 분류)가 따로 들고 있으므로,
    한쪽만 바뀌면 자동 분류 결과가 DB에 저장되지 않는 문제가 조용히 생깁니다.
    """
    from constants import CATEGORIES
    from db import get_conn

    logger = logging.getLogger(__name__)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT name FROM categories;")
                db_names = {row[0] for row in cur.fetchall()}
    except Exception as exc:
        logger.warning("카테고리 검증 중 오류 (무시됨): %s", exc)
        return
    if not db_names:
        logger.info("categories 테이블이 비어 있어 카테고리 검증을 건너뜁니다.")
        return
    code_names = set(CATEGORIES)
    if db_names != code_names:
        logger.warning(
            "카테고리 불일치 — DB에만 있음: %s / constants.py에만 있음: %s",
            sorted(db_names - code_names), sorted(code_names - db_names),
        )
    else:
        logger.info("카테고리 검증 완료: %d개", len(db_names))


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 서버 시작 시 커넥션 풀 초기화 (첫 요청 지연 제거)
    from db import get_pool
    get_pool()
    # 임베딩 차원이 DB와 config 간 일치하는지 검증
    _verify_embedding_dim()
    # 카테고리 목록이 DB와 constants.py 간 일치하는지 확인 (경고만)
    _verify_categories()
    yield
    # 서버 종료 시 커넥션 풀 해제
    from db import close_pool
    close_pool()


app = FastAPI(
    title="READ:ME Model Server",
    description="LangChain 기반 도서 추천 AI 서버",
    version="1.0.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

_PUBLIC_PATHS = {"/health"}


@app.middleware("http")
async def require_internal_token(request: Request, call_next):
    """Django 외의 호출을 차단합니다 (X-Internal-Token 헤더 검증).

    /embed/book 은 book_embeddings 를 덮어쓰고 /chat/* 는 LLM 비용을 발생시키므로,
    포트가 외부에 노출돼도 토큰 없이는 호출할 수 없게 합니다.
    INTERNAL_API_TOKEN 이 비어 있으면 로컬 개발 편의를 위해 검사를 건너뜁니다.
    """
    token = settings.INTERNAL_API_TOKEN
    if token and request.url.path not in _PUBLIC_PATHS:
        given = request.headers.get("x-internal-token", "")
        if not hmac.compare_digest(given, token):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


if not settings.INTERNAL_API_TOKEN:
    logging.getLogger(__name__).warning(
        "INTERNAL_API_TOKEN 미설정 — 모델 서버 API가 인증 없이 열려 있습니다 (로컬 개발 전용)."
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

app.include_router(chat.router, prefix="/chat", tags=["chat"])
app.include_router(embed.router, prefix="/embed", tags=["embed"])
app.include_router(models.router, prefix="/models", tags=["models"])


@app.get("/health")
def health():
    return {"status": "ok"}
