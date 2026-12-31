"""되묻기 → 답 확인 → 이어 가기 (LLM·DB는 mock).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_clarify -v
"""

import asyncio
import unittest
from unittest import mock

from tests.test_broad import BuiltinSynonyms

from chains import broad, clarify, respond as respond_module
from chains.keywords import normalize_question
from chains.query_analyzer import _complete, fallback_analysis, is_plain_find
from chains.retriever import extract_search_keyword
from chains.search import SearchResult
from chains.trace import Trace
from routers.chat import RespondRequest
from schemas.analysis import PendingClarify, QueryAnalysis
from schemas.blocks import BlockAdapter

OPTIONS = ["Java · Spring", "Python · Django", "JavaScript · Node.js", "C#", "아직 모르겠어요"]
QUESTION = "백엔드 개발자로 취업하고 싶어"


def pending(**kw):
    base = dict(topic="백엔드", need="사용 언어", asked=["백엔드"], question=QUESTION, options=OPTIONS,
                analysis=QueryAnalysis(intent="goal_oriented", goal="백엔드 취업", keywords=["백엔드"]))
    return PendingClarify(**{**base, **kw})


class RuleTest(BuiltinSynonyms):
    def test_rule_table(self):
        A = "answer"
        for reply, want in [
            ("파이썬", (A, ["Python"])), ("Python · Django", (A, ["Python"])), ("자바로 할게요", (A, ["Java"])),
            ("C언어로 하고 있어요", (A, ["C"])), ("저는 스프링 부트 공부하고 있어요", (A, ["Java"])),
            ("자바랑 파이썬 둘 다요", (A, ["Java", "Python"])), ("파이썬이요", (A, ["Python"])), ("C#", (A, ["C#"])),
            ("아직 모르겠어요", ("unknown", [])), ("상관없어요", ("unknown", [])), (QUESTION, ("unknown", [])),
            # 규칙으로 정하지 않고 LLM에 맡김
            ("스칼라로 하고 있어요", None), ("회사에서는 스프링 쓰는데 그걸로요", None), ("자바 말고 다른 걸로요", None), ("네", None),
            ("파이썬 크롤링 책 있어?", None), ("SQLD 책 추천해줘", None), ("오늘 날씨 어때?", None), ("프론트엔드로 바꿀래요", None),
        ]:
            with self.subTest(reply=reply):
                self.assertEqual(clarify._by_rule(reply, pending()), want)

    def test_other_topics(self):
        web = pending(topic="웹 개발", need="만들고 싶은 부분", options=["화면", "서버"])
        self.assertEqual(clarify._by_rule("화면이요", web), ("answer", ["프론트엔드"]))
        dev = pending(topic="개발 전반", need="관심 분야", options=["백엔드", "아직 모르겠어요"])
        self.assertEqual(clarify._by_rule("백엔드", dev), ("answer", ["백엔드"]))
        self.assertEqual(clarify._by_rule("스프링이요", dev), ("answer", ["백엔드/Java"]))


class LlmTest(BuiltinSynonyms):
    def resolve(self, reply, out, p=None):
        with mock.patch.object(clarify, "invoke_json", mock.AsyncMock(**({"side_effect": out} if isinstance(out, Exception) else {"return_value": out}))):
            return asyncio.run(clarify.resolve(reply, p or pending()))

    def test_results(self):
        r = self.resolve("스칼라로 하고 있어요", {"result": "answer", "values": ["Scala"]})
        self.assertEqual((r.by, r.values, r.question), ("llm", ["Scala"], f"{QUESTION} (사용 언어: Scala)"))
        self.assertEqual(self.resolve("회사에서는 스프링 쓰는데 그걸로요", {"result": "answer", "values": ["스프링"]}).values, ["Java"])
        self.assertEqual(self.resolve("네", {"result": "unknown", "values": []}).result, "unknown")
        self.assertEqual(self.resolve("음 그게", {"result": "answer", "values": []}).result, "unknown")
        r = self.resolve("SQLD 책 추천해줘", {"result": "new_question", "values": []})
        self.assertEqual((r.result, r.question), ("new_question", "SQLD 책 추천해줘"))

    def test_failure_is_new_question(self):
        self.assertEqual(self.resolve("스칼라요 그거", ValueError("x")).result, "new_question")
        self.assertEqual(self.resolve("스칼라요 그거", {"result": "??"}).result, "new_question")


