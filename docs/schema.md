# DB 스키마

> 최종 업데이트: 2026-12-08 — 실행 중인 DB(`information_schema`)에서 뽑아 정리했습니다.
> 기준은 Django 마이그레이션(`*/migrations/`)입니다. 관계도는 [erd.md](erd.md).

## 개요

- PostgreSQL 16 + pgvector. Django 기본 테이블(`auth_*`, `django_*`)은 생략
- 외래 키의 삭제 동작(CASCADE 등)은 **DB가 아니라 Django ORM**이 처리합니다 (DB 제약은 NO ACTION).
  예: Admin에서 도서를 지우면 `book_embeddings`, `chat_recommendations`가 함께 삭제됨
- `updated_at`은 Django `auto_now`로 갱신 (DB 트리거 없음)

| 구역 | 테이블 |
|---|---|
| 도서 | `book_list`(도서 정보 마스터) · `books`(도서 코드) · `authors` · `publishers` · `categories` · `book_list_categories` |
| 검색·수집 | `book_embeddings` · `scrap_candidates` · `search_synonyms` |
| 계정 | `courses` · `user_social_accounts` (+ Django `auth_user`) |
| 챗봇 | `chat_sessions` · `chat_messages` · `chat_recommendations` · `chat_usage` · `chat_query_stats` |

## 테이블

### `book_list`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| title | varchar(500) |  |  |
| description | text |  |  |
| difficulty | varchar(10) |  | 입문·초급·중급·고급 또는 빈 값(미분류) — `BookList.Difficulty` |
| thumbnail_url | varchar(500) |  | 원본 이미지 주소 |
| created_at | timestamptz |  |  |
| updated_at | timestamptz |  |  |
| author_id | bigint |  | → authors |
| publisher_id | bigint |  | → publishers |
| toc | text |  |  |
| edition | varchar(200) |  | 판차 (`(개정2판)` 등 제목에서 분리) |
| publication_year | smallint | O |  |
| thumbnail | varchar(100) |  | 저장한 파일 경로 (표시 시 우선) |
| subtitle | varchar(500) |  |  |
| source_url | varchar(1000) |  | 외부 도서 사이트 상세 페이지 |

### `books`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| book_code | varchar(20) |  | D-001 형식, UNIQUE |
| is_active | boolean |  |  |
| created_at | timestamptz |  |  |
| updated_at | timestamptz |  |  |
| book_list_id | bigint |  | → book_list |

### `authors`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| name | varchar(255) |  |  |
| created_at | timestamptz |  |  |

### `publishers`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| name | varchar(255) |  |  |
| created_at | timestamptz |  |  |

### `categories`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| name | varchar(100) |  |  |
| description | text |  |  |
| created_at | timestamptz |  |  |

### `book_list_categories`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| book_list_id | bigint |  | → book_list |
| category_id | bigint |  | → categories |

### `book_embeddings`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| book_list_id | bigint |  | → book_list (1:1, CASCADE) |
| embedding | vector | O | vector(2048), HNSW (halfvec 코사인) |
| created_at | timestamptz |  |  |
| updated_at | timestamptz |  |  |

### `scrap_candidates`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| title | varchar(500) |  |  |
| subtitle | varchar(500) |  |  |
| href | varchar(1000) |  |  |
| edition_info | varchar(200) |  |  |
| created_at | timestamptz |  |  |
| book_list_id | bigint |  | → book_list |

### `courses`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| name | varchar(50) |  |  |
| is_system | boolean |  | 시스템 과정(미지정 등) — 삭제 불가 |
| created_at | timestamptz |  |  |

### `user_social_accounts`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| provider | varchar(20) |  |  |
| provider_user_id | varchar(32) |  | Discord 사용자 id (provider와 함께 UNIQUE) |
| username | varchar(64) |  |  |
| display_name | varchar(64) |  |  |
| avatar_hash | varchar(64) |  |  |
| last_login_at | timestamptz | O |  |
| created_at | timestamptz |  |  |
| updated_at | timestamptz |  |  |
| user_id | integer |  | → auth_user |
| role | varchar(20) |  | student · manager (관리자는 관리자 로그인으로만) |
| cohort | smallint | O |  |
| course_id | bigint | O | → courses |
| onboarding_done | boolean |  |  |

