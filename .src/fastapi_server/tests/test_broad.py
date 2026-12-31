"""넓은 질문 판단과 갈래 나누기 (DB·LLM 불필요 — 동의어는 내장 표 사용).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_broad -v
"""

import asyncio
import json
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from chains import broad, keywords, respond as respond_module  # noqa: E402
from chains.keywords import normalize_question  # noqa: E402
from schemas.analysis import QueryAnalysis  # noqa: E402
from schemas.blocks import BlockAdapter  # noqa: E402


class BuiltinSynonyms(unittest.TestCase):
    """DB 동의어 표에 따라 결과가 달라지지 않게 내장 표로 고정."""

    def setUp(self):
        fixed = {"at": float("inf"), "index": keywords._build_index(keywords._GROUPS)}
        p = mock.patch.object(keywords, "_cache", fixed)
        p.start()
        self.addCleanup(p.stop)
        keywords._index_tails.cache_clear()
        self.addCleanup(keywords._index_tails.cache_clear)


def decide(question, intent, kw=()):
    d = broad.decide(normalize_question(question), QueryAnalysis(intent=intent, keywords=list(kw)))
    return (d.topic, d.action) if d else None


class DecideTest(BuiltinSynonyms):
    def test_questions(self):
        S, G, K, L, C = "specific_search", "goal_oriented", "keyword_search", "level_based", "career_certification"
        cases = [
            ("백엔드 책 있어?", K, ("백엔드", "group")), ("백엔드", K, ("백엔드", "ask")),
            ("인프라 관련 책 조회해줘", K, ("인프라·클라우드", "group")), ("AI 책 있어?", K, ("AI", "group")),
            ("재밌는 책 있어?", K, ("개발 전반", "group")), ("책 추천해줘", S, ("개발 전반", "ask")),
            ("자격증 책 추천해줘", C, ("자격증", "group")), ("코딩 테스트 책 추천해줘", C, ("코딩 테스트", "group")),
            ("빅데이터 전문가로 성장하고 싶어", G, ("데이터", "group")), ("취준생인데 뭐 봐야 해?", G, ("취업 준비", "group")),
            ("모바일 앱 개발자로 취업하고 싶어", G, ("모바일 앱", "group")), ("앱 만들기 책 추천해줘", S, ("모바일 앱", "group")),
            ("AI 개발자로 커리어를 전환하고 싶어", G, ("AI", "answer")), ("클라우드 엔지니어로 취업하고 싶어", G, ("인프라·클라우드", "answer")),
            ("프론트엔드 개발자로 취업하고 싶어", G, ("프론트엔드", "answer")),
            ("백엔드 개발자로 취업하고 싶어", G, ("백엔드", "ask")), ("비전공자인데 개발자로 취업하고 싶어", G, ("개발 전반", "ask")),
            ("쇼핑몰 사이트 만들고 싶은데 뭘 봐야 해?", G, ("웹 개발", "ask")), ("IT 책 추천해줘", S, ("개발 전반", "ask")),
            # 이미 구체적인 질문
            ("데이터 분석가가 되고 싶어", G, None), ("스프링 책 있어?", K, None), ("파이썬 책 있어?", K, None),
            ("스프링으로 백엔드 공부하고 싶어", G, None), ("C++ 백엔드 책 추천해줘", S, None), ("장고로 웹 만드는 책 추천해줘", S, None),
            ("백엔드 기술 면접 책 추천해줘", S, None), ("초급 개발자가 읽으면 좋은 책 추천해줘", L, None),
            ("AWS 자격증 책 있나요?", K, None), ("SQLD 책 추천해줘", C, None), ("머신러닝 책 추천해줘", S, None),
            ("블록체인 개발 책 추천해줘", S, None), ("데이터베이스 책 있어?", K, None),
            # 낱말의 일부가 다른 뜻인 경우
            ("아마존 웹 서비스 책 추천해줘", S, None), ("비전공자가 볼 책 있어?", K, None),
        ]
        for q, intent, want in cases:
            with self.subTest(q=q):
                self.assertEqual(decide(q, intent), want)

    def test_other_subject_in_question_is_specific(self):
        self.assertIsNone(decide("백엔드 API 설계 책 추천해줘", "specific_search", ["백엔드", "API 설계"]))
        # 질문에 없는 키워드(분석기가 덧붙인 말)와 수준을 뜻하는 말은 주제어로 보지 않음
        self.assertEqual(decide("백엔드 개발 실무 책 추천해줘", "specific_search", ["백엔드 개발", "실무", "Java"]), ("백엔드", "ask"))
        self.assertEqual(decide("백엔드 입문 책 추천해줘", "level_based", ["백엔드 입문"]), ("백엔드", "ask"))

    def test_not_for_book_questions(self):
        self.assertIsNone(broad.decide("백엔드 책", QueryAnalysis(intent="book_detail")))
        self.assertIsNone(broad.decide("백엔드 책", QueryAnalysis(intent="specific_search", mentioned_books=["백엔드 개발"])))

    def test_318_questions(self):
        """정답표(broad_cases.json)와 문항별로 비교. 사전을 고쳐 판정이 달라지면 정답표도 확인하고 함께 고침."""
        cases = json.loads((Path(__file__).parent / "broad_cases.json").read_text(encoding="utf-8"))
        intents = {c["question"]: c["expected"] for c in json.loads(
            (Path(__file__).parent / "classifier_test_cases.json").read_text(encoding="utf-8"))}
        self.assertEqual(len(cases), len(intents))
        for c in cases:
            with self.subTest(q=c["question"]):
                self.assertEqual(d[1] if (d := decide(c["question"], intents[c["question"]])) else "answer", c["action"])
        self.assertEqual(Counter(c["action"] for c in cases), {"ask": 14, "group": 23, "answer": 281})


