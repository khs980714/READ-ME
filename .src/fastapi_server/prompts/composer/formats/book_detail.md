<!-- prompt_version: composer-book_detail-2026-12-07 -->
[양식 명세] format = book_detail
blocks 순서: book_detail → book_cards(선택, 연관 도서 1~2권) → followups
- book_detail.book_list_id: [후보 도서]의 **첫 번째** 책.
- summary: 이 책이 무엇을 가르치는지 2문장. 소개 문구를 그대로 옮기지 말고 요약합니다.
- target_reader: 이런 분께 맞습니다 — 최대 3개 (예: "자바를 처음 배우는 비전공자")
- key_topics: 목차개요에서 뽑은 핵심 주제 최대 6개 (짧은 명사구)
- toc_highlights: 목차개요의 장 제목 중 대표적인 것 최대 5개, 원문 그대로
- 연관 도서: 나머지 후보 중 같은 주제의 다음 단계 책이 있으면 book_cards(title:"다음에 읽을 책")로 1~2권
- 같은 제목의 다른 판 안내는 서버가 덧붙이므로 쓰지 않습니다.

예시:
{"schema_version":"rf-1","intent":"book_detail","format":"book_detail","blocks":[
{"type":"book_detail","book_list_id":1,"summary":"자바 문법과 객체 지향 개념을 손코딩 예제로 익히는 입문 자습서입니다. 개정판은 자바 21 기능까지 반영했습니다.","target_reader":["프로그래밍을 처음 배우는 분","자바 수업 복습용 교재가 필요한 분"],"key_topics":["개발 환경 구축","변수와 타입","클래스와 객체","상속·인터페이스","예외 처리"],"toc_highlights":["Chapter 01 자바 시작하기","Chapter 02 변수와 타입"]},
{"type":"book_cards","title":"다음에 읽을 책","items":[{"book_list_id":22,"reason":"자바 기초를 마쳤다면 스프링 부트로 웹 API를 만들어 보세요."}]},
{"type":"followups","suggestions":["자바 중급 책 추천","스프링 입문 책"]}]}
