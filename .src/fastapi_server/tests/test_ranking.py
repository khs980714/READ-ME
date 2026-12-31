"""제목 일치 순위 조정 (DB·LLM 불필요).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_ranking -v
"""

import unittest

from tests.test_broad import BuiltinSynonyms

from chains.concepts import concept_terms, keyword_groups
from chains.ranking import rerank, title_ratio, topic_keywords
from chains.retriever import filter_by_exam


class RankingTest(BuiltinSynonyms):
    def books(self, titles):
        return {i: {"title": titles.get(i, "다른 책")} for i in range(1, 41)}

    def test_full_match_moves_32_to_8(self):
        order = [i for i, _ in rerank(range(1, 41), self.books({32: "파이썬 웹"}), keyword_groups("", ["Python"]))]
        self.assertEqual(order.index(32) + 1, 8)
        self.assertEqual(order[:7], list(range(1, 8)))      # 제목에 없는 책은 순서를 유지

    def test_half_match_moves_20_to_8(self):
        order = [i for i, _ in rerank(range(1, 41), self.books({20: "Do it! 장고"}), keyword_groups("", ["Django", "Redis"]))]
        self.assertEqual(order.index(20) + 1, 8)

    def test_words_and_synonyms(self):
        self.assertEqual(title_ratio({"title": "모던 자바스크립트"}, keyword_groups("", ["Java"])), 0.0)
        self.assertEqual(title_ratio({"title": "책", "subtitle": "쿠버네티스 입문"}, keyword_groups("", ["k8s"])), 1.0)
        self.assertEqual(topic_keywords(["Python", "입문", "기초 문법", "Python"]), ["Python"])

    def test_no_keywords_keeps_order(self):
        self.assertEqual([i for i, _ in rerank([3, 1, 2], {}, keyword_groups("입문", ["입문"]))], [3, 1, 2])

    def test_concepts_are_one_way(self):
        good = keyword_groups("좋은 코드 작성법과 리팩토링", ["좋은 코드", "리팩토링"])
        self.assertEqual(title_ratio({"title": "Clean Code 클린 코드"}, good), 1.0)
        self.assertEqual(concept_terms("클린 코드 책"), [])
        # 분석기가 키워드로 뽑지 않아도 질문에 있으면 묶음을 만듦
        self.assertEqual(title_ratio({"title": "사장님 몰래 하는 유니티"}, keyword_groups("게임 만들고 싶어", [])), 1.0)

    def test_other_exams_are_excluded(self):
        books = [{"book_list_id": i, "title": t} for i, t in enumerate(
            ["2026 이기적 SQLD", "ADsP 데이터 분석 준전문가", "정보처리기사 필기", "SQL 첫걸음"])]
        self.assertEqual([b["book_list_id"] for b in filter_by_exam("SQLD", books)], [0, 3])
        self.assertEqual(filter_by_exam("리눅스마스터", books), [])
        self.assertEqual([b["book_list_id"] for b in filter_by_exam("정보처리기사", books + [{"book_list_id": 9, "title": "정보처리산업기사 실기"}])], [2, 3])


if __name__ == "__main__":
    unittest.main()
