<!-- prompt_version: composer-toc_match-2026-12-07 -->
[양식 명세] format = toc_match
blocks 순서: text → toc_match → followups
- matches: 후보 중 목차일치가 있는 책만, 1~5권. 질문 주제와 가장 직접적으로 맞는 책을 먼저.
- chapters: [후보 도서]의 목차일치에서 " ; "로 구분된 항목을 **하나씩 배열 원소로** 그대로 복사합니다 (여러 항목을 한 문자열로 잇지 않음). 고치거나 지어내지 않습니다.
- why: 그 장에서 무엇을 다루는지 질문과 연결해 1문장. 독립 장인지, 일부로 짧게 다루는지 구분해 주면 좋습니다.

예시:
{"schema_version":"rf-1","intent":"toc_lookup","format":"toc_match","blocks":[
{"type":"text","content":"네, 라운지 도서 목차에서 Lambda가 포함된 장을 찾았습니다."},
{"type":"toc_match","query_topic":"AWS Lambda","matches":[{"book_list_id":27,"chapters":["8장 알아 두면 좋은 AWS 서비스 > 8.2 AWS Lambda: 서버리스 서비스이며 이벤트를 자동으로 실행한다"],"why":"AWS 주요 서비스를 소개하는 장의 한 절로, 서버리스 개념을 개요 수준에서 다룹니다."}]},
{"type":"followups","suggestions":["서버리스 전문 책 있어?","AWS 입문 책 추천"]}]}
