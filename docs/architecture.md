# READ:ME 시스템 아키텍처

> 최종 업데이트: 2026-12-08
> Mermaid 다이어그램은 GitHub · Notion · VSCode(Mermaid Preview 확장)에서 렌더링됩니다.
> 관련 문서: [api.md](api.md) · [chain.md](chain.md) · [schema.md](schema.md) · [erd.md](erd.md) · [chatbot-design.md](chatbot-design.md) · [accounts-chat.md](accounts-chat.md)

---

## 1. 컨테이너 (docker-compose.yml)

| 서비스 | 포트 (호스트) | 역할 |
|---|---|---|
| **backend** (Django + gunicorn) | `8000` | 웹 UI, 챗봇 API, 도서 관리, 데이터 파이프라인 화면·작업, Discord 로그인. 시작 시 migrate·collectstatic |
| **fastapi_server** | `127.0.0.1:8001` | 챗봇 응답 체인(분석기·검색·작성기), 임베딩, 난이도·카테고리 분류. Django만 호출 (`X-Internal-Token`) |
| **db** (PostgreSQL 16 + pgvector) | `5432` | 도서·임베딩(2048차원, HNSW)·계정·채팅 |
| **redis** | `6379` | Django 캐시, 챗봇 사용량 제한 카운터 |
| **chat_purge** | — | 1시간마다 `purge_inactive_chats` (만료 채팅 삭제) |
| **local_models** | `127.0.0.1:8002` | 로컬 임베딩 서버 (CPU, `.src/local_models`). 공개 가중치를 OpenAI 호환 API로 제공. 임베딩으로 Local을 고른 동안만 모델을 메모리에 올림. 모델 파일은 `hf_cache` 볼륨 |
| **model_monitor** | — | 사용 중인 모델 자동 점검 → 이상·복구 시 Discord 알림 (`monitor_models --loop`). 모델 서버가 켜지는 동안(최대 3분)은 점검을 미루고, 이상이 있으면 5분마다 다시 점검 |

backend·fastapi_server·db·redis는 헬스체크가 있습니다 (`docker compose ps`).

```mermaid
graph LR
    Browser["브라우저"]
    subgraph docker["Docker Compose"]
        Django["backend (Django) :8000"]
        FastAPI["fastapi_server :8001"]
        DB["PostgreSQL 16 + pgvector"]
        Redis["Redis"]
        Purge["chat_purge"]
        Local["local_models :8002"]
        Monitor["model_monitor"]
    end
    NVIDIA["NVIDIA NIM · Groq (LLM·임베딩)"]
    Scrap["외부 도서 사이트 (스크래핑, BOOK_SCRAP_DOMAIN)"]
    Discord["Discord OAuth2"]
    LangSmith["LangSmith"]

    Browser -- "HTTP / SSE" --> Django
    Django -- "내부 HTTP" --> FastAPI
    Django --> DB
    Django --> Redis
    FastAPI --> DB
    Purge --> DB
    FastAPI -- "임베딩 (선택 시)" --> Local
    Monitor -- "/models/check" --> FastAPI
    Monitor -- "웹훅" --> Discord
    FastAPI -- HTTPS --> NVIDIA
    Django -- HTTPS --> Scrap
    Django -- HTTPS --> Discord
    FastAPI -.-> LangSmith
```

---

## 2. Django 앱 (.src/django_server/)

| 앱 | 주요 파일 | 내용 |
|---|---|---|
| `accounts` | `middleware.py` · `tokens.py` · `roles.py` · `services.py` | JWT 쿠키 인증(`readme_access`/`readme_refresh`/`readme_admin`, 브라우저 세션 쿠키), Discord 로그인, 역할(수강생·매니저·관리자), 교육과정·기수, 계정 관리 |
| `books` | `views.py` · `stats.py` · `services/` | 도서 목록·상세, 도서 관리, 통계. 비즈니스 로직은 `services/` 패키지 (`book_scrap`·`enrich`·`forms`·`cards`·`codes`·`titles`·`thumbnails`) |
| `chat` | `views.py` · `services.py` · `envelope.py` · `limits.py` | 챗봇 API, 채팅 저장·보존, 응답 블록에 도서 정보 채우기, 사용량 제한 |
| `data_pipeline` | `views.py` · `jobs.py` · `workers.py` · `views_scrap.py` | 데이터 관리 화면, SSE 작업 실행기, 작업 8종, 수집 후보·썸네일 정리, `run_pipeline` 등 관리 커맨드 |
| `config` | `settings.py` · `model_server.py` | 설정(환경 변수), FastAPI 호출 공용 |