def book(i, title, cats=(), level="초급", year=2024):
    return {"book_list_id": i, "title": title, "subtitle": "", "edition": "", "difficulty": level,
            "publication_year": year, "description": "", "categories": list(cats), "copies": 1}


BOOKS = [
    book(1, "아는 만큼 보이는 백엔드 개발"), book(2, "혼자 공부하는 자바", ["프로그래밍 언어"], "입문"),
    book(3, "스프링 부트 핵심 가이드", ["웹 개발"], "중급"), book(4, "Do it! 점프 투 장고"),
    book(5, "Do it! 알고리즘 코딩 테스트 자바 편", ["자료구조·알고리즘"]), book(6, "모던 자바스크립트 Deep Dive"),
    book(7, "Do it! HTML+CSS+자바스크립트 웹 표준의 정석"), book(8, "이것이 취업을 위한 백엔드 개발이다 with 자바", ["취업"]),
    book(9, "2026 시나공 정보처리기사 필기 기본서", ["자격증"], year=2026), book(10, "2026 시나공 정보처리기사 필기 기본서", ["자격증"], year=2026),
    book(11, "이지패스 2026 ADsP 데이터분석 준전문가", ["자격증"]), book(12, "스파크를 활용한 빅데이터 분석", ["인공지능·데이터"]),
    book(13, "모두를 위한 R 데이터 분석 입문", ["인공지능·데이터"]), book(14, "쉽게 배우는 데이터 통신과 컴퓨터 네트워크"),
    book(15, "깡샘의 코틀린 프로그래밍", ["모바일 개발"]),
]


class GroupTest(BuiltinSynonyms):
    def groups(self, topic, books=BOOKS):
        return {g.label: [b["book_list_id"] for b in g.books] for g in broad.build_groups(topic, books)}

    def test_backend_by_language(self):
        """코딩 테스트·HTML·자바스크립트 책이 자바에 섞이지 않고, 책이 없는 언어는 보이지 않음."""
        self.assertEqual(self.groups("백엔드"), {
            "공통": [1], "Java · Spring": [3, 2, 8],        # 핵심 말(스프링) → 언어 이름만 (쉬운 순)
            "Python · Django": [4], "JavaScript · Node.js": [6]})

    def test_other_topics(self):
        self.assertEqual(self.groups("코딩 테스트"), {"Java": [5]})
        self.assertEqual(self.groups("데이터"), {"데이터 분석": [13], "빅데이터 처리 (하둡·스파크)": [12]})     # 자격증·데이터 통신 제외
        self.assertEqual(self.groups("웹 개발"), {"화면 (프론트엔드)": [7, 6], "서버 (백엔드)": [4, 3, 2, 8, 1]})
        self.assertEqual(self.groups("모바일 앱"), {"Android": [15]})

    def test_same_title_volumes_are_one_book(self):
        exam = broad.build_groups("자격증", BOOKS)
        self.assertEqual([(g.label, len(g.books), g.all_ids) for g in exam], [("정보처리기사", 1, [9, 10]), ("ADsP", 1, [11])])

    def test_followups_do_not_loop_back(self):
        """후속 질문을 눌렀을 때 같은 묶음이 또 나오면 안 됨."""
        for name, t in broad.TOPICS.items():
            for b in t["branches"]:
                q = b.get("followup") or t["followup"].replace("{value}", b["value"])
                self.assertLessEqual(len(q), 30, q)
                for intent in ("specific_search", "goal_oriented"):
                    d = decide(q, intent)
                    self.assertNotEqual(d and d[0], name, q)


class RespondGroupTest(BuiltinSynonyms):
    def run_respond(self, question, analysis, books):
        async def analyze(q, history, on_fallback):
            return analysis

        async def groups(topic, level=None):
            return broad.build_groups(topic, books)

        async def search(q, a, fmt, exclude):
            raise LookupError(fmt)      # 평소 경로로 갔다는 표시
        with mock.patch.multiple(respond_module, analyze_question=analyze, gather_candidates=search), \
                mock.patch.object(respond_module.broad, "group_books", groups):
            return asyncio.run(respond_module.respond(question, [], []))

    def test_groups_envelope(self):
        many = BOOKS + [book(100 + i, f"자바 책 {i}") for i in range(6)]
        res = self.run_respond("백엔드 책 있어?", QueryAnalysis(intent="keyword_search", keywords=["백엔드"]), many)
        self.assertEqual(res.envelope["format"], "book_groups")
        block = res.envelope["blocks"][1]
        self.assertEqual(BlockAdapter.validate_python(block).model_dump(), block)
        java = block["groups"][1]
        self.assertEqual((java["total"], len(java["rows"]), len(java["more_ids"])), (9, 5, 9))
        self.assertEqual([r["book_list_id"] for r in res.recommendations[:4]], [1, 3, 4, 6])      # 묶음마다 번갈아
        self.assertIn("백엔드 도서를 사용 언어별로: 공통 1종, Java · Spring 9종", res.summary)
        self.assertEqual(res.envelope["blocks"][2]["suggestions"][0], "Java 백엔드 로드맵")

    def test_one_branch_is_not_split(self):
        with self.assertRaisesRegex(LookupError, "book_table"):
            self.run_respond("백엔드 책 있어?", QueryAnalysis(intent="keyword_search", keywords=["백엔드"]), BOOKS[:3])


if __name__ == "__main__":
    unittest.main()
