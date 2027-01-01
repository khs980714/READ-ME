# READ:ME API 문서

> 최종 업데이트: 2026-12-08 (URL 목록은 `manage.py show_urls` 대신 `get_resolver()`로 뽑아 확인)
> FastAPI 자동 문서: `http://localhost:8001/docs`
> 챗봇 응답 블록 형식: [chatbot-design.md](chatbot-design.md) §3

권한 표기: **공개** (누구나) · **매니저** (매니저·관리자, 아니면 `/`로 302) · **관리자** (Discord 관리자 + 관리자 로그인)
POST 요청은 모두 CSRF 토큰(`X-CSRFToken` 헤더 또는 폼 필드)이 필요합니다.

---

## 1. Django (포트 8000)

### 1-1. 화면

| URL | 권한 | 설명 |
|---|---|---|
| `/` | 공개 | 도서 목록 (`?q=` 제목·부제·저자·도서 코드, 단어마다 한·영 동의어 포함(python→파이썬), 단어끼리 AND — 여러 코드는 쉼표·범위로 `D-021~D-023, D-090` 정확히 일치·입력 순서, `?difficulty=`, `?category=`) |
| `/books/<pk>/` | 공개 | 도서 상세 (비활성 도서는 404) |
| `/chat/` | 공개 | AI 챗봇 (비로그인은 익명 쿠키 `readme_anon`로 24시간 보관) |
| `/stats/` | 매니저 | 통계 |
| `/manage/` · `/manage/add/` · `/manage/<pk>/edit/` | 매니저 | 도서 관리 · 추가 · 수정 |
| `/pipeline/` | 매니저 | 데이터 관리 (수집·분류·임베딩 작업) |
| `/dev/` | 관리자 | 개발자. `#manage` 운영(모델 선택·점검, 서비스 상태, 스트리밍), `#benchmark/<results·run·cases·history>/<분야>` 벤치마크 |
| `/members/` · `/members/courses/` · `/members/usage/` | 관리자 | 계정 관리 · 교육과정 편집 · 개인별 AI 챗봇 사용량(토큰, `?period=today|7d|30d|all`) (`/accounts/manage/`, `/accounts/courses/`는 리다이렉트) |
| `/accounts/login/` | Discord 로그인 | 관리자 로그인 |
| `/accounts/onboarding/` | Discord 로그인 | 최초 가입 시 교육과정·기수 선택 |
| `/accounts/discord/login/` · `/accounts/discord/callback/` | 공개 | Discord OAuth2 (`?next=` 같은 사이트 경로만 허용) |
| `POST /accounts/logout/` | 로그인 | 전체 로그아웃 |
| `POST /accounts/admin-logout/` | 관리자 | 관리자 로그인만 해제 (Discord 로그인 유지) |

### 1-2. 챗봇 API (공개 — 소유자는 로그인 사용자 또는 익명 쿠키)

다른 소유자의 세션은 모든 API에서 **404**로 처리합니다.

#### GET `/chat/api/sessions/`
```json
{ "sessions": [{ "id": "uuid", "title": "장고 책 추천해줘", "last_active_at": "2026-12-08T10:00:00+09:00" }],
  "limit": 5, "authenticated": false }
```

#### GET `/chat/api/sessions/<uuid>/`
세션 + 메시지. assistant 메시지는 저장된 봉투에 **현재 도서 정보를 채워** 돌려줍니다 (삭제·비활성 도서 카드는 빠짐).
```json
{ "id": "uuid", "title": "...", "last_active_at": "...",
  "messages": [
    { "role": "user", "content": "장고 책 추천해줘" },
    { "role": "assistant", "content": "요약 텍스트", "envelope": { "schema_version": "rf-1", "intent": "specific_search", "format": "book_cards", "blocks": [ ... ] } }
  ] }
```

#### PATCH `/chat/api/sessions/<uuid>/`
`{"title": "새 이름"}` → 1~50자 (공백 정리). 마지막 대화 시각은 바뀌지 않음. 400 `invalid_title`.

#### DELETE `/chat/api/sessions/<uuid>/`
204.

#### POST `/chat/api/sessions/<uuid>/messages/`
세션 id는 클라이언트가 만든 UUID. 없으면 새 세션을 만듭니다 (첫 질문이 제목).
```json
// 요청
{ "message": "파이썬 입문서 추천해줘" }
// 200
{ "session": { "id": "uuid", "title": "...", "last_active_at": "..." },
  "reply": { "role": "assistant", "content": "...", "envelope": { ... } } }
```

