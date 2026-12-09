# ERD

> 최종 업데이트: 2026-12-08 — 실행 중인 DB에서 뽑았습니다. 컬럼 설명은 [schema.md](schema.md).
> [Mermaid](https://mermaid.js.org/) 문법 — GitHub, Notion, VSCode(Mermaid Preview)에서 렌더링됩니다.
> 실제 컬럼 이름이 Mermaid 예약어와 겹치지 않도록 `타입 이름` 순으로 적었습니다 (`vector`는 pgvector 2048차원).

```mermaid
erDiagram

    %% ── 도서 ──
    publishers {
        bigint id PK
        varchar name UK
        timestamptz created_at
    }
    authors {
        bigint id PK
        varchar name UK
        timestamptz created_at
    }
    categories {
        bigint id PK
        varchar name UK
        text description
        timestamptz created_at
    }
    book_list {
        bigint id PK
        varchar title
        text description
        varchar difficulty
        varchar thumbnail_url
        timestamptz created_at
        timestamptz updated_at
        bigint author_id FK
        bigint publisher_id FK
        text toc
        varchar edition
        smallint publication_year
        varchar thumbnail
        varchar subtitle
        varchar source_url
    }
    book_list_categories {
        bigint id PK
        bigint book_list_id FK
        bigint category_id FK
    }
    books {
        bigint id PK
        varchar book_code UK
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
        bigint book_list_id FK
    }

    %% ── 검색·수집 ──
    book_embeddings {
        bigint id PK
        bigint book_list_id FK,UK
        vector embedding
        timestamptz created_at
        timestamptz updated_at
    }
    scrap_candidates {
        bigint id PK
        varchar title
        varchar subtitle
        varchar href
        varchar edition_info
        timestamptz created_at
        bigint book_list_id FK
    }

    %% ── 계정 ──
    courses {
        bigint id PK
        varchar name UK
        boolean is_system
        timestamptz created_at
    }
    user_social_accounts {
        bigint id PK
        varchar provider
        varchar provider_user_id
        varchar username
        varchar display_name
        varchar avatar_hash
        timestamptz last_login_at
        timestamptz created_at
        timestamptz updated_at
        integer user_id FK
        varchar role
        smallint cohort
        bigint course_id FK
        boolean onboarding_done
    }

    %% ── 챗봇 ──
    chat_sessions {
        uuid id PK
        timestamptz created_at
        timestamptz last_active_at
        uuid anon_key
        varchar title
        integer user_id FK
    }
    chat_messages {
        bigint id PK
        varchar role
        text content
        varchar question_type
        timestamptz created_at
        uuid session_id FK
        jsonb blocks
    }
    chat_recommendations {
        bigint id PK
        float similarity_score
        smallint rank
        timestamptz created_at
        bigint book_id FK
        bigint message_id FK
    }
    chat_usage {
        bigint id PK
        date date
        int requests
        bigint input_tokens
        bigint output_tokens
        timestamptz updated_at
        int user_id FK
    }

    %% ── 관계 ──
    authors ||--o{ book_list : "저자"
    publishers ||--o{ book_list : "출판사"
    book_list ||--o{ books : "도서 코드"
    book_list ||--o{ book_list_categories : ""
    categories ||--o{ book_list_categories : ""
    book_list ||--o| book_embeddings : "임베딩 1:1"
    book_list ||--o{ scrap_candidates : "수집 후보"
    auth_user ||--o{ user_social_accounts : "Discord"
    courses ||--o{ user_social_accounts : "교육과정"
    auth_user ||--o{ chat_sessions : "로그인 소유자"
    chat_sessions ||--o{ chat_messages : ""
    chat_messages ||--o{ chat_recommendations : ""
    books ||--o{ chat_recommendations : "추천 도서"
    auth_user ||--o{ chat_usage : "챗봇 사용량"
```

## 관계 요약

| 관계 | 설명 |
|---|---|
| `book_list` 1 : N `books` | 같은 책의 여러 도서 코드(D-001…)를 하나의 도서 정보로 묶음 |
| `book_list` N : M `categories` | `book_list_categories` (LLM 분류 1~3개) |
| `book_list` 1 : 1 `book_embeddings` | 임베딩은 도서 정보 단위 (Django에서 CASCADE) |
| `book_list` 1 : N `scrap_candidates` | 외부 도서 사이트 검색 후보 (선택·건너뜀 시 삭제) |
| `auth_user` 1 : 1 `user_social_accounts` | Discord 계정 · 역할 · 교육과정 · 기수 |
| `chat_sessions` → `auth_user` 또는 `anon_key` | 소유자 (로그인 / 비로그인 쿠키) |
| `chat_messages` 1 : N `chat_recommendations` → `books` | 응답에서 추천한 도서 (도서 코드 단위, 대표 코드 1개) |
