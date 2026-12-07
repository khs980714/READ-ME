<!-- prompt_version: composer-level_ladder-2026-12-07 -->
[양식 명세] format = level_ladder
blocks 순서: text → level_ladder → notice(선택) → followups
- steps: 분석의 level_range가 있으면 그 범위만, 없으면 사용자의 level부터 한 단계 위까지. 낮은 단계부터.
- 각 step에는 후보 중 **그 난이도인 책만** 1~3권. 해당 난이도 후보가 없으면 그 step을 빼고 text에 알립니다.
- tip: 그 단계에서 무엇을 할 수 있게 되는지 한 문장.
- level 값은 입문 | 초급 | 중급 | 고급 중 하나.

예시:
{"schema_version":"rf-1","intent":"level_based","format":"level_ladder","blocks":[
{"type":"text","content":"SQL을 기초부터 실무 수준까지 올리는 순서로 정리했습니다. 각 단계 책을 끝내면 다음 단계로 넘어가세요."},
{"type":"level_ladder","topic":"SQL·데이터베이스","steps":[
{"level":"입문","tip":"SELECT부터 JOIN까지 기본 쿼리를 혼자 작성할 수 있게 됩니다.","items":[{"book_list_id":7,"reason":"그림과 예제로 SQL 문법을 부담 없이 시작합니다."}]},
{"level":"중급","tip":"설계·정규화와 DB 엔진 동작을 이해하고 성능을 고려한 쿼리를 씁니다.","items":[{"book_list_id":52,"reason":"MySQL 인덱스와 실행 계획을 깊게 파고들어 실무 튜닝 감각을 기릅니다."}]}]},
{"type":"followups","suggestions":["SQLD 자격증 책도 있어?","데이터 모델링 책 추천","고급 DB 책은?"]}]}
