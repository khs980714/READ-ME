# 계정 · 권한 · 채팅 저장 — 현재 구현 요약

> 정리: 2026-12-08 · 기준 브랜치 `feature/new-ai-chatbot`
> 아래 설계 메모를 하나로 합친 문서입니다 (원본은 로컬 작업 폴더에만 있음).
> - `chat-server-storage-db-design.md` (채팅 서버 저장 + Discord 로그인 DB 설계, 2026-12-03)
> - `account-manage-feasibility.md` (계정 관리 URL·필터 검토, 2026-12-04 → 구현 완료)
> - `chatbot-prototype-architecture.md` (localStorage 프로토타입 → 서버 저장으로 대체되어 폐기)
>
> **코드가 기준입니다.** 이 문서와 코드가 다르면 코드를 따르고 이 문서를 고칩니다.

---

## 1. 테이블

| 테이블 | 앱 | 핵심 컬럼 / 제약 |
|---|---|---|
| `auth_user` | Django 기본 | Discord 사용자는 `username = discord_{id}`, 비밀번호 사용 불가. 관리자 계정만 `is_staff` |
| `user_social_accounts` | accounts | `provider`·`provider_user_id`(UNIQUE 쌍), `username`, `display_name`, `avatar_hash`, `role`(`manager`/`student`), `course_id`(FK, PROTECT), `cohort` |
| `courses` | accounts | `name` UNIQUE, `is_system`(시스템 과정 `매니저`) |
| `chat_sessions` | chat | `user_id` **또는** `anon_key` (둘 다 있으면 CHECK 위반), `title`, `last_active_at`(메시지 저장 시에만 갱신) |
| `chat_messages` | chat | `role`, `content`, `question_type`(분석기 intent 9종), `blocks`(응답 봉투 JSON). 인덱스 `(session_id, created_at)` |
| `chat_recommendations` | chat | assistant 메시지별 추천 도서 |
| `chat_usage` | chat | 사용자·날짜별 LLM 토큰 누적 (`user_id` NULL = 비로그인 합계). 세션을 지워도 남음. UNIQUE `(user_id, date)` |

설계 판단 요약
- Custom User 모델로 바꾸지 않고 연결 테이블(`user_social_accounts`)을 둔다.
- Discord access/refresh token은 저장하지 않는다. scope는 `identify`만 쓰고 이메일은 수집하지 않는다.
- django-allauth는 쓰지 않는다. OAuth는 `accounts/services.py`에서 `requests`로 직접 처리한다.

## 2. 인증 · 역할

| 역할 | 얻는 방법 | 접근 범위 |
|---|---|---|
| 관리자 | `.env` `ADMIN_DISCORD_USERNAMES`에 있는 Discord 계정 **+** `/accounts/login/`에서 is_staff 계정 로그인 | 전체 + 계정 관리 + Django Admin |
| 매니저 | 계정 관리에서 관리자가 지정 | 계정 관리·Django Admin을 뺀 전부 (통계·도서 관리·데이터 관리) |
| 수강생 | Discord 첫 로그인 시 기본값 | 도서 목록·상세, AI 챗봇 |
| 비로그인 | — | 도서 목록·상세, AI 챗봇 |

- `accounts/middleware.py`가 요청마다 `request.role`을 계산한다. 권한 검사는 `accounts/roles.py`의 `manager_required` / `admin_required` 데코레이터로 한다.
- 기본 신원은 항상 Discord 사용자다 (`request.user`). 채팅 소유자도 Discord 계정이다. `/admin/`에서만 `request.user`를 관리자 계정으로 바꾼다.
- 관리자 쿠키 `readme_admin`: Discord 사용자 ID와 관리자 계정 ID를 함께 서명한다. 수명 60분이고 활동하면 연장되며, 30분 동안 활동이 없으면 관리자 로그인만 풀린다.
- 로그아웃: "관리자 로그아웃"은 `readme_admin`만 지운다. "로그아웃"은 Discord 쿠키와 관리자 쿠키를 모두 지운다. 브라우저를 닫으면 로그아웃된다 (`SESSION_EXPIRE_AT_BROWSER_CLOSE`).
- Discord 로그인 실패 처리: 사용자가 취소했거나 state가 맞지 않으면 홈으로 보낸다. Discord API 오류는 502, 환경 변수 미설정은 503으로 응답한다. `next`는 같은 호스트의 경로만 허용한다.
- `DISCORD_REDIRECT_URI`는 쉼표로 여러 개를 쓸 수 있다 (localhost, 사설 IP 등).

