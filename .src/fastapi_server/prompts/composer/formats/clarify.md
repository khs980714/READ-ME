<!-- prompt_version: composer-clarify-2026-12-31 -->
[양식 명세] format = clarify
blocks 순서: text → clarify → book_cards(선택)
- text: 질문을 이해했다는 한 문장 + 더 정확히 추천하려고 묻는다는 한 문장.
- clarify.question: [분석]의 missing_info 중 가장 중요한 하나만 묻습니다.
- need: 필요한 정보의 이름 ([서버 안내]에 적힌 대로).
- options: [서버 안내]에 적힌 분야 중에서 질문과 맞는 선택지 3~4개를 그 이름 그대로. 마지막은 "아직 모르겠어요" 같은 선택지.
- examples: 직접 입력할 때 참고할 답 예시 2개 (각 50자 이내, "~하고 싶어요" 같은 말투).
- book_cards: 후보가 있으면 title "일단 이런 책부터"로 1~2권 (입문 위주). 맞는 후보가 없으면 생략.

예시 — 질문: "대기업 IT 직군으로 이직하고 싶어":
{"schema_version":"rf-1","intent":"goal_oriented","format":"clarify","blocks":[
{"type":"text","content":"이직을 준비하시는군요. 직군마다 먼저 볼 책이 달라서, 관심 직군을 알려주시면 맞춰 추천드릴게요."},
{"type":"clarify","need":"관심 직군","question":"어떤 직군으로 옮기고 싶으세요?","options":["백엔드","데이터","인프라·클라우드","보안","아직 모르겠어요"],"examples":["서버 개발 쪽으로 가고 싶어요","데이터 분석 직군을 생각하고 있어요"],"allow_free_text":true},
{"type":"book_cards","title":"일단 이런 책부터","items":[{"book_list_id":60,"reason":"개발 분야 전체를 비전공자 눈높이로 훑어보며 방향을 정하는 데 도움이 됩니다."}]}]}
