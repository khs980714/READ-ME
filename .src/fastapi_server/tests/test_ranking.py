"""제목 일치 순위 조정 (DB·LLM 불필요).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_ranking -v
"""

import unittest

from tests.test_broad import BuiltinSynonyms

from chains.ranking import rerank, title_ratio, topic_keywords


class RankingTest(BuiltinSynonyms):
    def books(self, titles):
        return {i: {"title": titles.get(i, "다른 책")} for i in range(1, 41)}

    def test_full_match_moves_24_to_8(self):
        order = [i for i, _ in rerank(range(1, 41), self.books({24: "파이썬 웹"}), ["Python"])]
        self.assertEqual(order.index(24) + 1, 8)
        self.assertEqual(order[:7], list(range(1, 8)))      # 제목에 없는 책은 순서를 유지

    def test_half_match_moves_16_to_8(self):
        order = [i for i, _ in rerank(range(1, 41), self.books({16: "Do it! 장고"}), ["Django", "Redis"])]
        self.assertEqual(order.index(16) + 1, 8)

    def test_words_and_synonyms(self):
        self.assertEqual(title_ratio({"title": "모던 자바스크립트"}, ["Java"]), 0.0)
        self.assertEqual(title_ratio({"title": "책", "subtitle": "쿠버네티스 입문"}, ["k8s"]), 1.0)
        self.assertEqual(topic_keywords(["Python", "입문", "기초 문법", "Python"]), ["Python"])

    def test_no_keywords_keeps_order(self):
        self.assertEqual([i for i, _ in rerank([3, 1, 2], {}, ["입문"])], [3, 1, 2])


if __name__ == "__main__":
    unittest.main()