## 3. 교육과정 · 기수 · 계정 관리

- 계정 관리 `/members/`, 교육과정 편집 `/members/courses/`, 챗봇 사용량 `/members/usage/` (관리자 전용). 예전 주소 `/accounts/manage/`로 들어오면 새 주소로 리다이렉트한다. `/manage/`는 도서 관리가 쓰고 있어서 쓰지 않았다.
- 체크박스로 여러 명을 골라 교육과정과 기수(1~999)를 한 번에 배정한다. 매니저는 배정 대상에서 빠진다.
- 필터: 교육과정(미지정 포함) · 기수 · 역할. 필터를 바꾸면 페이지를 새로 불러오지 않고 fetch 결과로 목록만 바꾼다 (`history.pushState`).
- 역할을 매니저로 바꾸면 교육과정 `매니저` · 기수 `0`이 된다. 기존 과정이 있던 사용자는 재확인 배너를 거친다. 매니저를 수강생으로 바꾸면 교육과정을 비우고, 다음 접속 때 본인이 고른다.
- 교육과정이 없는 수강생은 `/accounts/onboarding/`에서 과정과 기수를 정해야 이용할 수 있다. "미지정"도 고를 수 있다. 관리자 로그인 상태는 예외다.
- 역할·교육과정은 Django Admin에서 읽기 전용이다. 규칙은 `accounts/services.py` 한 곳에서만 적용한다.

## 4. 채팅 저장 · 보존 정책

| 규칙 | 로그인 | 비로그인 |
|---|---|---|
| 소유자 식별 | `user_id` | 쿠키 `readme_anon`(UUID). 첫 메시지 때 발급하고 보낼 때마다 24시간 연장 |
| 세션 개수 | 최대 `CHAT_MAX_SESSIONS`(5) | 동일 |
| 자동 삭제 | 마지막 대화 후 `CHAT_USER_TTL`(183일) | 마지막 대화 후 `CHAT_ANON_TTL`(24시간) |
| 사용량 제한 | `CHAT_RATE_PER_MINUTE` / `CHAT_RATE_PER_DAY` | 동일 (IP 기준은 3배) |

- 5개를 넘으면 새 채팅 생성을 막는다 (409 `session_limit`). 오래된 채팅을 몰래 지우지 않는다. 동시에 들어온 요청은 소유자 단위 advisory lock으로 한 번에 하나씩 센다.
- 삭제는 `purge_inactive_chats` 커맨드(docker `chat_purge` 서비스가 1시간마다 실행)와, 목록·열람 때 하는 지연 정리 두 곳에서 한다.
- 익명 채팅은 로그인해도 계정으로 옮기지 않는다.
- localStorage를 쓰지 않는 이유: 만료 시각을 보장할 수 없다 (Safari ITP는 7일, 사이트 데이터를 지우면 바로 삭제, 다른 origin에서는 안 보임). 채팅 메시지는 어차피 서버를 거친다.

**API** (`chat/urls.py`)

| 메서드 · 경로 | 동작 |
|---|---|
| `GET /chat/api/sessions/` | 목록 `{sessions, limit, authenticated}` |
| `GET /chat/api/sessions/<uuid>/` | 열람 (메시지 + 블록) / 404 |
| `PATCH /chat/api/sessions/<uuid>/` | 제목 변경 |
| `DELETE /chat/api/sessions/<uuid>/` | 삭제 204 |
| `POST /chat/api/sessions/<uuid>/messages/` | 전송 → FastAPI `/chat/respond` 호출 → 블록 봉투 저장 / 400·404·409·429 |

모든 조회에 소유자 조건을 건다. 다른 사람의 세션 UUID를 알아도 열 수 없다 (IDOR 방지).

## 5. 남은 결정

- 구 `/chat/old` 세션(소유자 없음) 126개(메시지 424, 추천 1,047)를 지울지 → 결정 대기
