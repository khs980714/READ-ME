"""응답 블록 검증·정리, 목차 분할, 양식 선택 단위 테스트 (DB·LLM 불필요).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_blocks -v
"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from chains.composer import fallback_cards, sanitize  # noqa: E402
from chains.editions import latest_editions, series_key  # noqa: E402
from chains.keywords import mentions  # noqa: E402
from chains.toc import match_toc, split_toc  # noqa: E402
from formats.registry import pick_format  # noqa: E402
from schemas.analysis import QueryAnalysis  # noqa: E402
from schemas.blocks import BlockAdapter  # noqa: E402


class SanitizeTest(unittest.TestCase):
    def test_removes_ids_not_in_candidates_and_duplicates(self):
        raw = {"blocks": [
            {"type": "text", "content": "안내"},
            {"type": "book_cards", "items": [
                {"book_list_id": 1, "reason": "a"},
                {"book_list_id": 999, "reason": "지어낸 책"},
                {"book_list_id": 1, "reason": "중복"},
                {"book_list_id": 2, "reason": "b"},
            ]},
            {"type": "followups", "suggestions": ["다음"]},
        ]}
        blocks, stats = sanitize(raw, "book_cards", {1, 2})
        cards = next(b for b in blocks if b["type"] == "book_cards")
        self.assertEqual([i["book_list_id"] for i in cards["items"]], [1, 2])
        self.assertEqual(stats["ids"], 2)

    def test_reorders_and_drops_unknown_types(self):
        raw = {"blocks": [
            {"type": "followups", "suggestions": ["x"]},
            {"type": "book_cards", "items": [{"book_list_id": 1, "reason": "a"}]},
            {"type": "comparison", "book_list_ids": [1, 2], "criteria": ["a"], "cells": [["x", "y"]]},
            {"type": "text", "content": "먼저"},
            {"type": "html", "content": "<script>"},
        ]}
        blocks, stats = sanitize(raw, "book_cards", {1, 2})
        self.assertEqual([b["type"] for b in blocks], ["text", "book_cards", "followups"])
        self.assertEqual(stats["blocks"], 2)

    def test_roadmap_two_text_slots(self):
        raw = {"blocks": [
            {"type": "text", "content": "공감"},
            {"type": "roadmap", "target": "백엔드", "stages": [
                {"order": 5, "title": "1", "goal": "g", "items": [{"book_list_id": 9, "reason": "없는 책"}]},
                {"order": 7, "title": "2", "goal": "g", "items": [{"book_list_id": 1, "reason": "a"}]},
            ]},
            {"type": "text", "content": "조언"},
            {"type": "followups", "suggestions": ["x"]},
        ]}
        blocks, _ = sanitize(raw, "roadmap", {1})
        self.assertEqual([b["type"] for b in blocks], ["text", "roadmap", "text", "followups"])
        stages = blocks[1]["stages"]
        self.assertEqual(len(stages), 1)          # 후보 외 책만 있던 단계 제거
        self.assertEqual(stages[0]["order"], 1)   # 순번 다시 매김

    def test_roadmap_empty_stage_does_not_drop_block(self):
        """LLM이 책 없는 단계를 섞어도 로드맵은 남고 그 단계만 지워짐."""
        raw = {"blocks": [
            {"type": "roadmap", "stages": [
                {"title": "1", "items": [{"book_list_id": 1}]},
                {"title": "2", "items": [{"book_list_id": 2}]},
                {"title": "빈 단계", "items": []},
            ]},
        ]}
        blocks, _ = sanitize(raw, "roadmap", {1, 2})
        self.assertEqual([s["title"] for s in blocks[0]["stages"]], ["1", "2"])
        blocks, _ = sanitize({"blocks": [{"type": "roadmap", "stages": [{"title": "빈", "items": []}]}]}, "roadmap", set())
        self.assertNotIn("roadmap", [b["type"] for b in blocks])

    def test_roadmap_ignores_old_how_field(self):
        """예전 저장본·LLM이 how를 보내도 오류 없이 무시 (화면에 읽는 방법을 표시하지 않음)."""
        block = BlockAdapter.validate_python({"type": "roadmap", "stages": [
            {"title": "t", "how": "sequential", "items": [{"book_list_id": 1}]}]})
        self.assertNotIn("how", block.model_dump()["stages"][0])

    def test_declined_empty_main_becomes_notice(self):
        raw = {"blocks": [
            {"type": "text", "content": "라운지에 해당 도서가 없습니다."},
            {"type": "toc_match", "query_topic": "Rust", "matches": []},
            {"type": "followups", "suggestions": ["파이썬 책"]},
        ]}
        blocks, _ = sanitize(raw, "toc_match", {1})
        self.assertEqual([b["type"] for b in blocks], ["notice", "followups"])

    def test_comparison_with_unknown_book_is_dropped(self):
        raw = {"blocks": [{"type": "comparison", "book_list_ids": [1, 5], "criteria": ["a"], "cells": [["x", "y"]]}]}
        blocks, _ = sanitize(raw, "comparison", {1, 2})
        self.assertEqual(blocks, [])

    def test_fallback_cards_valid(self):
        env = fallback_cards("specific_search", [{"book_list_id": 3}])
        for b in env["blocks"]:
            BlockAdapter.validate_python(b)

    def test_single_book_set_is_dropped_not_whole_cert_kit(self):
        raw = {"blocks": [
            {"type": "text", "content": "안내"},
            {"type": "cert_kit", "exam": "SQLD", "sections": [{"name": "필기", "items": [{"book_list_id": 1, "reason": "a"}, {"book_list_id": 2, "reason": "b"}]}],
             "sets": [{"label": "1권짜리", "book_list_ids": [1]}, {"label": "세트", "book_list_ids": [1, 2]}], "notes": []},
            {"type": "followups", "suggestions": ["다음"]},
        ]}
        blocks, _ = sanitize(raw, "cert_kit", {1, 2})
        kit = next(b for b in blocks if b["type"] == "cert_kit")
        self.assertEqual([s["label"] for s in kit["sets"]], ["세트"])


class SchemaTest(unittest.TestCase):
    def test_long_strings_are_clipped_not_rejected(self):
        b = BlockAdapter.validate_python({"type": "text", "content": "가" * 1000})
        self.assertLessEqual(len(b.content), 400)

    def test_comparison_cells_are_reshaped(self):
        b = BlockAdapter.validate_python({
            "type": "comparison", "book_list_ids": [1, 2, 3],
            "criteria": ["대상", "범위"], "cells": [["a", "b"]],
        })
        self.assertEqual(b.cells, [["a", "b", "정보 부족"], ["정보 부족"] * 3])

    def test_analysis_rejects_unknown_values(self):
        a = QueryAnalysis.model_validate({
            "intent": "hack", "domains": ["웹 개발", "요리"], "level": "초보",
            "level_range": ["중급", "입문"], "confidence": "9",
        })
        self.assertEqual(a.intent, "specific_search")
        self.assertEqual(a.domains, ["웹 개발"])
        self.assertIsNone(a.level)
        self.assertEqual(a.level_range, ["입문", "중급"])
        self.assertEqual(a.confidence, 1.0)


class TocFullTest(unittest.TestCase):
    TOC = "Chapter 01 시작\n\n01-1 설명\t\n__컴퓨터\n[확인문제]\n[3가지 키워드로 정리하는 핵심 포인트]\n[좀 더 알아보기] 실수 해결\n01-2 준비\n__설치\nChapter 02 자료형\n02-1 문자열\n"

    def test_tree(self):
        from chains.toc import toc_tree
        t = toc_tree(self.TOC)
        self.assertEqual([c["title"] for c in t], ["Chapter 01 시작", "Chapter 02 자료형"])
        self.assertEqual(t[0]["sections"][0], {"title": "01-1 설명", "items": ["컴퓨터", "[좀 더 알아보기] 실수 해결"]})
        self.assertEqual(t[0]["sections"][1]["title"], "01-2 준비")
        b = BlockAdapter.validate_python({"type": "toc_full", "book_list_id": 1, "chapters": t})
        self.assertEqual(len(b.chapters), 2)

    def test_edition_words_stripped_from_title(self):
        from chains.editions import strip_edition
        self.assertEqual(strip_edition("혼자 공부하는 파이썬 개정판"), "혼자 공부하는 파이썬")
        self.assertEqual(strip_edition("이펙티브 자바 3/E"), "이펙티브 자바")

    def test_topic_terms_drop_title_words(self):
        from chains.search import topic_terms
        from schemas.analysis import QueryAnalysis
        a = QueryAnalysis(intent="toc_lookup", keywords=["Python", "클래스"])
        terms = topic_terms(a, "혼자 공부하는 파이썬 개정판")
        self.assertIn("클래스", terms)
        self.assertNotIn("Python", terms)

    def test_tree_formats(self):
        from chains.toc import toc_tree
        def shape(toc):
            return [(c["kind"], c["title"], [(x["title"], len(x["items"])) for x in c["sections"]]) for c in toc_tree(toc)]
        # 1장 / 01 (번호 절)
        self.assertEqual(shape("1장 관계형 DB\n01 데이터의 시대\n02 구성 요소\n2장 실습"),
                         [("chapter", "1장 관계형 DB", [("01 데이터의 시대", 0), ("02 구성 요소", 0)]), ("chapter", "2장 실습", [])])
        # Do it!: 첫째마당 / 01 / 01-1 / __01장 되새김 문제
        self.assertEqual(shape("첫째마당 시작\n01 웹\n__01-1 사이트\n__01장 되새김 문제\n02 개발"),
                         [("part", "첫째마당 시작", []), ("chapter", "01 웹", [("01-1 사이트", 1)]), ("chapter", "02 개발", [])])
        # PART / CHAPTER / 쪽 번호 / 번호 없는 항목
        self.assertEqual(shape("PART I 소개\nCHAPTER 01 소개 _ 3\n관리 방법 _ 3\nSRE의 신조 _ 8\nCHAPTER 02 환경 15\n하드웨어 _ 15"),
                         [("part", "PART I 소개", []), ("chapter", "CHAPTER 01 소개", [("", 2)]), ("chapter", "CHAPTER 02 환경", [("", 1)])])
        # ▣ 01장: / 절(일반 줄) / - 항목
        self.assertEqual(shape("▣ 01장: 협력\n협력하는 사람들\n- 커피 공화국\n- 요청과 응답\n역할, 책임"),
                         [("chapter", "01장: 협력", [("협력하는 사람들", 2), ("역할, 책임", 0)])])
        # __절 / ____항목
        self.assertEqual(shape("1장. 개요\n__클라우드\n____아키텍처\n____최적화\n__AWS 클라우드"),
                         [("chapter", "1장. 개요", [("클라우드", 2), ("AWS 클라우드", 0)])])

    def test_wants_full_toc(self):
        from chains.search import wants_full_toc
        for q in ("혼자 공부하는 파이썬 개정판 목차 알려줘", "이펙티브 자바 목차 좀 보여줘", "혼공 파이썬 목차", "D-001 목차가 어떻게 돼?"):
            self.assertTrue(wants_full_toc(q), q)
        for q in ("혼공 파이썬 목차에 클래스 나와?", "도커 컴포즈 다루는 책 있어?"):
            self.assertFalse(wants_full_toc(q), q)


class TocChaptersTest(unittest.TestCase):
    def test_joined_chapters_are_split(self):
        b = BlockAdapter.validate_python({"type": "toc_match", "matches": [
            {"book_list_id": 1, "chapters": ["1장 > 코랩 ; 부록 A 코랩"], "why": "x"}]})
        self.assertEqual(b.matches[0].chapters, ["1장 > 코랩", "부록 A 코랩"])


class FormatTest(unittest.TestCase):
    def test_clarify_switch(self):
        a = QueryAnalysis(intent="specific_search", missing_info=["관심 분야"], confidence=0.4)
        self.assertEqual(pick_format(a), "book_cards")      # 확신도가 낮다고 되묻지는 않음
        a.must_ask = True
        self.assertEqual(pick_format(a), "clarify")
        a.is_followup = True
        self.assertEqual(pick_format(a), "book_cards")

    def test_book_detail_never_clarifies(self):
        a = QueryAnalysis(intent="book_detail", missing_info=["x"], must_ask=True, confidence=0.1)
        self.assertEqual(pick_format(a), "book_detail")

    def test_book_table_more_ids_cover_all_matches(self):
        from chains.server_blocks import book_table
        env = book_table("python", list(range(1, 31)), 40, all_ids=list(range(1, 41)))
        block = BlockAdapter.validate_python(env["blocks"][1])
        self.assertEqual(block.more_ids, list(range(1, 41)))
        self.assertEqual(book_table("x", [1, 2], 2)["blocks"][1]["more_ids"], [])

    def test_wants_order_switches_to_roadmap(self):
        """'순서대로·뭐부터'면 goal/specific/level은 roadmap. intent 값은 그대로."""
        for intent in ("goal_oriented", "specific_search", "level_based"):
            a = QueryAnalysis(intent=intent, wants_order=True, confidence=0.9)
            self.assertEqual(pick_format(a), "roadmap")
            self.assertEqual(a.intent, intent)
        # 순서를 묻지 않으면 기존 양식
        self.assertEqual(pick_format(QueryAnalysis(intent="level_based", confidence=0.9)), "level_ladder")
        # 자격증은 '뭐부터'여도 cert_kit, 서버 양식도 그대로
        self.assertEqual(pick_format(QueryAnalysis(intent="career_certification", wants_order=True)), "cert_kit")
        self.assertEqual(pick_format(QueryAnalysis(intent="keyword_search", wants_order=True)), "book_table")
        # 되묻기 판단이 먼저
        a = QueryAnalysis(intent="specific_search", wants_order=True, missing_info=["관심 분야"], must_ask=True)
        self.assertEqual(pick_format(a), "clarify")

    def test_order_regex(self):
        from chains.query_analyzer import _ORDER_RE
        for q in ("백엔드 개발자로 취업하고 싶어. 뭐부터 읽어야 해?", "SQL 입문부터 중급까지 순서대로 알려줘",
                  "정처기 책 뭐부터 봐?", "파이썬 로드맵", "어디서부터 시작해야 할지", "단계별로 알려줘"):
            self.assertTrue(_ORDER_RE.search(q), q)
        for q in ("SQL 초급 책 추천", "입문부터 중급까지 책", "장고 책 있어?"):
            self.assertFalse(_ORDER_RE.search(q), q)

    def test_stage_queries_clipped(self):
        a = QueryAnalysis.model_validate({"stage_queries": ["Java 입문", "", "Java 입문", "a", "b", "c", "d"]})
        self.assertEqual(a.stage_queries, ["Java 입문", "a", "b", "c"])
        self.assertFalse(QueryAnalysis.model_validate({}).wants_order)

    def test_server_formats(self):
        self.assertEqual(pick_format(QueryAnalysis(intent="keyword_search")), "book_table")
        self.assertEqual(pick_format(QueryAnalysis(intent="out_of_scope")), "notice")


class MentionsTest(unittest.TestCase):
    """낱말 일치. 동의어가 늘면 결과가 달라질 수 있어, 묶음을 추가하기 전 표와 지금 내장 표 양쪽으로 확인."""

    TITLES = [  # (제목, 낱말, 결과)
        ("모던 자바스크립트 Deep Dive", "자바", False), ("모던 자바 스크립트", "자바", False),
        ("이펙티브 자바 Effective Java 3/E", "자바", True), ("이펙티브 자바 Effective Java 3/E", "Java", True),
        ("Do it! HTML+CSS", "C", False), ("C# 코딩의 기술", "C", False), ("C++ 프로그래밍", "C", False),
        ("혼자 공부하는 C언어", "C", True), ("C/C++ 입문", "C", True),
        ("Do it! HTML+CSS+자바스크립트 웹 표준의 정석", "HTML", True), ("Do it! HTML+CSS+자바스크립트 웹 표준의 정석", "CSS", True),
        ("GoF의 디자인 패턴", "Go", False), ("NoSQL & mongoDB", "Go", False),
        ("스프링 부트 핵심 가이드", "스프링", True), ("코딩 인터뷰 완전 분석", "뷰", False),
    ]

    def test_titles(self):
        from chains.keywords import _GROUPS, _build_index
        for name, known in (("이전", {"java", "자바", "javascript", "자바스크립트", "spring", "스프링", "스프링 부트", "뷰"}),
                            ("지금", _build_index(_GROUPS))):
            for title, word, want in self.TITLES:
                with self.subTest(known=name, title=title, word=word):
                    self.assertIs(mentions(title, word, known), want)

    def test_joined_spelling_is_not_another_word(self):
        """'데이터분석'이 동의어 표에 있어도 '데이터 분석' 책은 '데이터' 책."""
        from chains.keywords import _GROUPS, _build_index
        known = _build_index(_GROUPS)
        for title, word in (("파이썬 데이터 분석", "데이터"), ("ADsP 데이터분석 준전문가", "데이터"), ("알고리즘 코딩 테스트", "코딩"),
                            ("객체지향의 사실과 오해", "객체"), ("GoF의 디자인 패턴", "디자인")):
            with self.subTest(title=title):
                self.assertTrue(mentions(title, word, known))
        self.assertFalse(mentions("아무 책", "", known))


class TitleSearchTest(unittest.TestCase):
    """ILIKE가 넓게 가져온 책을 낱말 단위로 거르는지."""

    BOOKS = {1: "자바의 정석", 2: "모던 자바스크립트 Deep Dive", 3: "이펙티브 자바"}

    def _patch(self, found):
        from chains import search

        async def keyword(term):
            return found if term == "자바" else []

        async def context(ids, **kw):
            return {i: {"book_list_id": i, "title": self.BOOKS[i], "subtitle": "", "edition": "", "difficulty": "초급",
                        "publication_year": 2024, "description": "자바 개발자를 위한 책", "categories": [], "copies": 1} for i in ids}

        async def vector(*a, **kw):
            return []
        return mock.patch.multiple(search, keyword_search=keyword, fetch_book_context=context, _vector=vector)

    def test_keyword_table_and_relaxed(self):
        from chains import search
        a = QueryAnalysis(intent="keyword_search", keywords=["Java"])
        with self._patch([1, 2, 3]):
            self.assertEqual(asyncio.run(search._keyword_table("자바 책 있어?", a)).table_ids, [1, 3])
            self.assertEqual([b["book_list_id"] for b in asyncio.run(search._relaxed("q", a, None, set(), 5))], [1, 3])
            self.assertEqual([b["book_list_id"] for b in asyncio.run(search._stage_books("자바 입문", 0.3, 5, set()))], [1, 3])


class GoalSearchTest(unittest.TestCase):
    """로드맵 단계별 검색 (_vector·keyword_search·fetch_book_context mock)."""

    BOOKS = {  # id → (제목, 난이도)
        1: ("아는 만큼 보이는 백엔드 개발", "입문"), 2: ("이것이 취업을 위한 백엔드 개발이다", "초급"),
        3: ("백엔드 실무 지식", "중급"), 4: ("주니어 백엔드 개발자", "중급"),
        5: ("혼자 공부하는 자바", "입문"), 6: ("자바의 정석", "초급"), 7: ("모던 자바 인 액션", "중급"),
        8: ("스프링 부트 핵심 가이드", "중급"), 9: ("유니티 C# 스크립팅 마스터하기", "중급"),
        10: ("CSS 완벽 가이드", "초급"), 11: ("이것이 취업을 위한 컴퓨터 과학이다 with CS 기술", "초급"),
        12: ("Spring Boot in Action", "중급"),
    }
    VECTOR = {  # 검색어 → 유사도 순 결과
        "백엔드 개요": [1, 2, 3, 4],
        "자바 입문": [2, 5, 6, 7],        # 2는 앞 단계가 이미 가져감
        "스프링 부트": [8],
        "SQL 중급 튜닝": [9],             # 벡터 점수만 높은 엉뚱한 책
        "CS 면접": [10, 11],               # CSS ≠ CS
    }
    TITLE = {"스프링": [8, 12], "Spring": [12]}   # 제목 검색 (벡터가 놓친 12를 보충)

    async def _vector(self, text, threshold, limit, **kw):
        return [{"book_list_id": i, "score": 0.5} for i in self.VECTOR.get(text, [])][:limit]

    async def _keyword(self, term):
        return self.TITLE.get(term, [])

    async def _context(self, ids, **kw):
        return {i: {"book_list_id": i, "title": self.BOOKS[i][0], "subtitle": "", "edition": "",
                    "difficulty": self.BOOKS[i][1], "publication_year": 2024, "description": "",
                    "categories": [], "copies": 1} for i in ids if i in self.BOOKS}

    def _run(self, a, exclude=frozenset()):
        from chains import search
        with mock.patch.object(search, "_vector", self._vector), \
                mock.patch.object(search, "keyword_search", self._keyword), \
                mock.patch.object(search, "expand_terms", lambda t, *x: list(t) + (["Spring"] if "스프링" in t else [])), \
                mock.patch.object(search, "fetch_book_context", self._context):
            return asyncio.run(search._goal("q", a, set(exclude), 12))

    def test_each_stage_gets_its_own_books(self):
        a = QueryAnalysis(intent="goal_oriented", stage_queries=["백엔드 개요", "자바 입문", "스프링 부트"])
        res = self._run(a, exclude={3})
        self.assertEqual([c["book_list_id"] for c in res.candidates], [1, 2, 4, 5, 6, 7, 8, 12])
        self.assertEqual(res.format, "roadmap")
        self.assertIn("1단계 '백엔드 개요': id [1, 2, 4]", res.notices[0])   # 제외 도서(3) 없음
        self.assertIn("2단계 '자바 입문': id [5, 6, 7]", res.notices[0])     # 앞 단계 책(2) 중복 없음
        self.assertIn("3단계 '스프링 부트': id [8, 12]", res.notices[0])     # 제목 검색으로 보충

    def test_off_topic_books_are_dropped(self):
        """단계 주제어가 없는 책은 벡터 점수가 높아도 뺌 → 그 단계는 '없음'."""
        a = QueryAnalysis(intent="level_based", stage_queries=["자바 입문", "SQL 중급 튜닝", "CS 면접"])
        res = self._run(a)
        self.assertIn("2단계 'SQL 중급 튜닝': id 없음", res.notices[0])
        self.assertIn("3단계 'CS 면접': id [11]", res.notices[0])            # CSS 책은 CS가 아님
        self.assertNotIn(9, [c["book_list_id"] for c in res.candidates])

    def test_level_range_filter(self):
        a = QueryAnalysis(intent="level_based", level_range=["입문", "입문"], stage_queries=["백엔드 개요", "자바 입문"])
        res = self._run(a)
        self.assertEqual([c["book_list_id"] for c in res.candidates], [1, 5])

    def test_without_stage_queries_uses_question_search(self):
        a = QueryAnalysis(intent="goal_oriented", keywords=["스프링 부트"], stage_queries=["자바 입문"])
        res = self._run(a)
        self.assertEqual([c["book_list_id"] for c in res.candidates], [8])
        self.assertEqual(res.notices, [])

    def testcore_terms(self):
        from chains.ranking import core_terms
        self.assertEqual(core_terms("SQL 중급 튜닝"), ["SQL"])
        self.assertEqual(core_terms("백엔드 프로젝트 및 포트폴리오"), ["백엔드"])
        self.assertEqual(core_terms("CS 면접·코딩 테스트"), ["CS", "면접", "코딩", "테스트"])


class TocTest(unittest.TestCase):
    TOC = (
        "Chapter 01 나의 첫 머신러닝\n"
        "01-1 인공지능과 머신러닝, 딥러닝\n"
        "01-2 코랩과 주피터 노트북 12\n"
        "__ 구글 코랩\n"
        "Chapter 02 데이터 다루기\n"
        "02-1 Trust와 데이터\n"
    )

    def test_split_depth_and_page_numbers(self):
        parts = split_toc(self.TOC)
        self.assertIn((1, "Chapter 01 나의 첫 머신러닝"), parts)
        self.assertIn((2, "01-2 코랩과 주피터 노트북"), parts)
        self.assertIn((2, "구글 코랩"), parts)

    def test_match_paths(self):
        self.assertEqual(match_toc(self.TOC, ["코랩"])[0], "Chapter 01 나의 첫 머신러닝 > 01-2 코랩과 주피터 노트북")

    def test_ascii_terms_match_whole_words(self):
        self.assertEqual(match_toc(self.TOC, ["Rust"]), [])


class EditionTest(unittest.TestCase):
    def test_keeps_only_latest_year_of_series(self):
        books = [
            {"book_list_id": 47, "title": "2024 시나공 정보처리기사 필기 기본서", "publication_year": 2024},
            {"book_list_id": 50, "title": "2025 시나공 정보처리기사 필기 기본서", "publication_year": 2025},
            {"book_list_id": 194, "title": "2026 시나공 정보처리기사 필기 기본서", "publication_year": 2026},
            {"book_list_id": 195, "title": "2026 시나공 정보처리기사 필기 기본서", "publication_year": 2026},
            {"book_list_id": 180, "title": "2025 시나공 정보처리기사 실기 기본서", "publication_year": 2025},
            {"book_list_id": 168, "title": "2024 이지패스 ADsP 데이터분석 준전문가", "publication_year": 2024},
            {"book_list_id": 206, "title": "이지패스 2026 ADsP 데이터분석 준전문가", "publication_year": 2026},
            {"book_list_id": 19, "title": "AWS 공인 솔루션스 아키텍트 스터디 가이드 - 어소시에이트 2/e", "publication_year": None},
            {"book_list_id": 18, "title": "AWS 공인 솔루션스 아키텍트 스터디 가이드 - 어소시에이트 4/e", "publication_year": None},
            {"book_list_id": 1, "title": "혼자 공부하는 자바", "publication_year": 2024},
        ]
        kept, dropped = latest_editions(books)
        self.assertEqual([b["book_list_id"] for b in kept], [194, 195, 180, 206, 18, 1])
        self.assertEqual(dropped, 4)

    def test_series_key_ignores_year_position(self):
        self.assertEqual(series_key("2024 이지패스 ADsP"), series_key("이지패스 2026 ADsP"))


class ConstantsTest(unittest.TestCase):
    """난이도·카테고리·intent가 constants.py 한 곳에서만 정의되어 각 사용처에 반영되는지 확인."""

    def test_analyzer_prompt_lists_every_constant(self):
        from chains.query_analyzer import _PROMPT
        from constants import CATEGORIES, INTENTS, LEVELS

        self.assertNotRegex(_PROMPT.replace("{{history}}", "").replace("{{question}}", ""), r"\{\{\w+\}\}")
        for value in (*CATEGORIES, *INTENTS, *LEVELS):
            self.assertIn(value, _PROMPT)

    def test_schema_literals_follow_constants(self):
        from typing import get_args

        from constants import INTENTS, LEVELS
        from schemas.analysis import Intent, Level

        self.assertEqual(get_args(Intent), INTENTS)
        self.assertEqual(get_args(Level), LEVELS)

    def test_classifier_prompts_use_constants(self):
        from chains.classify import category_prompt, difficulty_prompt
        from constants import CATEGORIES, LEVELS

        d = difficulty_prompt("제목", "소개", [])
        for level in LEVELS:
            self.assertIn(level, d)
        self.assertIn("도서 제목: 제목", d)
        self.assertIn("리뷰 없음", d)
        c = category_prompt("제목", "소개")
        for name in CATEGORIES:
            self.assertIn(f"- {name}", c)
        self.assertNotIn("{{", d + c)


class RenderPromptTest(unittest.TestCase):
    def test_fills_known_and_keeps_unknown(self):
        from chains.llm_json import render_prompt
        self.assertEqual(render_prompt("{{a}}-{{b}}", {"a": "1"}), "1-{{b}}")

    def test_inserted_values_are_not_rendered_again(self):
        from chains.llm_json import render_prompt
        # 사용자 질문에 자리표시자가 들어 있어도 다른 값으로 바뀌지 않아야 함 (프롬프트 주입 방지)
        out = render_prompt("Q: {{question}} H: {{history}}", {"question": "{{history}}", "history": "비밀"})
        self.assertEqual(out, "Q: {{history}} H: 비밀")


class ClassifyParseTest(unittest.TestCase):
    def test_difficulty_picks_first_level_or_default(self):
        from chains.classify import DEFAULT_DIFFICULTY, parse_difficulty
        self.assertEqual(parse_difficulty("난이도: 초급"), "초급")
        self.assertEqual(parse_difficulty("모르겠습니다"), DEFAULT_DIFFICULTY)

    def test_categories_keep_valid_only(self):
        from chains.classify import DEFAULT_CATEGORY, parse_categories
        self.assertEqual(parse_categories("웹 개발, 보안、없는 분류"), ["웹 개발", "보안"])
        self.assertEqual(parse_categories("자격증, 취업"), ["자격증", "취업"])
        self.assertEqual(parse_categories("엉뚱한 답"), [DEFAULT_CATEGORY])



class CertOverviewTest(unittest.TestCase):
    def test_exam_of(self):
        from chains.retriever import exam_of
        self.assertEqual(exam_of("2025 시대에듀 유선배 SQL개발자(SQLD) 과외노트"), "SQLD")
        self.assertEqual(exam_of("2026 이기적 정보처리산업기사 필기+실기 올인원"), "정보처리산업기사")
        self.assertEqual(exam_of("2025 알기사 정보보안기사 산업기사 필기"), "정보보안기사")
        self.assertIsNone(exam_of("자격증 대비 책 추천해줘"))
        self.assertIsNone(exam_of("Do it! 알고리즘 코딩 테스트 파이썬 편"))

    def test_cert_category_table_keeps_intent_and_followups(self):
        from chains.server_blocks import book_table
        env = book_table("자격증", [3, 1, 2], 3, intent="career_certification",
                         followups=["정보처리기사 책 추천", "SQLD 책 추천"])
        self.assertEqual((env["intent"], env["format"]), ("career_certification", "book_table"))
        self.assertEqual([r["book_list_id"] for r in env["blocks"][1]["rows"]], [3, 1, 2])
        self.assertEqual(env["blocks"][2]["suggestions"], ["정보처리기사 책 추천", "SQLD 책 추천"])


class UsageTest(unittest.TestCase):
    def test_record_sums_calls_including_gathered_tasks(self):
        import asyncio
        from types import SimpleNamespace

        import usage

        msg = SimpleNamespace(usage_metadata={"input_tokens": 100, "output_tokens": 20})

        async def run():
            u = usage.start()
            usage.record(msg)
            await asyncio.gather(asyncio.to_thread(lambda: None), asyncio.create_task(_rec()))
            usage.record(SimpleNamespace())   # usage_metadata 없는 응답도 호출 수만 셈
            return u

        async def _rec():
            usage.record(msg)

        self.assertEqual(asyncio.run(run()), {"input_tokens": 200, "output_tokens": 40, "llm_calls": 3})

    def test_record_without_start_is_ignored(self):
        import contextvars
        from types import SimpleNamespace

        import usage

        ctx = contextvars.Context()
        ctx.run(usage.record, SimpleNamespace(usage_metadata={"input_tokens": 5}))  # 예외 없이 무시

if __name__ == "__main__":
    unittest.main()