class ApplyTest(BuiltinSynonyms):
    def res(self, *values):
        return clarify.Resolution("answer", "rule", clarify.merge_question(QUESTION, "사용 언어", list(values)), list(values), "백엔드", "사용 언어")

    def test_other_branches_are_removed(self):
        a = QueryAnalysis(intent="specific_search", keywords=["백엔드", "Java", "Django", "Spring Boot"],
                          stage_queries=["백엔드 개발 개요", "Java 입문", "Django", "CS 면접"], is_rephrase=True)
        out = clarify.apply_answer(a, self.res("Python"), pending().analysis)
        self.assertEqual(out.intent, "goal_oriented")
        self.assertEqual(out.keywords, ["백엔드", "Python", "Django"])
        self.assertEqual(out.stage_queries, ["백엔드 개발 개요", "Django", "CS 면접"])
        self.assertEqual((out.is_followup, out.is_rephrase, out.goal), (True, False, "백엔드 취업"))

    def test_fallback_analysis_keeps_intent(self):
        out = clarify.apply_answer(fallback_analysis(self.res("Python").question), self.res("Python"), pending().analysis)
        self.assertEqual(out.intent, "goal_oriented")
        self.assertIn("Python", out.keywords)

    def test_rejected_books(self):
        books = [{"book_list_id": i, "title": t} for i, t in enumerate(
            ["Do it! 자바 입문", "점프 투 장고", "면접을 위한 CS", "파이썬과 자바로 푸는 문제"])]
        self.assertEqual(clarify.rejected_books(self.res("Python"), books), {0})

    def test_history(self):
        h = [{"role": "user", "content": "파이썬 배우고 있어"}, {"role": "assistant", "content": "자바 책"}]
        r = clarify.from_history(QUESTION, h)
        self.assertEqual((r.by, r.values), ("history", ["Python"]))
        self.assertIsNone(clarify.from_history(QUESTION, [{"role": "user", "content": "자바는 싫어"}]))
        self.assertIsNone(clarify.from_history("SQLD 책", h))


class DecideAskedTest(BuiltinSynonyms):
    def test_limits(self):
        a = QueryAnalysis(intent="goal_oriented")
        self.assertEqual(broad.decide(QUESTION, a, ["개발 전반"]).action, "ask")
        self.assertEqual(broad.decide(QUESTION, a, ["백엔드"]).action, "group")
        self.assertEqual(broad.decide(QUESTION, a, ["개발 전반", ""]).action, "group")

    def test_may_ask(self):
        self.assertTrue(broad.may_ask("대기업 직군으로 이직하고 싶어"))
        for q in ("파이썬으로 자동화 업무를 하고 싶어", "SQLD 따고 싶어", "AI 개발자로 전환하고 싶어"):
            self.assertFalse(broad.may_ask(q), q)


def group(value, n=2):
    books = [{"book_list_id": i, "title": f"{value} {i}"} for i in range(n)]
    label = next((b["label"] for b in broad.TOPICS["백엔드"]["branches"] if b["value"] == value), value)
    return broad.Group(label, value, books, list(range(n)), f"{value} 백엔드 로드맵")