### `chat_sessions`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | uuid |  |  |
| created_at | timestamptz |  |  |
| last_active_at | timestamptz |  | 보존 기한 기준 |
| anon_key | uuid | O | 비로그인 소유자 (쿠키 `readme_anon`) |
| title | varchar(100) |  |  |
| user_id | integer | O | → auth_user · 로그인 소유자 (둘 다 NULL = 구 `/chat/old` 세션) |

### `chat_messages`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| role | varchar(20) |  |  |
| content | text |  |  |
| question_type | varchar(20) |  | intent 9종 — `ChatMessage.QuestionType` |
| created_at | timestamptz |  |  |
| session_id | uuid |  | → chat_sessions |
| blocks | jsonb | O | assistant 응답 봉투 (book_list_id만, 표시 값은 조회 시 채움) |

### `chat_recommendations`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| similarity_score | float8 |  |  |
| rank | smallint |  |  |
| created_at | timestamptz |  |  |
| book_id | bigint |  | → books |
| message_id | bigint |  | → chat_messages |

### `chat_usage`

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| date | date |  | 질문한 날 (로컬 날짜) |
| requests | integer |  | 질문 수 (응답 성공 건만) |
| input_tokens | bigint |  | LLM 입력 토큰 (분석기·작성기 합) |
| output_tokens | bigint |  | LLM 출력 토큰 |
| updated_at | timestamptz |  | 마지막 사용 |
| user_id | integer | O | → auth_user (NULL = 비로그인 합계) |

### `chat_query_stats`

질문 1건의 분석값 (AI 챗봇 통계). 세션·메시지·사용자와 연결하지 않아 채팅을 지워도 남음. 질문 원문·사용자는 저장하지 않고, 그룹 필터용으로 질문 당시의 역할·교육과정·기수만 둠.

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| created_at | timestamptz |  |  |
| date | date |  | 질문한 날 (로컬 날짜) |
| intent | varchar(30) |  | 질문 유형 (`ChatMessage.QuestionType`, 모르면 빈 값) |
| topics | jsonb |  | 주제 키워드 — 검색 동의어 대표 표기로 맞춤 (파이썬 → Python) |
| domains | jsonb |  | 카테고리 0~3개 |
| level | varchar(10) |  | 질문에 나온 난이도 |
| book_ids | jsonb |  | 응답에 나온 book_list_id (최대 10) |
| is_followup | boolean |  | 후속 질문 여부 |
| role | varchar(10) |  | 질문 당시 역할: manager · student · anon(비로그인) |
| course_id | bigint | O | → courses (질문 당시 교육과정, 과정 삭제 시 NULL) |
| cohort | smallint | O | 질문 당시 기수 (매니저 0) |

### `search_synonyms`

검색 동의어 묶음 (도서 목록 검색 · 챗봇 키워드 조회 공용). 한 표기는 한 묶음에만 (저장 시 겹치면 합침).

| 컬럼 | 타입 | NULL | 비고 |
|---|---|---|---|
| id | bigint |  |  |
| terms | jsonb |  | 표기 목록 `["Python", "파이썬"]` — 첫 표기가 대표 |
| source | varchar(10) |  | `seed`(초기값) · `ai`(AI 추출) · `manual`(직접 입력) |
| created_at · updated_at | timestamptz |  |  |

### `dev_*` (개발자 페이지)

| 테이블 | 내용 |
|---|---|
| `dev_settings` | 실행 중 설정 (키-값). `model.<역할>` = `{provider, model}`, `chat.streaming` = bool. FastAPI `model_config.py`도 직접 읽음 |
| `dev_model_health` | 모델 점검 기록 (30일 보관). 역할별 최근 행이 현재 상태 |
| `dev_benchmark_cases` | 벤치마크 문항 — 분야·입력·기대 결과. `flow`는 `excludes`(없어야 할 말), 되묻기에 보낼 답 `reply`와 그 응답의 기대값 `after`(최대 2번)를, `embedding`은 순위 규칙용 `keywords`와 검증용 표시 `holdout`을 넣을 수 있음 |
| `dev_benchmark_runs` | 벤치마크 기록 1회 = 1줄 — 분야(`role`)·모델·일자·평가지표(`metrics`). `flow`(전체 흐름)는 역할별 모델을 `role_models`에 둠. `question`이 있으면 문항 대신 그 질문 하나만 실행한 기록 (채점·비교표 제외) |
| `dev_benchmark_results` | 기록에 이어지는 질문별 응답 — `run_id` FK(cascade), `case_id` FK(문항 삭제 시 null). 입력·기대 결과를 복사해 두어 문항을 고쳐도 기록은 그대로 |
| `dev_benchmark_nodes` | 전체 흐름에서 질문 1개가 거친 노드 — `result_id` FK(cascade), `seq` 순서, `node`·`model`·`output`·`next_node`·`ok`·`ms` |
| `dev_benchmark_vectors` | 벤치마크용 도서 벡터 캐시 (서비스의 `book_embeddings`와 별개) |