| 상태 | `error` | 경우 |
|---|---|---|
| 400 | `bad_request` · `empty` · `too_long` | JSON 오류 · 빈 메시지 · 2,000자 초과 (`CHAT_MESSAGE_MAX_LENGTH`) |
| 404 | `not_found` | 다른 소유자의 세션 · 만료 |
| 409 | `session_limit` | 새 세션인데 소유자 세션이 `CHAT_MAX_SESSIONS`개 |
| 429 | `rate_limited` | `CHAT_RATE_PER_MINUTE`/`PER_DAY` 초과 (IP는 3배). `Retry-After` 헤더 |
| 502 | `model_error` | 모델 서버 연결 실패·오류·형식 이상 (새 세션은 만들지 않음) |
| 503 | `busy` | 모델 서버·LLM 429 |

직전 대화(최근 6개)와 직전 추천 도서는 **DB에서** 읽어 FastAPI로 넘깁니다 (클라이언트 값을 믿지 않음).

### 1-3. 통계 (매니저)

| URL | 응답 |
|---|---|
| GET `/stats/api/` | `{summary, cat_counts, stack_data, diff_counts, pub_top, heat_data}` (5분 캐시) |
| GET `/stats/books/?cat=웹 개발&tech=Spring` | `{books: [{id, title, difficulty}] (최대 50), total, tech}` |

### 1-4. 도서 관리 AJAX (매니저)

| URL | 요청 → 응답 |
|---|---|
| POST `/manage/scrape-url/` | `{url}` → `{status: "ok", data: {...}}` · `{status: "unsupported"}` (수집 대상 사이트 상세 링크만) · `{status: "error", message}` |
| POST `/manage/<pk>/apply-thumbnail/` | `{thumbnail_url}` → `{ok, saved}` |
| POST `/manage/<pk>/collect/` | `{force}` → `{ok, ...수집 결과}` |
| POST `/manage/sync-thumbnails/` | → `{ok, message, total}` (백그라운드, 진행 중이면 `ok: false`) |
| POST `/manage/<pk>/delete/` | 폼 제출 → `/manage/`로 302 |

### 1-5. 데이터 관리 파이프라인 (매니저)

작업 8종은 모두 같은 방식입니다: **run(POST) → `{job_id}` → stream(SSE) 구독 → 중단은 stop**.

| 작업 | run | stream | 대상 |
|---|---|---|---|
| 전체 파이프라인 | `/pipeline/run/` | `/pipeline/stream/<job_id>/` | 전체 BookList (수집 → 분류 → 임베딩, 3개 병렬) |
| 데이터 수집 | `/pipeline/collect/run/` | `/pipeline/collect/stream/<job_id>/` | 소개가 없는 도서 |
| 카테고리 분류 | `/pipeline/category/run/` | `/pipeline/category/stream/<job_id>/` | 소개가 있는 도서 → **미리보기** |
| 난이도 분류 | `/pipeline/classify/run/` | `/pipeline/classify/stream/<job_id>/` | 소개가 있는 도서 → **미리보기** |
| 임베딩 | `/pipeline/embed/run/` | `/pipeline/embed/stream/<job_id>/` | 소개가 있는 도서 |
| 연도 추출 | `/pipeline/year/run/` | `/pipeline/year/stream/<job_id>/` | 전체 |
| 수집 후보 검색 | `/pipeline/scrap/run/` (`{resume: true}`) | `/pipeline/scrap/stream/<job_id>/` | 후보가 없는 도서 (화면 버튼 없음) |

- run 응답: 200 `{job_id}` · 404 `{error}` (대상 없음) · 409 `{error}` (실행 중, body `{force: true}`로 다시 시작)
- POST `/pipeline/stop/<job_id>/` → `{ok: true}` · 404
- SSE 이벤트 (`data: {...}`, 30초마다 `: keepalive`). 형식 정의는 `data_pipeline/workers.py` 상단 주석

| type | 필드 |
|---|---|
| `start` | `total` (`skipped` — 수집 후보) |
| `progress` | `done, total, current` |
| `step` | `title, step` (전체 파이프라인) |
| `log` | `status: success\|error, title` + `messages` · `difficulty` · `categories` · `year` · `count` · `error` |
| `candidates` | `title, book_list_id, candidates` (전체 파이프라인, 후보 2개 이상) |
| `complete` / `preview` | `done, errors, total` (+ `results` — 분류 2종) |
| `cancelled` | `done, total` |
| `fatal` · `error` | `error` (`error`는 잘못된 job_id) |

