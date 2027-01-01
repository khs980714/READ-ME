# CLAUDE.md — READ:ME 프로젝트 가이드

**READ:ME** — IT·개발 도서 정보 탐색 및 AI 챗봇 기반 도서 추천 서비스.

---

## 아키텍처

```
[브라우저] → [Django :8000] → [FastAPI :8001]
                │                    │
                └──────[PostgreSQL 16 + pgvector]
```

| 컴포넌트 | 경로 | 역할 |
|---|---|---|
| Django | `.src/django_server/` | 웹 UI, REST API, 도서 관리, 파이프라인 커맨드 |
| FastAPI | `.src/fastapi_server/` | LLM 추론, 임베딩, 질문 분류, LangChain 체인 |
| 로컬 임베딩 | `.src/local_models/` | 공개 가중치를 CPU로 실행 (OpenAI 호환 API, 포트 8002) |
| PostgreSQL | Docker `db` | pgvector 포함, 포트 5432 |

---

## 자주 쓰는 명령어

```bash
# 마이그레이션
docker exec read-me-backend-1 python manage.py migrate

# 도서 초기 적재 (data.csv → DB, 최초 1회)
docker exec read-me-backend-1 python manage.py load_books

# 임베딩 모델 변경 후 전체 재생성
docker exec read-me-backend-1 python manage.py reembed_books

# 챗봇 테스트
docker exec read-me-backend-1 python manage.py test chat --keepdb
docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_blocks tests.test_broad tests.test_clarify tests.test_ranking tests.test_models
docker exec read-me-backend-1 python manage.py test devtools --keepdb

# 벤치마크 기본 문항·이전 측정 결과 넣기 (최초 1회)
docker exec read-me-backend-1 python manage.py seed_benchmark

# 검색 동의어 초기 묶음: 미리 보기 → 확인 후 --apply
docker exec read-me-backend-1 python manage.py seed_synonyms

# 도서 데이터 수집 (외부 도서 사이트 → LLM → 임베딩) — 관리자 웹 UI(/pipeline/) 또는 run_pipeline 커맨드로 실행
```

---

## 환경 변수

| 변수 | 설명 |
|---|---|
| `DATABASE_URL` | `postgresql://readme:readme1234@db:5432/readme_db` |
| `NVIDIA_NIM_BASE_URL` / `NVIDIA_LLM_MODEL` | LLM 엔드포인트 (챗봇 분석기·작성기, 난이도 분류). `NVIDIA_ANALYZER_MODEL`로 분석기만 분리 가능 |
| `NVIDIA_EMBEDDING_MODEL` / `NVIDIA_API_KEY` | 임베딩 생성 |
| `GROQ_API_KEY` / `LOCAL_MODEL_URL` | 다른 모델 공급자 (개발자 페이지에서 선택) |
| `DISCORD_ALERT_WEBHOOK_URL` | 모델 이상·복구 알림 웹훅. 비우면 알림 없음 |
| `LANGCHAIN_API_KEY` / `LANGCHAIN_PROJECT` | LangSmith 트레이싱 |
| `MODEL_SERVER_URL` | Django → FastAPI URL (`http://fastapi_server:8001`) |
| `INTERNAL_API_TOKEN` | Django → FastAPI 내부 인증 (`X-Internal-Token`). 배포 시 필수 |
| `CHAT_RATE_PER_MINUTE` / `CHAT_RATE_PER_DAY` | 챗봇 사용량 제한 (소유자 기준, IP는 3배) |
| `CHAT_MAX_SESSIONS` / `CHAT_MODEL_TIMEOUT` / `CHAT_RATE_LIMIT` | 소유자당 세션 수(5) · Django→FastAPI 타임아웃 · FastAPI 소유자별 제한 |
| `REDIS_URL` | Django 캐시·사용량 제한 카운터 (기본 `redis://redis:6379/0`, 장애 시 캐시 miss·제한 없음) |
| `DISCORD_*` / `ADMIN_DISCORD_USERNAMES` / `JWT_*` | Discord 로그인 · 관리자 허용 목록 · JWT 쿠키 수명 |

전체 목록·기본값은 `.env.example`, 설정 구역은 `config/settings.py` 머리말.

