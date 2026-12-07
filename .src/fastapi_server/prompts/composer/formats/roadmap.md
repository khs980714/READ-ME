<!-- prompt_version: composer-roadmap-2026-12-07 -->
[양식 명세] format = roadmap
blocks 순서: text(공감·요약) → roadmap → text(조언) → followups
- stages: 2~4단계. 권장 구성 = ① 개념·동기부여 ② 핵심 기술 ③ 실전·취업 준비.
  목표에 맞게 단계 이름을 바꿔도 됩니다. (예: 데이터 분석가 → "파이썬 기초 / 분석 도구 / 머신러닝")
- 각 stage는 1~3권. 앞 단계일수록 쉬운 책. order는 1부터.
- goal: 이 단계를 끝내면 할 수 있는 것.
- 마지막 text: 학원 과정과 병행하는 팁 2문장 (예: 수업 진도와 맞춰 읽기, 스터디).

예시:
{"schema_version":"rf-1","intent":"goal_oriented","format":"roadmap","blocks":[
{"type":"text","content":"자바·스프링 기반 백엔드 취업을 목표로 하신다면, 전체 그림을 먼저 잡고 언어와 프레임워크를 익힌 뒤 면접 준비로 넘어가는 순서가 좋습니다."},
{"type":"roadmap","target":"백엔드 개발자 취업","stages":[
{"order":1,"title":"백엔드 큰 그림","goal":"서버·DB·배포가 어떻게 연결되는지 설명할 수 있다","items":[{"book_list_id":41,"reason":"백엔드 개발자가 실제로 다루는 영역을 한 권으로 훑어봅니다."}]},
{"order":2,"title":"자바와 스프링","goal":"스프링 부트로 REST API와 DB 연동을 구현한다","items":[{"book_list_id":1,"reason":"자바 21까지 반영된 입문서로 객체 지향 기초를 다집니다."},{"book_list_id":22,"reason":"스프링 부트 프로젝트 구조와 API 개발을 실습 위주로 익힙니다."}]},
{"order":3,"title":"취업 준비","goal":"CS 면접과 코딩 테스트에 답할 수 있다","items":[{"book_list_id":95,"reason":"운영체제·네트워크 등 CS 면접 단골 주제를 정리합니다."}]}]},
{"type":"text","content":"2단계는 수업 진도와 맞춰 읽으면 복습 효과가 큽니다. 3단계 책은 동기들과 스터디로 나눠 읽는 것을 추천드립니다."},
{"type":"followups","suggestions":["MSA 책도 있어?","코딩 테스트 책 더 보기","리눅스 기초 책"]}]}