분류 미리보기 반영:

| URL | 요청 → 응답 |
|---|---|
| POST `/pipeline/classify/apply/` | `{items: [{book_list_id, difficulty}]}` → `{ok, applied}` |
| POST `/pipeline/category/apply/` | `{items: [{book_list_id, categories: [이름]}]}` → `{ok, applied}` |

수집 후보 · 썸네일 · 통계 카드:

| URL | 요청 → 응답 |
|---|---|
| GET `/pipeline/books-list/?type=uncollected\|no_category\|no_difficulty\|no_embedding` | `{books: [{title, book_code, url}]}` (최대 200) |
| POST `/pipeline/candidates/search/` | `{book_list_id}` → `{candidates}` (화면에서 호출하지 않음) |
| POST `/pipeline/candidates/apply/` | `{book_list_id, href}` → `{ok, updated_fields}` |
| GET `/pipeline/scrap/candidates/` | `{groups: [{book_list_id, book_title, book_codes, candidates: [{id, title, subtitle, href, edition_info}]}]}` |
| POST `/pipeline/scrap/apply/` | `{book_list_id, href}` → `{ok, updated_fields}` (상세 수집 후 덮어쓰기, 후보 삭제) |
| POST `/pipeline/scrap/dismiss/` | `{book_list_id}` → `{ok, deleted}` |
| POST `/pipeline/scrap/reset/` | → `{ok, deleted}` |
| GET `/pipeline/thumbnails/scan/` | `{count, files}` (DB가 참조하지 않는 `thumbnails/` 파일) |
| POST `/pipeline/thumbnails/clean/` | `{deleted, failed, files}` |

### 1-6. 개발자 페이지 (관리자, 아니면 403)

| 요청 | 내용 |
|---|---|
| GET `/dev/api/catalog/` | 공급자별 모델 목록, 역할별 현재 모델, `streaming` |
| POST `/dev/api/settings/` | `{role, provider, model}` 또는 `{streaming}`. 모델은 응답을 확인한 뒤 저장. 도서 벡터와 호환되지 않는 임베딩은 409 |
| GET `/dev/api/status/` | `{services, models, next_check_at, alert_ready}` |
| POST `/dev/api/status/check/` | 지금 모델 점검 |
| GET·POST `/dev/api/benchmark/` | `?role=` 비교표·진행 중 작업 / `{role, models: [{provider, model}]}` 테스트 시작(202). 전체 흐름은 `{role: "flow", models: {analyzer, answer, embedding: {provider, model}}, question?}` |
| GET `/dev/api/benchmark/history/` | 지난 기록 전부 (최근 순, 20건씩) `?role=&q=모델 이름&page=` |
| GET·DELETE `/dev/api/benchmark/runs/<id>/` | 질문별 응답 `results: [{input, expected, output, ok, ms, error, nodes}]` / 기록 삭제 |
| GET `/dev/api/benchmark/books/` | 문항의 정답으로 고를 수 있는 도서 `{books: [{codes, title, author, difficulty, thumbnail}]}` |
| GET·POST `/dev/api/benchmark/cases/` | 문항 목록 / 추가 `{role, input, expected}` |
| PATCH·DELETE `/dev/api/benchmark/cases/<id>/` | 문항 수정 / 삭제 |
| GET `/dev/api/eval/` | 모델 평가: 질문 `cases`, 채점 설정 `settings`, 끝나지 않았거나 멈춘 실행 `jobs`. `?jobs=1`이면 `jobs`만 |
| POST `/dev/api/eval/cases/` · PATCH·DELETE `…/<id>/` | 질문 추가 · 수정 · 삭제 `{input, answers: {항목: [[같은 말, …], …]}, book_codes}`. PATCH는 보낸 항목만 바꾸고, 삭제는 `is_active: true`로 되돌릴 수 있음 |
| POST `/dev/api/eval/cases/bulk/` | 스프레드시트에서 복사한 표로 여러 질문 추가 `{text, columns}` → `{added, problems: [{line, input, reason}]}` |
| GET `/dev/api/eval/books/` | 정답으로 고를 수 있는 도서 (종 단위). `?q=`면 동의어까지 찾은 `ids`만 |
| GET `/dev/api/eval/analysis/` · `…/<id>/` | 질문 분석 결과: 모델 비교 `models`, 질문별 `cases` (`?run=`이면 그 모델만) · 질문 하나의 모든 응답 `rows`와 정답 밖 값 `extras`. 저장된 응답을 지금 정답으로 채점 |
| GET `/dev/api/eval/embedding/` · `…/<id>/` | 임베딩 결과: 모델 비교와 질문별 비율 · 질문 하나의 모델별 조회 순위. `?by=vector`(임베딩만) 또는 `rules`(규칙 적용). 목록의 `strip`은 순위마다 1 = 정답, 0 = 섞인 도서 |
| PATCH `/dev/api/eval/settings/` | 채점할 항목과 방식 `{columns, rules: {항목: "all" 또는 "any"}}` |
| POST `/dev/api/eval/runs/` | 평가 시작(202) `{analyzers, embeddings: [{provider, model}], reps}`. 분석 호출이 300건을 넘으면 409와 `confirm: {calls, seconds}` → `confirmed: true`로 다시 보냄 |
| POST `/dev/api/eval/runs/<id>/stop/` · `…/resume/` | 중지 · 이어서 실행 (받은 응답은 다시 요청하지 않음) |