정적 파일: `static/js/` (`base.js` 공통 · `chatbot.js`+`chatbot_blocks.js` 챗봇 · `pipeline.js` · `stats.js` · `book_form.js` · `members.js`), `static/css/` (`style.css` 공통 + 화면별).

---

## 3. 데이터 수집 파이프라인

```mermaid
graph TD
    A["도서 추가 (화면 · data.csv load_books)"] --> B["외부 도서 사이트 검색·상세 수집<br/>소개 · 목차 · 썸네일 · 판차"]
    B --> C["LLM 분류 (FastAPI /embed/classify*)<br/>난이도 · 카테고리"]
    C --> D["임베딩 (FastAPI /embed/book)<br/>book_embeddings (BookList 단위)"]
```

- 새 `Book`이 생기면 `books/signals.py`가 백그라운드로 위 과정을 실행 (`run_book_pipeline`)
- 데이터 관리 화면(`/pipeline/`)에서 단계별 작업을 따로 실행 가능. 분류 2종은 **미리보기 → 체크한 항목만 반영**
- 같은 책의 여러 도서 코드는 `BookList` 하나에 연결 → 임베딩도 BookList 단위 (중복 방지)

---

## 4. 챗봇 응답 흐름

```mermaid
sequenceDiagram
    participant B as 브라우저 (chatbot.js)
    participant D as Django (chat)
    participant F as FastAPI (/chat/respond)
    participant DB as PostgreSQL

    B->>D: POST /chat/api/sessions/<uuid>/messages/ {message}
    D->>D: 소유자 확인 · 사용량 제한 (Redis)
    D->>DB: 직전 대화 6개 · 직전 추천 id · 되묻기 정보(pending)
    D->>F: {message, history, exclude_book_list_ids, pending} + X-Internal-Token · X-Owner-Key
    F->>F: 분석기 → 검색 → 작성기/서버 블록 (chain.md)
    F-->>D: {envelope(블록, book_list_id만), summary, recommendations}
    D->>DB: 메시지·봉투·추천 저장
    D->>D: 봉투에 도서 표시 정보 채움 (book_cards_payload)
    D-->>B: {session, reply}
    B->>B: chatbot_blocks.js가 블록 렌더링
```

응답은 일괄(스트리밍 아님)입니다. 보존 정책: 비로그인 마지막 대화 후 24시간, 로그인 약 6개월, 소유자당 최대 5개 ([accounts-chat.md](accounts-chat.md) §4).

---

## 5. 데이터 관리 작업 (SSE)

```mermaid
sequenceDiagram
    participant B as 브라우저 (pipeline.js)
    participant D as Django (data_pipeline)
    participant W as 작업 스레드 (workers.py)

    B->>D: POST /pipeline/<job>/run/
    D->>W: start_job → 스레드 시작
    D-->>B: {job_id}
    B->>D: GET /pipeline/<job>/stream/<job_id>/ (EventSource)
    loop 대상 도서마다
        W-->>D: progress / log (Queue)
        D-->>B: data: {...}
    end
    W-->>D: complete | preview | cancelled | fatal
    D-->>B: 마지막 이벤트 후 스트림 종료
    Note over B,D: 중단: POST /pipeline/stop/<job_id>/
```

---

## 6. 사용량 제한

| 위치 | 기준 | 기본값 |
|---|---|---|
| Django `chat/limits.py` | 소유자(계정·익명 키) | `CHAT_RATE_PER_MINUTE=10`, `CHAT_RATE_PER_DAY=200` |
| Django `chat/limits.py` | IP (`CF-Connecting-IP` 또는 접속 주소) | 소유자 한도의 3배 |
| FastAPI slowapi | `X-Owner-Key` (해시된 소유자 키) | `CHAT_RATE_LIMIT=20/minute` |

초과 시 429 → 화면에 안내. Redis 장애 시에는 제한하지 않음 (서비스 유지 우선).