class FlowTest(BuiltinSynonyms):
    """respond() 전체 — 분석·검색·작성기만 대체."""

    gather_books = [{"book_list_id": 1, "title": "책"}]

    def run_respond(self, message, history=(), p=None, analysis=None):
        self.analyze = mock.AsyncMock(return_value=analysis or QueryAnalysis(intent="goal_oriented", keywords=["백엔드"], stage_queries=["Python 입문"]))
        self.gather = mock.AsyncMock(return_value=SearchResult(format="roadmap", candidates=self.gather_books))
        self.compose = mock.AsyncMock(return_value=mock.Mock(
            envelope={"schema_version": "rf-1", "intent": "goal_oriented", "format": "roadmap", "blocks": [{"type": "text", "content": "x"}]},
            retried=False, fallback=False, errors=[], dropped_ids=[], dropped_blocks=[]))
        trace = Trace()
        with mock.patch.multiple(respond_module, analyze_question=self.analyze, gather_candidates=self.gather, compose=self.compose), \
             mock.patch.object(broad, "group_books", mock.AsyncMock(return_value=[group("Java"), group("Python")])), \
             mock.patch.object(broad, "all_books", mock.AsyncMock(return_value=[{"book_list_id": 7, "title": "자바의 정석"}])):
            out = asyncio.run(respond_module.respond(message, list(history), [], trace=trace, pending=p))
        return out, [n["node"] for n in trace.nodes]

    def test_find_broad_topic_is_not_continued_from_history(self):
        """"백엔드 책 찾아줘"는 목록 질문 → 앞에서 파이썬이라고 했어도 추천 질문으로 이어 붙이지 않음."""
        history = [{"role": "user", "content": "파이썬으로 공부하고 있어"}, {"role": "assistant", "content": "네"}]
        _, nodes = self.run_respond("백엔드 책 찾아줘", history)
        self.assertNotIn("resolve", nodes)

    def test_ask_then_answer(self):
        out, nodes = self.run_respond(QUESTION)
        env = out.envelope
        self.assertEqual((env["format"], nodes), ("clarify", ["analyze", "route", "server"]))
        for b in env["blocks"]:
            BlockAdapter.validate_python(b)
        self.assertEqual(env["blocks"][1]["options"], ["Java · Spring", "Python · Django", "아직 모르겠어요"])
        p = RespondRequest(message="x", pending=env["pending"]).pending
        history = [{"role": "user", "content": QUESTION}, {"role": "assistant", "content": out.summary}]
        out, nodes = self.run_respond("파이썬이요", history, p)
        self.assertEqual((out.envelope["format"], nodes[0]), ("roadmap", "resolve"))
        self.assertEqual(out.meta["clarify"], {"topic": "백엔드", "result": "answer", "values": ["Python"], "by": "rule"})
        self.assertEqual(self.analyze.call_args.args[:2], (normalize_question(f"{QUESTION} (사용 언어: Python)"), []))
        self.assertEqual(self.gather.call_args.args[3], {7})        # 자바 책은 검색에서 제외
        self.assertIn("사용 언어: Python", self.gather.return_value.notices[0])
        self.assertNotIn("pending", out.envelope)

    def test_unknown_shows_groups_without_analyzing(self):
        out, nodes = self.run_respond("아직 모르겠어요", p=pending())
        self.assertEqual((out.envelope["format"], nodes), ("book_groups", ["resolve", "route", "server"]))
        self.assertIn("아직 정하지 않았다면", out.envelope["blocks"][0]["content"])
        self.analyze.assert_not_called()

    def test_missing_language_is_noticed(self):
        self.run_respond("C언어로 하고 있어요", p=pending())
        self.assertTrue(any("라운지에 C(으)로 된 백엔드 책이 없습니다" in n for n in self.gather.return_value.notices))
        with mock.patch.object(clarify, "invoke_json", mock.AsyncMock(return_value={"result": "answer", "values": ["Scala"]})):
            self.run_respond("스칼라로 하고 있어요", p=pending())        # 사전에 없는 언어
            self.assertTrue(any("Scala(으)로 된" in n for n in self.gather.return_value.notices))
            self.gather_books = [{"book_list_id": 1, "title": "스칼라 웹 서버"}]        # 한글 제목이어도 있는 것으로 봄
            self.run_respond("스칼라로 하고 있어요", p=pending())
            self.assertFalse(any("없습니다" in n for n in self.gather.return_value.notices))
        self.run_respond("파이썬이요", p=pending())
        self.assertFalse(any("없습니다" in n for n in self.gather.return_value.notices))

    def test_new_question_starts_over(self):
        with mock.patch.object(clarify, "invoke_json", mock.AsyncMock(return_value={"result": "new_question"})):
            out, _ = self.run_respond("SQLD 책 추천해줘", p=pending(), analysis=QueryAnalysis(intent="career_certification", keywords=["SQLD"]))
        self.assertEqual(self.analyze.call_args.args[0], "SQLD 책 추천해줘")
        self.assertNotIn("clarify", out.meta)

    def test_keyword_only_question_becomes_recommendation(self):
        out, _ = self.run_respond("백엔드", analysis=QueryAnalysis(intent="keyword_search", keywords=["백엔드"]))
        self.assertEqual(out.envelope["pending"]["analysis"]["intent"], "specific_search")

    def test_broken_pending_is_ignored(self):
        for bad in ({"topic": 1}, "x", {"analysis": {}}, []):
            self.assertIsNone(RespondRequest(message="x", pending=bad).pending)


class PlainFindTest(unittest.TestCase):
    """"○○ 책 찾아줘"는 직전 대화와 상관없이 항상 목록 조회."""

    def intent(self, question, intent="specific_search", keywords=("Django",)):
        return _complete(QueryAnalysis(intent=intent, keywords=list(keywords)), question).intent

    def test_list(self):
        for q in ("DJANGO 책 찾아줘", "DJANGO 책 찾아줘.", "장고 도서 찾아줘", "장고 관련 책 좀 찾아주세요", "장고에 대한 책을 찾아봐줘", "장고 책들 다 찾아줘요"):
            self.assertEqual(self.intent(q), "keyword_search", q)

    def test_with_condition_stays(self):
        for q in ("입문자용 장고 책 찾아줘", "실습 위주 장고 책 찾아줘", "파이썬 장고 책 찾아줘", "장고 책 추천해줘", "장고 배포 책 찾아줘"):
            self.assertEqual(self.intent(q), "specific_search", q)
        self.assertEqual(self.intent("장고 책 찾아줘", "level_based"), "level_based")

    def test_without_llm(self):
        self.assertEqual(fallback_analysis("장고 책 찾아줘").intent, "specific_search")
        self.assertEqual(_complete(fallback_analysis("장고 책 찾아줘"), "장고 책 찾아줘").intent, "keyword_search")
        self.assertEqual(extract_search_keyword("장고 책 찾아줘"), "장고")
        self.assertFalse(is_plain_find("책 찾아줘", ["장고"]))