---

## 비표준 설계 결정

- **BookList / Book 분리**: 동일 책의 여러 도서 코드를 `BookList`(마스터)에 연결. 수정 시 `Book`이 아닌 `book_list`를 통해 접근.
- **임베딩은 BookList 단위**: `book_embeddings`는 `book_list_id` FK. 동일 책 중복 임베딩 방지.
- **질문 분류 유형**: `keyword_search` / `specific_search` / `goal_oriented` / `career_certification` / `level_based` / `book_detail` / `toc_lookup` / `compare` / `out_of_scope` (분석기 `chains/query_analyzer.py`)
- **응답 = 블록 JSON**: LLM은 `book_list_id`만 고르고 도서 표시 값은 Django(`books.services.book_cards_payload`)가 채움. 양식 추가 시 `schemas/blocks.py` · `formats/registry.py` · `prompts/composer/formats/*.md` · `static/js/chatbot_blocks.js` 네 곳을 함께 수정 (설계: `docs/chatbot-design.md`)
- **넓은 질문**("백엔드", "AI", "개발 공부"): 사전 `chains/broad_topics.json`(넓은 말·갈래·처리 방식)으로 판단하고 `chains/broad.py`가 라운지 책을 갈래별로 나눔 (제목만 비교, LLM·임베딩 없음, 10분 캐시). 목록 질문이면 `book_groups` 양식. 항목을 고치면 318문항 정답표 `tests/broad_cases.json`도 확인
- **되묻기**: 넓은 질문은 사전(`recommend: "ask"`) 또는 분석기 `must_ask`로 되묻고, 봉투의 `pending`(화면에는 안 보냄)으로 다음 답을 원래 질문에 이음 (`chains/clarify.py`, `docs/chain.md` §3-1). 최대 2번
- **도서 카드**: `book_cards`·`book_table`(키워드 검색)·`book_groups`(갈래별 묶음)·`level_ladder`(난이도별 묶음)·`roadmap`·`toc_match`(일치한 목차 줄을 카드 안에)·`cert_kit`(탭·세트)는 같은 가로 캐러셀 카드(`slideCard`)로 표시 (마우스 드래그·터치 스와이프·좌우 반투명 화살표). 번호 붙은 세로 단계(제목·목표)는 순서가 의미 있는 `roadmap`에만 쓰고, 단계마다 도서 추천과 같은 카드 캐러셀을 넣음. 카드 배지(highlight) 없음. 모바일도 동일.
- **로드맵 조건·검색**: `goal_oriented`이거나, `specific_search`·`level_based`인데 "뭐부터·순서대로·로드맵"을 물으면(`wants_order`, 분석기 + `query_analyzer._ORDER_RE` 보완) `roadmap`. 분석기가 만든 `stage_queries`(단계별 검색어)마다 따로 검색하고, 단계 주제어가 책 정보에 없는 책은 뺌 (`search._goal`·`_stage_books`)
- **모델 선택**: 역할(`answer`·`analyzer`·`classifier`·`embedding`)마다 공급자·모델을 개발자 페이지(`/dev/`)에서 바꿈. DB `dev_settings` → 없으면 `.env`. 공급자는 FastAPI `providers.py`, 역할은 `model_config.ROLES`와 Django `devtools.models.Role`을 함께 수정
- **개발자 페이지 구성**: `운영`(`/dev/#manage`) · `모델 평가`(`/dev/eval/`) · `벤치마크`(`/dev/#benchmark`). 공통 메뉴는 `templates/devtools/_nav.html`. 질문 분석·임베딩은 모델 평가에서만 실행하고 벤치마크에는 지난 기록만 보임 (`benchmark.SCREEN_AREAS`, API는 그대로)
- **전체 흐름 벤치마크**: `respond()`가 거친 노드(`analyze`→`route`→`search`→`compose`, 또는 `server`·`toc`에서 끝)를 `chains/trace.py`에 기록 → `POST /models/flow` → `dev_benchmark_runs`→`_results`→`_nodes`. 틀리면 처음 어긋난 노드를 오답으로 채점(`benchmark.judge_flow`). 되묻는 문항은 `expected`에 `reply`(보낼 답)·`after`(그 응답의 기대값)를 이어 적음. 노드·응답 양식을 추가하면 Django `benchmark.NODES`·`FORMATS`도 수정
- **임베딩 벤치마크**: 정답이 모두 나오는 순위까지의 정답 비율(`cover`)을 `임베딩만`과 `규칙 적용`(`cover_rules`)으로 함께 저장. 순위 규칙은 FastAPI `chains/ranking.py` + 개념 사전 `chains/concepts.py` (`POST /models/rank`). 검증용 문항에서 성능이 떨어져 서비스 검색에는 아직 쓰지 않음
- **로컬 모델 켜고 끄기**: 임베딩으로 Local을 고른 동안만 `local_models`가 모델을 메모리에 올림. 저장 시·벤치마크 종료 시·`model_monitor`가 20초마다 `client.sync_local()` → FastAPI `PUT /models/local` → 로컬 서버 `PUT /models/selected`
- **임베딩 호환**: 같은 벡터 공간(`providers._SPACES`)의 모델끼리만 화면에서 바꿀 수 있음. NIM `nemotron-3.5-embed-1b`와 로컬 `Nemotron-3-Embed-1B-BF16`은 같은 벡터를 만듦. 다른 모델은 차원 마이그레이션 + `reembed_books` + 임계값 조정 필요
- **데이터 수집 파이프라인**: 외부 도서 사이트 스크래핑 → LLM 난이도 분류 → 임베딩 생성. Naver API 미사용.
- **도메인 상수 기준**: 난이도·카테고리·intent는 FastAPI `constants.py`, Django `BookList.Difficulty` · DB `categories` 테이블 · `ChatMessage.QuestionType`. 바꿀 때 양쪽을 함께 수정 (FastAPI 시작 시 카테고리 불일치 경고). 프런트 JS는 하드코딩하지 말고 `json_script`(`difficulty-order`)로 받음.
- **검색 동의어(한·영 표기)**: DB `search_synonyms` 한 곳 (도서 수정 화면·데이터 관리 화면에서 편집, 도서 추가·제목/소개 수정 시 AI가 자동 추출). Django `books/services/synonyms.py`, FastAPI `chains/keywords.py`는 1분 캐시로 읽고 DB 실패 시 내장 `_GROUPS` 사용. 초기 묶음은 `books/seed/synonyms.json`(`_GROUPS`와 함께 수정) → `manage.py seed_synonyms`(미리 보기, `--apply`로 저장). 제목 비교는 부분 일치가 아니라 `keywords.mentions`(낱말 단위)를 씀
- **한 방향 개념 사전**: "좋은 코드" → "클린 코드"처럼 한쪽으로만 넓히는 말은 `chains/concepts.py`. 양방향이면 동의어, 사람마다 답이 다르면 되묻기 사전에 넣음. 더할 검색어가 제목에 있는 책이 있는지 확인할 것
- **AI 챗봇 통계**: 질문마다 `chat_query_stats`에 분석값(유형·주제·카테고리·난이도·추천 도서)과 질문 당시 그룹(역할·교육과정·기수)만 저장 — 세션과 FK 없음, 채팅 삭제해도 남음. 화면: 통계 페이지 "AI 챗봇 통계" (기간·그룹 필터)
- **수집 대상 사이트**: 도메인은 코드에 두지 않고 `.env` `BOOK_SCRAP_DOMAIN` (`books/services/book_scrap.py`)

---

## 코딩 컨벤션

- 도서 비즈니스 로직 → `books/services/` 패키지 (book_scrap·enrich·codes 등 하위 모듈, `from books.services import X`로 사용)
- LangChain 체인 → `.src/fastapi_server/chains/` (라우터에는 체인 호출만)
- DB 마이그레이션은 항상 리뷰 후 적용

---

## 주의사항

- `data.csv` — 읽기 전용. 직접 수정 금지.
- Django Admin에서 도서 삭제 시 `book_embeddings`, `chat_recommendations` cascade 삭제됨.
- `book_embeddings` 재생성 시 HNSW 인덱스 자동 갱신 (별도 작업 불필요).
