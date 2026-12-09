# READ:ME

> IT·개발 도서 정보 탐색 및 AI 챗봇 기반 도서 추천 서비스

---

## 서비스 개요

**READ:ME**는 IT·개발 도서 목록을 제공하고, AI 챗봇과의 대화를 통해 사용자의 수준과 목표에 맞는 책을 추천해 주는 웹 서비스입니다.

- 도서 썸네일·설명·목차·난이도·카테고리 정보를 한눈에 확인
- AI 챗봇: 질문을 9가지 유형으로 분석해 **유형별 화면(블록)** 으로 답변 — 추천 카드, 수준별 단계, 로드맵, 자격증 키트, 도서 비교, 목차 검색 등
- Discord 로그인 · 역할(수강생·매니저·관리자) · 교육과정 / 비로그인도 챗봇 사용 (24시간 보관)
- 매니저 전용 **데이터 관리 페이지** — 실시간 진행률 + 로그, **중단 버튼**, 분류 결과 미리보기 후 반영
- `book_list` 테이블로 중복 도서 수집 방지 (동일 책은 API 재호출 없이 재사용)
- LLM 기반 **카테고리 자동 분류** — 도서 제목·설명을 분석해 13개 카테고리 중 1~3개 자동 태깅
- **외부 도서 사이트 스크래핑 기반 정보 수집** — 검색 후보 중 선택해 설명·목차·썸네일 수집
- **판차·출판 연도 자동 추출** — 제목에서 판차 정보 분리 저장, 연도 메타데이터 추출
- **사용량 제한** — 사용자(계정·익명 키)·IP 기준 분당/일일 한도 (Redis)

---

## 기술 스택

**Backend**

