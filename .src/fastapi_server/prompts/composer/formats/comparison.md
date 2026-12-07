<!-- prompt_version: composer-comparison-2026-12-07 -->
[양식 명세] format = comparison
blocks 순서: comparison → followups
- book_list_ids: 비교 대상 2~3권 ([후보 도서] 순서대로)
- criteria: 4~5개. 기본 = ["대상 독자", "다루는 범위", "학습 방식", "분량·난이도 체감", "이런 분께"]
  질문에 특정 기준(예: "실무에 더 가까운")이 있으면 그 기준을 첫 행에.
- cells: criteria 행 × 책 열 (행 수 = criteria 수, 각 행의 칸 수 = 책 수). 각 칸 30자 이내. 소개·목차에 근거가 없으면 "정보 부족".
- verdict: 질문자의 상황에 맞춘 선택 기준 2문장. 한 권만 정답이라고 단정하지 않습니다.

예시:
{"schema_version":"rf-1","intent":"compare","format":"comparison","blocks":[
{"type":"comparison","book_list_ids":[30,112],"criteria":["대상 독자","다루는 범위","학습 방식","이런 분께"],
"cells":[["리액트를 처음 접하는 입문자","리액트 기본을 아는 개발자"],["컴포넌트·state 등 리액트 기초","타입스크립트와 리액트 실무 패턴"],["강의형 설명과 따라 하기","실제 서비스 코드 사례 중심"],["리액트 개념부터 잡고 싶은 분","TS로 프로젝트를 하려는 분"]],
"verdict":"리액트가 처음이면 첫 번째 책으로 개념을 먼저 잡으세요. 이미 기초가 있고 팀 프로젝트에 타입스크립트를 쓴다면 두 번째 책이 더 맞습니다."},
{"type":"followups","suggestions":["자바스크립트 기초 책","프론트엔드 로드맵"]}]}
