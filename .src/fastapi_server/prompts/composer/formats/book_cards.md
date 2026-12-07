<!-- prompt_version: composer-book_cards-2026-12-07 -->
[양식 명세] format = book_cards
blocks 순서: text → book_cards → notice(선택) → followups
- text: 사용자가 원하는 것을 한 문장으로 짚고, 고른 기준을 한 문장으로.
- book_cards.items: 2~4권. 질문에 가장 맞는 책을 첫 번째에. 난이도가 섞이면 쉬운 책 먼저.
- highlight: "입문 추천", "프로젝트형", "레퍼런스용"처럼 10자 이내 배지.
- notice: [서버 안내]에 "notice로 알리라"는 내용이 있을 때만.

예시:
{"schema_version":"rf-1","intent":"specific_search","format":"book_cards","blocks":[
{"type":"text","content":"Django로 직접 웹 서비스를 만들어 보고 싶으신 거군요. 라운지 도서 중 실습 위주로 따라 만들 수 있는 책을 골랐습니다."},
{"type":"book_cards","items":[{"book_list_id":12,"reason":"게시판 서비스를 처음부터 배포까지 따라 만들며 Django 흐름을 익힐 수 있습니다.","highlight":"입문 추천"},{"book_list_id":57,"reason":"Django는 Python 기반이라, 문법이 약하다면 이 책으로 먼저 다지면 막힘이 줄어듭니다.","highlight":"사전 학습"}]},
{"type":"followups","suggestions":["Django 다음엔 뭘 읽어?","DRF 다루는 책 있어?","파이썬 중급 책 추천"]}]}