![Django](https://img.shields.io/badge/Django-092E20?style=for-the-badge&logo=django&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)

**Database**

![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![pgvector](https://img.shields.io/badge/pgvector-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)

**AI / LLM**

![LangChain](https://img.shields.io/badge/LangChain-1C3C3C?style=for-the-badge&logo=langchain&logoColor=white)
![LangSmith](https://img.shields.io/badge/LangSmith-FF6B35?style=for-the-badge&logo=langchain&logoColor=white)
![NVIDIA](https://img.shields.io/badge/NVIDIA_NIM-76B900?style=for-the-badge&logo=nvidia&logoColor=white)

**Infra**

![Docker](https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker_Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)

---

## 프로젝트 구조

```
READ-ME/
├── .src/
│   ├── django_server/            # Django 웹 서버 (포트 8000)
│   │   ├── config/               # settings · urls · model_server(FastAPI 호출)
│   │   ├── accounts/             # Discord 로그인 · JWT 쿠키 · 역할 · 교육과정 · 계정 관리
│   │   ├── books/                # 도서 목록·상세·관리·통계 (services/ 패키지에 비즈니스 로직)
│   │   ├── chat/                 # 챗봇 API · 채팅 저장/보존 · 사용량 제한
│   │   ├── data_pipeline/        # 데이터 관리 화면 · SSE 작업(jobs/workers) · 관리 커맨드
│   │   ├── templates/  static/   # 화면 (static/js, static/css)
│   │   └── entrypoint.sh         # migrate → collectstatic → 관리자 생성 → gunicorn
│   ├── fastapi_server/           # 모델 서버 (포트 8001, Django만 호출)
│   │   ├── routers/              # /chat/respond · /embed/*
│   │   ├── chains/               # 분석기 · 검색 · 작성기 · 서버 블록 · 분류
│   │   ├── prompts/              # analyzer.md · composer/ · classify/
│   │   ├── schemas/ formats/     # 응답 블록 스키마 · intent → 양식
│   │   ├── constants.py          # 난이도 · 카테고리 · intent (Django와 같아야 함)
│   │   └── tests/                # test_blocks · 분류기 정확도 · locust
│   └── infra/init.sql            # pgvector 확장
├── docker/                       # Dockerfile (django · fastapi)
├── docs/                         # 아키텍처 · API · 체인 · 스키마 · ERD · 챗봇 설계 · 계정/채팅
├── data.csv                      # 초기 도서 데이터 (읽기 전용)
├── docker-compose.yml
└── .env.example
```

---
## DB 설계

- [아키텍처](docs/architecture.md) · [ERD](docs/erd.md) · [스키마](docs/schema.md) · [챗봇 체인](docs/chain.md) · [API](docs/api.md)
- [챗봇 설계 (질문 분류 · 응답 블록 · 프롬프트)](docs/chatbot-design.md) · [계정 · 채팅 보존 정책](docs/accounts-chat.md)

### 핵심 테이블

| 테이블 | 설명 |
|---|---|
| `book_list` | **도서 정보 마스터** — `(title, edition, author, publisher)` 조합으로 중복 방지 |
| `books` | 도서 코드 — book_code(`D-NNN`) + book_list_id. 같은 책 여러 권은 BookList 하나에 연결 |
| `publishers` · `authors` · `categories`(13종) · `book_list_categories` | 정규화 · 카테고리 다대다 |
| `book_embeddings` | pgvector 임베딩 (2048차원, HNSW, book_list 단위) |
| `scrap_candidates` | 외부 도서 사이트 검색 후보 임시 저장 — 선택 후 book_list 덮어쓰기 |
| `courses` · `user_social_accounts` | 교육과정 · Discord 계정(역할·기수) |
| `chat_sessions` · `chat_messages` · `chat_recommendations` | 채팅 (로그인/익명 소유자) · 메시지와 응답 블록(jsonb) · 추천 도서 |

### 중복 수집 방지

`book_list`의 `(title, edition, author, publisher)` UNIQUE 제약으로 같은 책을 한 번만 수집합니다.
파이프라인은 이미 있는 소개·목차·썸네일, 난이도, 임베딩은 **건너뜁니다**.

---
## 챗봇 질문 유형

분석기(LLM)가 질문을 9가지 유형으로 나누고, 유형마다 정해진 화면 양식(블록)으로 답합니다. LLM은 후보 도서 중 `book_list_id`만 고르고, 표시 정보는 서버가 채웁니다. 자세히: [docs/chain.md](docs/chain.md)

| 유형 | 양식 | 예시 |
|---|---|---|
| `keyword_search` | 도서 표 (LLM 없음) | "AWS 도서 조회해줘", "파이썬 책 있어?" |
| `specific_search` | 추천 카드 | "스프링 부트 책 추천해줘" |
| `level_based` | 수준별 단계 | "파이썬 중급자용 책", "생초보를 위한 자바 책" |
| `goal_oriented` | 로드맵 | "프론트엔드 개발자가 되고 싶어" |
| `career_certification` | 자격증 키트 | "정보처리기사 실기 수험서", "코딩 테스트 준비" |
| `book_detail` | 도서 설명 | "혼공 머신러닝 어떤 책이야?" |
| `toc_lookup` | 목차 검색 / 전체 목차 | "클래스 다루는 책", "점프 투 파이썬 목차 알려줘" |
| `compare` | 도서 비교 | "이것이 자바다랑 자바의 정석 비교해줘" |
| `out_of_scope` | 안내 (LLM 없음) | "오늘 날씨 어때?" |

추천 카드는 기본 3권까지 보이고, 나머지는 **더보기**로 확인합니다 (모바일 동일).

---
## 도서 카테고리

LLM(NVIDIA NIM)이 도서 제목과 설명을 분석해 아래 13개 중 **1~3개**를 붙입니다. 목록의 기준은 DB `categories` 테이블과 FastAPI `constants.py`입니다.

| 카테고리 | 설명 |
|---|---|
| 프로그래밍 언어 | Python, JavaScript, Java, C/C++, Go, Rust 등 |
| 웹 개발 | 프론트엔드 / 백엔드 / 풀스택 |
| 모바일 개발 | Android, iOS, Flutter, React Native 등 |
| 데이터베이스 | SQL, NoSQL, DB 설계·최적화 |
| 자료구조·알고리즘 | 알고리즘 이론, 코딩 테스트 |
| 컴퓨터 과학 | 운영체제, 네트워크, 컴퓨터 구조 |
| 인공지능·데이터 | 머신러닝, 딥러닝, 데이터 분석, LLM |
| DevOps·클라우드 | Docker, Kubernetes, CI/CD, AWS 등 |
| 소프트웨어 공학 | 클린 코드, 설계 패턴, 테스트, 아키텍처 |
| 보안 | 정보보안, 웹 보안 |
| 자격증 | 정보처리기사·SQLD 등 수험서 |
| 취업 | 면접 준비, 포트폴리오 |
| IT 교양 | 개발 문화, 비개발자 대상 IT 입문 |

---
## 데이터 수집 파이프라인

### 방법 1 — 웹 UI (권장)

매니저 이상으로 로그인 후 상단 **데이터 관리** 탭(`/pipeline/`)에서 각 버튼 클릭:
- 실시간 Progress Bar로 진행 현황 확인
- 도서별 성공/실패/에러 메시지 로그 표시
- **중지 버튼**으로 실행 중인 파이프라인을 즉시 중단 가능

| 파이프라인 | 설명 |
|---|---|
| 전체 파이프라인 | 소개·목차·썸네일 수집 → 난이도 분류 → 임베딩 (3권씩 병렬) |
| 데이터 수집 | 소개가 없는 도서만 수집 (분류·임베딩 없음) |
| 카테고리 분류 | 소개가 있는 도서를 LLM으로 분류 → **미리보기 후 선택 반영** |
| 난이도 분류 | 소개가 있는 도서를 LLM으로 분류 → 바뀐 항목만 **미리보기 후 선택 반영** |
| 임베딩 | 소개가 있는 모든 도서의 임베딩 생성·갱신 |
| 썸네일 일괄 갱신 · 연도 추출 · 수집 후보 선택 · 미사용 썸네일 정리 | |

### 방법 2 — CLI

```bash
# 1단계: 도서 기본 정보 적재 (CSV → DB)
docker compose exec backend python manage.py load_books

# 2단계: 정보 수집·난이도 분류·임베딩 일괄 실행
docker compose exec backend python manage.py run_pipeline --all

# 특정 도서만 실행
docker compose exec backend python manage.py run_pipeline --book-id 1
```

### 정보 수집 전략

도서 설명·목차·썸네일은 외부 도서 사이트 스크래핑으로 수집합니다.

```
외부 도서 사이트 검색 → 후보 목록 조회 → 상세 페이지 스크래핑 (설명 + 목차 + 저자·출판사 + 썸네일)
```

- description 텍스트에 목차가 포함된 경우 **자동으로 설명/목차 분리**
- 검색 후보 목록에서 **수동으로 정확한 도서를 선택**하여 적용 가능 (웹 UI)

---

## 환경 변수

`.env.example`을 복사 후 값을 채워주세요. 전체 목록과 선택 항목(R2 저장소, 추천 임계값 등)은 `.env.example`에 있습니다.

```bash
cp .env.example .env
```

| 변수 | 설명 |
|---|---|
| `DJANGO_SECRET_KEY` · `JWT_SECRET_KEY` | 시크릿 키 (배포 시 반드시 설정) |
| `DJANGO_DEBUG` · `ALLOWED_HOSTS` · `CSRF_TRUSTED_ORIGINS` | 디버그 · 허용 호스트 · 프록시(Cloudflare Tunnel) 도메인 |
| `DJANGO_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` | 컨테이너 시작 시 자동 생성할 관리자 계정 |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` · `DATABASE_URL` | DB (`postgresql://<USER>:<PW>@db:5432/<DB>`) |
| `NVIDIA_API_KEY` · `NVIDIA_NIM_BASE_URL` · `NVIDIA_LLM_MODEL` · `NVIDIA_EMBEDDING_MODEL` | LLM · 임베딩. `NVIDIA_ANALYZER_MODEL`로 분석기만 분리 가능 |
| `LANGCHAIN_API_KEY` · `LANGCHAIN_PROJECT` | LangSmith 트레이싱 |
| `MODEL_SERVER_URL` · `INTERNAL_API_TOKEN` | Django → FastAPI 주소 · 내부 인증 토큰 (배포 시 필수) |
| `DISCORD_CLIENT_ID` · `DISCORD_CLIENT_SECRET` · `DISCORD_REDIRECT_URI` | Discord 로그인 (주소는 쉼표로 여러 개) |
| `ADMIN_DISCORD_USERNAMES` | 관리자 로그인이 허용된 Discord 사용자명 |
| `CHAT_RATE_PER_MINUTE` · `CHAT_RATE_PER_DAY` | 챗봇 사용량 제한 (사용자 기준, IP는 3배) |

---
## 실행 방법

### 사전 준비

1. **Docker Desktop** 설치 및 실행
2. **NVIDIA API 키** 발급

### 빠른 시작

```bash
# 1. 환경 변수 설정
cp .env.example .env
# .env 파일을 열어 API 키 등 실제 값 입력

# 2. 컨테이너 빌드 및 실행
docker compose up --build -d

# 3. 컨테이너 로그 확인 (migrate & collectstatic 자동 실행됨)
docker compose logs -f backend

# 4. 초기 도서 데이터 적재 (최초 1회)
docker compose exec backend python manage.py load_books

# 5. 웹 브라우저에서 http://localhost:8000 접속
#    Discord 로그인 → (관리자) /accounts/login/ → '데이터 관리' 탭에서 파이프라인 실행
```

> migrate, collectstatic, 슈퍼유저 생성은 컨테이너 시작 시 **entrypoint.sh**가 자동으로 처리합니다.

### DB 완전 초기화

```bash
docker compose down -v
```

---

## 접속 URL

| 서비스 | URL |
|---|---|
| Django 웹 | http://localhost:8000 |
| Django Admin | http://localhost:8000/admin |
| FastAPI (모델 서버, 이 PC에서만) | http://localhost:8001 |
| FastAPI Docs | http://localhost:8001/docs |

---

## 권한

| 기능 | 비로그인 | 수강생 | 매니저 | 관리자 |
|---|---|---|---|---|
| 도서 목록 / 상세 · AI 챗봇 | O (채팅 24시간 보관) | O (약 6개월) | O | O |
| 통계 · 도서 관리 · 데이터 관리 | X | X | O | O |
| 계정 관리 · Django Admin | X | X | X | O |

관리자 = `ADMIN_DISCORD_USERNAMES`의 Discord 계정으로 로그인한 뒤 `/accounts/login/`에서 관리자 계정으로 한 번 더 로그인. 권한이 없는 화면은 도서 목록으로 이동합니다.

---
## 추천 정확도

### 검색 · 정렬

- 질문 + 분석 키워드로 임베딩 검색 (질문 유형별 유사도 임계값, `RECOMMENDATION_THRESHOLD_*`)
- 같은 책의 여러 판은 최신판 위주로 정리, 경계 근처 후보가 질문에 맞는지는 작성기 LLM이 판단 (맞지 않으면 안내 문구)
- "그거 말고 다른 거"처럼 다시 묻는 질문은 직전 추천 도서를 제외

### 자격증 도서 필터링

`career_certification` 유형 질문에서 후처리 필터가 적용됩니다.

| 필터 | 동작 | 예시 |
|---|---|---|
| 자격증 등급 | 다른 등급 자격증 도서 제외 | "정보처리기사" 질문 → "정보처리산업기사" 도서 제외 |
| 시험 유형 | 반대 유형 전용 도서 제외 | "실기" 질문 → "필기" 전용 도서 제외 |
| 올인원 예외 | 두 유형 모두 포함 시 유지 | "필기 + 실기 올인원" → 실기/필기 어느 질문에도 포함 |

필터링 후 결과가 비면 원본 목록을 그대로 반환합니다 (안전 fallback).

---
## 테스트

```bash
# Django (accounts · books · chat · data_pipeline)
docker exec read-me-backend-1 python manage.py test --keepdb

# FastAPI 단위 테스트 (블록 스키마 · 정리 · 프롬프트 치환)
docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_blocks
```

### 분류기 정확도 테스트 (LLM 호출)

```bash
docker exec -w /app read-me-fastapi_server-1 python tests/run_classifier_test.py --tag star   # 대표 질문 18개
docker exec -w /app read-me-fastapi_server-1 python tests/run_classifier_test.py              # 전체 318개
```

- 테스트 케이스: `.src/fastapi_server/tests/classifier_test_cases.json`
- 결과 파일: `.src/fastapi_server/tests/classifier_results.md` / `classifier_results.csv`

### 부하 테스트 (Locust)

```bash
pip install locust
locust -f .src/fastapi_server/tests/locustfile.py --host http://localhost:8001
```

- 시나리오: `/health`, `/chat/respond` (질문 유형 고루 사용). `INTERNAL_API_TOKEN`을 설정했다면 같은 값을 헤더로 넘겨야 합니다 (`locustfile.py` 참고)

---
## 트러블슈팅

### Django 서버에 접속이 안 될 때

```bash
# 컨테이너 상태 확인
docker compose ps

# Django 서버 로그 확인
docker compose logs backend

# DB 마이그레이션 수동 실행
docker compose exec backend python manage.py migrate

# 정적 파일 수집 수동 실행
docker compose exec backend python manage.py collectstatic --noinput
```

### `DisallowedHost` 에러

`.env`의 `ALLOWED_HOSTS`에 접속 호스트를 추가하세요.

```
ALLOWED_HOSTS=localhost,127.0.0.1,your-server-ip
```

### pgvector 관련 오류

```bash
# pgvector 확장 수동 활성화
docker compose exec db psql -U readme -d readme_db -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

### FastAPI 임베딩 차원 불일치 오류

`RuntimeError: 임베딩 차원 불일치` 가 발생하면 DB 컬럼 차원과 `EMBEDDING_DIM` 설정을 확인하세요.

```bash
# 현재 DB 차원 확인
docker compose exec db psql -U readme -d readme_db \
    -c "SELECT vector_dims(embedding) FROM book_embeddings LIMIT 1;"
```