---

## 주요 인덱스 · 제약

| 대상 | 내용 |
|---|---|
| `book_list` | UNIQUE `(title, edition, author_id, publisher_id)` — 같은 책 판별 · `idx_book_list_title` |
| `books` | UNIQUE `book_code` · `idx_books_booklist_active (book_list_id, is_active)` |
| `book_embeddings` | UNIQUE `book_list_id` · HNSW `(embedding::halfvec(2048)) halfvec_cosine_ops` (재생성 시 자동 갱신) |
| `user_social_accounts` | UNIQUE `(provider, provider_user_id)` · UNIQUE `(user_id, provider)` |
| `chat_sessions` | `(user_id, last_active_at DESC)` · `(anon_key, last_active_at DESC)` — 소유자별 목록·만료 |
| `chat_messages` | `(session_id, created_at)` |
| `chat_usage` | UNIQUE `(user_id, date)` · `idx_chat_usage_date` |
| `chat_query_stats` | `idx_chat_qstat_date` |

## 주요 설계 결정

| 항목 | 결정 | 이유 |
|---|---|---|
| 도서 정보 마스터 | `book_list` 별도 테이블 | 같은 책의 여러 도서 코드를 하나의 정보로 통합, 중복 수집 방지. 수정은 `book.book_list`로 |
| 판차 분리 | `edition` 컬럼 | 제목의 `(개정2판)` 등을 정규식으로 분리해 정확한 중복 판별 |
| 저자 | 단일 FK | CSV 구조상 대표 저자 1명 |
| 카테고리 | LLM 분류 1~3개 | `categories` 13개 (IT 교양, 자료구조·알고리즘, 프로그래밍 언어, 웹 개발, 소프트웨어 공학, 컴퓨터 과학, DevOps·클라우드, 인공지능·데이터, 데이터베이스, 보안, 모바일 개발, 자격증, 취업). FastAPI `constants.py`와 같아야 함 |
| 난이도 | `varchar` + Django choices | 입문/초급/중급/고급, 빈 값 = 미분류. 분류 결과는 미리보기 후 선택 반영 |
| 수집 후보 | `scrap_candidates` 임시 테이블 | 검색 결과를 저장해 두고 관리자가 고르면 `book_list`를 덮어씀. 선택·건너뜀 시 삭제 |
| 썸네일 | `thumbnail_url` + `thumbnail` | 원본 주소와 저장 파일을 따로 관리 (R2 설정 시 R2) |
| 임베딩 | `book_list` 단위 1:1 | 같은 책 중복 임베딩 방지 |
| 채팅 소유자 | `user_id` 또는 `anon_key` | 비로그인도 24시간 보관, 로그인 약 6개월 ([accounts-chat.md](accounts-chat.md)) |
| 응답 저장 | `chat_messages.blocks` (jsonb) | id만 저장 → 도서 정보가 바뀌거나 비활성화돼도 조회 시 최신 값으로 표시 |
| 추천 기록 | `chat_recommendations.similarity_score` | 임계값 재조정 시 분석용 |

## 데이터 흐름

```
data.csv ──load_books (최초 1회)──▶ authors · publishers · book_list · books
                                         │
     run_pipeline 커맨드 / 데이터 관리 화면 / 새 Book 생성 시그널
                                         │
     ① 외부 도서 사이트 수집 → book_list.description · toc · thumbnail_url · source_url
     ② LLM 분류      → book_list.difficulty · book_list_categories
     ③ 임베딩        → book_embeddings (FastAPI /embed/book, 2048차원)
     (별도) 연도 추출 → book_list.publication_year
```
