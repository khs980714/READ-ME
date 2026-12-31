# 챗봇 응답 체인 (FastAPI)

> 최종 업데이트: 2026-12-08 · 설계 원문: [chatbot-design.md](chatbot-design.md)
> 옛 문서의 "6분류 · 단일 프롬프트 · 텍스트 응답" 구조는 2026-12-07에 아래 구조로 바뀌었습니다.

## 1. 한눈에

```
Django POST /chat/api/sessions/<id>/messages/
   │  (직전 대화 6개 · 직전 추천 id는 DB에서 읽음)
   ▼
FastAPI POST /chat/respond  ── routers/chat.py → chains/respond.py respond()
   │
   ├─ ① 정규화         chains/keywords.normalize_question
   ├─ ② 분석기 (LLM)   chains/query_analyzer.analyze_question → QueryAnalysis (schemas/analysis.py)
   │                    prompts/analyzer.md · intent 9종 · 키워드 · 지목 도서 · 수준 · 재질문 여부
   ├─ ③ 양식 고르기    formats/registry.pick_format  (intent → format)
   ├─ ④ 검색           chains/search.gather_candidates  (벡터 + 키워드 + 판차 정리)
   │                    db.py (pgvector HNSW, asyncio.to_thread)
   ├─ ⑤ 응답 만들기
   │     ├─ 서버 블록 (LLM 없음)  chains/server_blocks — out_of_scope · 결과 없음 · book_table · toc_full
   │     └─ 작성기 (LLM)          chains/composer.compose — prompts/composer/_common.md + formats/<format>.md
   │                                → JSON 블록 → sanitize (후보 밖 id 제거 · 블록 순서 강제 · 실패 시 재시도/대체 카드)
   └─ ⑥ 정리           recommendations(화면 순서 최대 10) · summary(대화 기록용) · meta(분석·시간·재시도)
   ▼
Django: 봉투 저장(chat_messages.blocks, id만) → 도서 표시 값 채움(books.services.book_cards_payload) → chatbot_blocks.js 렌더링
```

## 2. intent → format

| intent (분석기) | format | 만드는 곳 | 비고 |
|---|---|---|---|
| `specific_search` | `book_cards` | 작성기 | 기술·주제 추천 |
| `keyword_search` | `book_table` | 서버 | 키워드 일치 도서 표 (LLM 없음) |
| `level_based` | `level_ladder` | 작성기 | 입문 → 고급 단계 |
| `goal_oriented` | `roadmap` | 작성기 | 진로·목표. `stage_queries`(단계별 검색어)마다 따로 검색 |
| `career_certification` | `cert_kit` | 작성기 | 자격증·코딩테스트 (`retriever.is_certification_query`) |
| `book_detail` | `book_detail` | 작성기 | 같은 제목 다른 판이 있으면 notice 추가 |
| `toc_lookup` | `toc_match` / `toc_full` | 작성기 / 서버 | 책을 지목하면 DB 목차에서 직접 찾음 (`chains/toc.py`) |
| `compare` | `comparison` | 작성기 | |
| `out_of_scope` | `notice` | 서버 | |
| 넓은 질문 (`broad.decide`가 `group`) | `book_groups` | 서버 | "백엔드 책 있어?" → 갈래별 도서 묶음 (intent 값은 그대로) |
| (애매함) | `clarify` | 작성기 | 되묻기 |
| `specific_search`·`level_based` + `wants_order` | `roadmap` | 작성기 | "뭐부터·순서대로·로드맵" (되묻기 판단 다음, intent 값은 그대로) |

블록 순서·후보 수는 `formats/registry.py`의 `FORMATS`. 양식을 추가할 때는 `schemas/blocks.py` · `formats/registry.py` · `prompts/composer/formats/*.md` · `static/js/chatbot_blocks.js` 네 곳을 함께 고칩니다.

## 3. 검색 (chains/search.py)

- 질문 + 분석 키워드로 임베딩 → `db.vector_search` (intent별 임계값 `retriever.THRESHOLD_MAP`, `config.py`의 `RECOMMENDATION_THRESHOLD_*`)
- `keyword_search` intent는 제목 키워드 검색(`db.keyword_search`)으로 표를 만듦 (`book_table`)
- 같은 책의 여러 판은 최신판 위주로 정리 (`chains/editions.latest_editions`)
- "그거 말고 다른 거"(재질문·불만 신호)면 직전 추천 id 제외
- 수준별: 난이도 필터 후 부족하면 보완 / 자격증: 자격증 이름·시험 종류로 거름

### 넓은 질문 (chains/broad.py)

"백엔드", "AI"처럼 여러 갈래로 나뉘는 말만 있는 질문을 사전(`broad_topics.json`)으로 판단합니다.

- `find_topic`: 넓은 말을 찾음. 갈래 말(스프링, 장고)·`skip_terms`·시험 이름이 있으면 구체적인 질문이므로 평소처럼 답함
- `decide`: `ask`(되묻기) · `group`(갈래별로 나눠 보기) · `answer`(넓지만 바로 답). 목록 질문은 항상 `group`
- `group_books`: 라운지 책을 갈래에 넣음. **제목만** 비교하고(부제는 잡음이 많음) 제목이 같은 분권은 1종으로 셈. 10분 캐시
- `group`인데 책이 있는 갈래가 1개 이하면 나누지 않음. `answer`면 작성기에 한 갈래로 몰지 말라는 안내와 후속 질문 후보를 전달

## 4. 프롬프트

| 파일 | 용도 | 자리표시자 |
|---|---|---|
| `prompts/analyzer.md` | 분석기 | `{{levels}}` `{{categories}}` `{{intents}}` … `{{history}}` `{{question}}` |
| `prompts/composer/_common.md` + `formats/*.md` | 작성기 | 후보 목록·질문은 사용자 메시지로 (`composer.render_user_block`) |
| `prompts/classify/difficulty.md` · `category.md` | 데이터 파이프라인 분류 (`/embed/classify*`) | `{{levels}}` `{{categories}}` `{{title}}` … |

- 치환은 `chains/llm_json.render_prompt` — 한 번에 치환해서, 넣은 값 안의 `{{...}}`는 다시 바뀌지 않음 (프롬프트 주입 방지)
- 난이도·카테고리·intent 목록은 `constants.py` 하나에서 채움 (Django `BookList.Difficulty` · DB `categories` · `ChatMessage.QuestionType`과 같아야 함. 시작 시 카테고리 불일치 경고)

## 5. 확인 방법

```bash
# 단위 테스트 (블록 스키마·정리·프롬프트 치환)
docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_blocks
# 분석기 분류 정확도 (LLM 호출 — 대표 질문만: --tag star)
docker exec -w /app read-me-fastapi_server-1 python tests/run_classifier_test.py --tag star
```