채팅 스트리밍: 설정이 켜져 있고 메시지 전송 요청의 `Accept`가 `text/event-stream`이면 SSE로 응답합니다.
이벤트는 `stage`(analyze·search·compose) → `text`(첫 문단, 지금까지의 전체) → `done`(일괄 응답과 같은 `{session, reply}`) 또는 `error`.

---

## 2. FastAPI 모델 서버 (포트 8001, Django만 호출)

`INTERNAL_API_TOKEN`이 설정돼 있으면 `/health` 외 모든 요청에 `X-Internal-Token` 헤더가 같아야 합니다 (아니면 401).
호스트에는 `127.0.0.1:8001`로만 열려 있습니다.

#### POST `/chat/respond`
```json
// 요청 (Django가 DB에서 조립)
{ "message": "장고 책 추천해줘",
  "history": [{ "role": "user", "content": "..." }, { "role": "assistant", "content": "..." }],
  "exclude_book_list_ids": [12, 40],
  "pending": null }   // 직전 응답이 되묻기였으면 그 봉투의 pending을 그대로
// 200
{ "envelope": { "schema_version": "rf-1", "intent": "specific_search", "format": "book_cards", "blocks": [ ... ] },
  "question_type": "specific_search", "format": "book_cards",
  "summary": "대화 기록용 요약", "recommendations": [{ "book_list_id": 12, "score": 0.52, "rank": 1 }], "meta": {} }
```
- 블록에는 `book_list_id`만 들어 있고, 도서 표시 값은 Django가 채웁니다.
- 되묻기(`clarify`) 응답의 봉투에는 `pending`이 함께 옵니다. Django가 저장했다가 다음 요청에 돌려주며, 형식이 깨져 있으면 무시합니다.
- 429: LLM 공급자 레이트 리밋 또는 소유자별 제한(`CHAT_RATE_LIMIT`, 키는 `X-Owner-Key`).

#### POST `/embed/book`
`{book_list_id, title, description}` → `{book_list_id, status}` (`book_embeddings` upsert)

#### POST `/embed/classify`
`{title, description, reviews: []}` → `{difficulty}` (`입문`·`초급`·`중급`·`고급`, 실패 시 `중급`)

#### POST `/embed/classify-category`
`{title, description}` → `{categories: [이름]}` (DB `categories`에 있는 이름만, 실패 시 `IT 교양`)

#### POST `/chat/respond/stream`
`/chat/respond`와 같은 요청. NDJSON으로 `stage` · `text` · 마지막에 `final {data}` 또는 `error {status}`

#### `/models/*` (개발자 페이지용)
GET `catalog` · POST `check`(짧은 호출로 동작 확인) · POST `embed`(저장하지 않는 임베딩) · PUT `local`(로컬 모델 서버를 현재 선택에 맞춰 올리거나 내림) · POST `run`(분석기·분류기·답변을 지정 모델로 1회 실행. 분석기는 분석 전체 `analysis`, 모델이 낸 그대로 `raw`, `prompt_version`도 반환) · POST `flow`(질문 1개를 챗봇 전체 과정에 넣고 거친 노드별 결과 `nodes: [{node, provider, model, output, next, ms, error}]`와 `pending` 반환. 요청에 `pending`을 넣으면 되묻기의 답으로 이어 감) · POST `rank`(`{question, keywords, vector: [[book_list_id, 유사도], …]}` → 순위 규칙을 적용한 `{ranked}`)

#### GET `/health`
`{"status": "ok"}` — 인증 없음 (docker 헬스체크)
