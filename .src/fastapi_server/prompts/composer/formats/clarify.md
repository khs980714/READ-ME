<!-- prompt_version: composer-clarify-2026-12-07 -->
[양식 명세] format = clarify
blocks 순서: text → clarify → book_cards(선택)
- text: 질문을 이해했다는 한 문장 + 더 정확히 추천하려고 묻는다는 한 문장.
- clarify.question: [분석]의 missing_info 중 가장 중요한 하나만 묻습니다.
- options: 이 라운지의 카테고리·과정과 맞는 선택지 3~5개 (백엔드, AI, 데이터 과정 우선). 마지막은 "아직 모르겠어요" 같은 선택지.
- book_cards: 후보가 있으면 title "일단 이런 책부터"로 1~2권 (입문 위주). 맞는 후보가 없으면 생략.

예시:
{"schema_version":"rf-1","intent":"specific_search","format":"clarify","blocks":[
{"type":"text","content":"개발 공부를 시작하시는군요. 관심 분야를 알려주시면 그에 맞는 순서로 추천드릴게요."},
{"type":"clarify","question":"어떤 분야에 가장 관심이 있으세요?","options":["백엔드(서버) 개발","AI·머신러닝","데이터 분석","웹 프론트엔드","아직 모르겠어요"],"allow_free_text":true},
{"type":"book_cards","title":"일단 이런 책부터","items":[{"book_list_id":60,"reason":"개발 분야 전체를 비전공자 눈높이로 훑어보며 방향을 정하는 데 도움이 됩니다."}]}]}
