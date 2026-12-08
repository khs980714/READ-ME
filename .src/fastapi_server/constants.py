"""도서 도메인 공용 상수 — FastAPI 쪽의 유일한 기준.

Django 쪽 기준은 다음과 같습니다. 값을 바꿀 때는 두 곳을 함께 고칩니다.
  - 난이도: books.models.BookList.Difficulty
  - 카테고리: DB categories 테이블 (서버 시작 시 main._verify_categories가 이 목록과 비교)
  - intent: chat.models.ChatMessage.QuestionType
"""

# 난이도 (낮은 → 높은 순서. 순서 자체가 의미를 가짐)
LEVELS: tuple[str, ...] = ("입문", "초급", "중급", "고급")

# 라운지 도서 카테고리 13개 (DB categories 테이블 기준)
CATEGORIES: tuple[str, ...] = (
    "보안", "취업", "자격증", "데이터베이스", "소프트웨어 공학", "프로그래밍 언어",
    "인공지능·데이터", "자료구조·알고리즘", "모바일 개발", "컴퓨터 과학", "웹 개발",
    "DevOps·클라우드", "IT 교양",
)

# 질문 분석기 intent 9종
INTENTS: tuple[str, ...] = (
    "keyword_search", "specific_search", "level_based", "goal_oriented",
    "career_certification", "book_detail", "toc_lookup", "compare", "out_of_scope",
)
