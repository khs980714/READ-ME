"""제목 일치 순위 조정 (DB·LLM 불필요).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_ranking -v
"""

import asyncio
import unittest
from unittest import mock

from tests.test_broad import BuiltinSynonyms

from chains.concepts import concept_terms, keyword_groups
from chains.ranking import rerank, title_ratio, topic_keywords
from chains.retriever import filter_by_exam
from schemas.analysis import QueryAnalysis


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


class FillTest(BuiltinSynonyms):
    """제목이 맞는데 유사도 기준에 못 미친 책을 남은 자리에 채움 (DB·임베딩 mock)."""

    BOOKS = {  # id → (제목, 부제, 난이도, 유사도)
        1: ("파이썬 웹 프로그래밍", "Django(장고)로 배우는 웹 개발", "중급", 0.47),
        2: ("Do it! 점프 투 장고", "", "입문", 0.31),
        3: ("장고 옛날이야기", "", "중급", 0.10),          # 제목만 맞고 질문과 먼 책
        4: ("예제로 배우는 Vue.js", "Django 연동까지", "중급", 0.30),   # 부제에만 있음
        5: ("혼자 공부하는 파이썬", "", "입문", 0.36),
    }

    def run_search(self, func, a, exclude=(), limit=8):
        from chains import search
        ranked = sorted(self.BOOKS, key=lambda i: -self.BOOKS[i][3])

        async def vector_search(emb, threshold, n, difficulty=None, is_cert=False, category=None):
            return [{"book_list_id": i, "title": self.BOOKS[i][0], "score": self.BOOKS[i][3]} for i in ranked
                    if self.BOOKS[i][3] >= threshold and difficulty in (None, self.BOOKS[i][2])][:n]

        async def keyword_search(term):
            return [i for i, b in self.BOOKS.items() if term.lower() in f"{b[0]} {b[1]}".lower()]

        async def context(ids, **kw):
            return {i: {"book_list_id": i, "title": self.BOOKS[i][0], "subtitle": self.BOOKS[i][1], "edition": "", "categories": [],
                        "difficulty": self.BOOKS[i][2], "publication_year": 2024, "description": "", "copies": 1} for i in ids}

        with mock.patch.multiple(search, vector_search=vector_search, keyword_search=keyword_search, fetch_book_context=context,
                                 get_embeddings=mock.AsyncMock(return_value=[0.0]),
                                 THRESHOLD_MAP={**search.THRESHOLD_MAP, "specific_search": 0.34, "level_based": 0.34}):
            res = asyncio.run(func(search)("q", a, set(exclude), limit))
        return [c["book_list_id"] for c in res.candidates]

    def test_specific(self):
        a = QueryAnalysis(intent="specific_search", keywords=["Django"])
        run = lambda **kw: self.run_search(lambda s: s._specific, a, **kw)      # noqa: E731
        self.assertEqual(run(), [1, 5, 2])                  # 찾은 순서는 그대로, 점프 투 장고만 뒤에
        self.assertEqual(run(limit=2), [1, 5])              # 자리가 없으면 채우지 않음
        self.assertEqual(run(exclude=[2]), [1, 5])          # "그거 말고"로 뺀 책은 되살리지 않음

    def test_most_specific_keyword(self):
        """키워드가 여럿이면 책이 적은 쪽(장고 2권 < 파이썬 3권)으로 채움."""
        a = QueryAnalysis(intent="specific_search", keywords=["Python", "Django"])
        with mock.patch.object(self, "BOOKS", {**self.BOOKS, 6: ("파이썬 코딩의 기술", "", "중급", 0.29)}):
            self.assertEqual(self.run_search(lambda s: s._specific, a), [1, 5, 2])

    def test_level(self):
        a = QueryAnalysis(intent="level_based", level="입문", keywords=["Django"])
        self.assertEqual(self.run_search(lambda s: s._level, a, limit=12), [5, 2])

    def test_exam_books_are_all_found(self):
        """다른 시험 책이 상위를 차지해도 물어본 시험 책은 모두 담음."""
        a = QueryAnalysis(intent="career_certification", keywords=["SQLD"])
        books = {1: ("이기적 SQLD", "", "입문", 0.6), 2: ("ADsP 데이터분석 준전문가", "", "입문", 0.5), 3: ("유선배 SQLD 과외노트", "", "입문", 0.05)}
        with mock.patch.object(self, "BOOKS", books):
            self.assertEqual(self.run_search(lambda s: s._cert, a, limit=2), [1, 3])

if __name__ == "__main__":
    unittest.main()
