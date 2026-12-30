from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # NVIDIA NIM
    NVIDIA_API_KEY: str = ""
    NVIDIA_NIM_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    # 답변(작성기) 모델. openai/gpt-oss-120b(2026-09 EOL) 후속.
    NVIDIA_LLM_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    # 질문 분석기 모델. 비우면 NVIDIA_LLM_MODEL을 그대로 사용.
    NVIDIA_ANALYZER_MODEL: str = ""
    # Nemotron 3.5 계열은 기본으로 추론(thinking) 토큰을 먼저 출력해 지연이 수십 초로 늘어남 → 기본 끔
    LLM_ENABLE_THINKING: bool = False
    # llama-nemotron-embed-1b-v2(2026-08 EOL) 후속. 2048차원으로 DB 컬럼과 동일.
    NVIDIA_EMBEDDING_MODEL: str = "nvidia/nemotron-3.5-embed-1b"

    # 다른 공급자 (개발자 페이지 > 관리에서 역할별로 선택). 키가 비면 목록에 이유를 표시
    GROQ_API_KEY: str = ""
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    # 로컬 임베딩 서버 (docker-compose local_models, .src/local_models)
    LOCAL_MODEL_URL: str = "http://local_models:8002"

    # Supabase PostgreSQL (pgvector)
    DATABASE_URL: str = ""

    # LangSmith
    LANGCHAIN_API_KEY: str = ""
    LANGCHAIN_TRACING_V2: bool = True
    LANGCHAIN_PROJECT: str = "read-me"

    # 추천 임계값 (질문 유형별) — nvidia/nemotron-3.5-embed-1b 기준 (2026-12-07 재측정)
    # 무관한 질문("요리 레시피 책")의 최고 점수가 약 0.32 → 그 바로 위로 설정.
    # 경계 근처 후보의 적합성은 작성기 LLM이 판단 (맞지 않으면 notice로 안내).
    # specific_search: 특정 기술·키워드 → 정밀 검색
    RECOMMENDATION_THRESHOLD_SPECIFIC_SEARCH: float = 0.34
    # goal_oriented: 진로·목적 기반 → 다양한 카테고리 도서 필요
    RECOMMENDATION_THRESHOLD_GOAL_ORIENTED: float = 0.28
    # career_certification: 자격증·포트폴리오
    RECOMMENDATION_THRESHOLD_CAREER_CERTIFICATION: float = 0.36
    # level_based: difficulty 필터 후 보완
    RECOMMENDATION_THRESHOLD_LEVEL_BASED: float = 0.32
    RECOMMENDATION_MAX: int = 10

    # 임베딩 차원 (nvidia/llama-nemotron-embed-1b-v2 = 2048, EOL된 llama-3.2-nv-embedqa-1b-v2 후속 모델)
    # DB 컬럼(book_embeddings.embedding)과 반드시 일치해야 합니다.
    # 변경 시 새 마이그레이션으로 컬럼 차원도 함께 변경하세요.
    EMBEDDING_DIM: int = 2048

    # Django → FastAPI 내부 호출 인증 토큰 (X-Internal-Token 헤더).
    # 비어 있으면 인증을 건너뜀(로컬 개발 전용) — 배포 환경에서는 반드시 설정.
    INTERNAL_API_TOKEN: str = ""

    # 챗봇 레이트 리밋 (소유자 키 기준, Django가 X-Owner-Key로 전달)
    CHAT_RATE_LIMIT: str = "20/minute"

    # CORS
    ALLOWED_ORIGINS: list[str] = ["http://localhost:8000", "http://django_server:8000"]

    class Config:
        env_file = "../.env"
        extra = "ignore"


settings = Settings()
