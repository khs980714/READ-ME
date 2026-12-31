"""개발자 페이지 테스트 (FastAPI·Discord 호출은 mock).

    docker exec read-me-backend-1 python manage.py test devtools --keepdb
"""

import json
from datetime import datetime, timedelta
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.tests import ADMIN_NAMES, AuthTestCase
from books.models import Author, Book, BookList, Publisher
from chat.models import ChatMessage, ChatQueryStat, ChatSession

from . import benchmark, client, conf, health
from .models import BenchmarkCase, BenchmarkRun, BenchmarkVector, DevSetting, ModelHealth, Role

KST = health.KST


def result(role, ok=True, model="m1", code="TIMEOUT"):
    return {"role": role, "provider": "nvidia", "model": model, "ok": ok,
            "error_code": "" if ok else code, "error_message": "" if ok else "응답 없음", "latency_ms": 10}


def make_book(code: str, title: str) -> BookList:
    author, _ = Author.objects.get_or_create(name="저자")
    publisher, _ = Publisher.objects.get_or_create(name="출판사")
    bl = BookList.objects.create(title=title, author=author, publisher=publisher, description=f"{title} 소개")
    Book.objects.create(book_code=code, book_list=bl)
    return bl


class HealthScheduleTest(TestCase):
    def test_interval_follows_korean_time(self):
        def at(hour, minute=0):
            return health.interval_at(datetime(2026, 12, 30, hour, minute, tzinfo=KST))
        self.assertEqual(at(0), timedelta(hours=1))
        self.assertEqual(at(7, 59), timedelta(hours=1))
        self.assertEqual(at(8), timedelta(minutes=30))
        self.assertEqual(at(23, 59), timedelta(minutes=30))

    def test_counts_from_last_question_or_check(self):
        now = datetime(2026, 12, 30, 14, 0, tzinfo=KST)
        self.assertEqual(health.next_check_at(now), now)    # 점검한 적 없으면 바로
        ModelHealth.objects.create(role="answer", ok=True, checked_at=now - timedelta(minutes=40))
        self.assertLess(health.next_check_at(now), now)
        stat = ChatQueryStat.objects.create(date=now.date())
        ChatQueryStat.objects.filter(pk=stat.pk).update(created_at=now - timedelta(minutes=10))
        self.assertEqual(health.next_check_at(now), now + timedelta(minutes=20))    # 방금 질문이 성공했으면 미룸

    def test_rechecks_soon_while_broken(self):
        now = datetime(2026, 12, 30, 14, 0, tzinfo=KST)
        ModelHealth.objects.create(role="answer", ok=False, checked_at=now)
        ChatQueryStat.objects.create(date=now.date())      # 질문이 성공해도 미루지 않음
        self.assertEqual(health.next_check_at(now), now + timedelta(minutes=5))

    def _loop(self, synced: list[bool], clock: list[int]) -> int:
        """sync_local 결과와 그때의 시각(초)을 차례로 넣고 돌렸을 때 점검한 횟수."""
        class Stop(BaseException):
            pass
        cmd = "devtools.management.commands.monitor_models"
        now = [0]

        def sync():
            if not synced:
                raise Stop
            now[0] = clock.pop(0)
            return synced.pop(0)

        with mock.patch.object(health, "run_check", return_value=[]) as run, \
             mock.patch(f"{cmd}.close_old_connections"), mock.patch.object(client, "sync_local", side_effect=sync), \
             mock.patch(f"{cmd}.time") as time:
            time.monotonic.side_effect = lambda: now[0]
            with self.assertRaises(Stop):
                call_command("monitor_models", "--loop")
        return run.call_count

    def test_loop_waits_for_model_server_to_start(self):
        self.assertEqual(self._loop([False, False], [0, 20]), 0)            # 켜지는 중에는 점검하지 않음
        self.assertEqual(self._loop([False, False, True], [0, 20, 40]), 1)  # 켜지면 바로 점검
        self.assertEqual(self._loop([False, False], [0, 180]), 1)           # 계속 꺼져 있으면 고장으로 점검
        self.assertEqual(self._loop([False, True, False], [0, 20, 200]), 1)  # 다시 꺼지면 처음부터 기다림

    def test_loop_checks_immediately_on_first_run(self):
        class Stop(BaseException):
            pass
        cmd = "devtools.management.commands.monitor_models"
        with mock.patch.object(health, "run_check", return_value=[]) as run, \
             mock.patch(f"{cmd}.close_old_connections"), mock.patch.object(client, "sync_local") as sync, \
             mock.patch(f"{cmd}.time.sleep", side_effect=Stop):
            with self.assertRaises(Stop):
                call_command("monitor_models", "--loop")
        run.assert_called_once()
        sync.assert_called_once_with()


@override_settings(DISCORD_ALERT_WEBHOOK_URL="https://discord.test/hook")
class HealthAlertTest(TestCase):
    def run_check(self, *results):
        with mock.patch.object(client, "check", side_effect=list(results)) as check, \
             mock.patch.object(health.httpx, "post") as post:
            health.run_check()
        return check, post

    def test_alerts_once_when_broken_and_once_when_recovered(self):
        bad, good = [result("answer", ok=False)], [result("answer")]
        _, post = self.run_check(bad, bad)
        self.assertIn("TIMEOUT", post.call_args.kwargs["json"]["content"])
        _, post = self.run_check(bad, bad)
        post.assert_not_called()                # 같은 고장이 이어지면 다시 알리지 않음
        _, post = self.run_check(good)
        self.assertIn("복구", post.call_args.kwargs["json"]["content"])

    def test_transient_failure_is_retried(self):
        check, post = self.run_check([result("answer", ok=False), result("embedding")], [result("answer")])
        self.assertEqual([t["role"] for t in check.call_args.args[0]], ["answer"])
        post.assert_not_called()
        self.assertTrue(health.latest()["answer"].ok)

    def test_model_server_down_marks_every_role(self):
        self.run_check(client.ModelApiError("CONNECTION", "연결 실패"))
        self.assertEqual({r: h.ok for r, h in health.latest().items()}, dict.fromkeys(Role.values, False))
        _, post = self.run_check([result(r) for r in Role.values])
        self.assertIn("복구", post.call_args.kwargs["json"]["content"])     # 서버가 살아나면 복구 알림

    def test_alerts_recovery_when_model_is_replaced(self):
        self.run_check([result("answer", ok=False)], [result("answer", ok=False)])
        with mock.patch.object(health.httpx, "post") as post:
            health.record_and_notify([result("answer")], ModelHealth.Trigger.MANUAL)
        self.assertIn("복구", post.call_args.kwargs["json"]["content"])


class BenchmarkTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        with mock.patch("books.signals.threading.Thread"):      # Book 생성 시그널의 수집 파이프라인을 띄우지 않음
            cls.a, cls.b = make_book("D-001", "파이썬"), make_book("D-002", "자바")

    def test_score_ranking(self):
        self.assertEqual(benchmark.score_ranking([5, 1, 2], {1, 2}), {"hit1": 0.0, "p5": 1.0, "r10": 1.0, "mrr": 0.5})
        self.assertEqual(benchmark.score_ranking([5], {1})["mrr"], 0.0)

    def _embed(self, provider, model, texts, input_type):
        return [[2.0, 0.0] if "파이썬" in t else [0.0, 3.0] for t in texts], 7

    def setUp(self):        # 순위 규칙은 FastAPI가 적용 → 기본은 순위를 그대로 돌려줌
        p = mock.patch.object(client, "rank", side_effect=lambda q, kw, vector: [i for i, _ in vector])
        self.rank = p.start()
        self.addCleanup(p.stop)

    def test_coverage_counts_until_last_answer(self):
        ranked = list(range(1, 60))
        relevant = set(range(1, 30)) | {34}         # 30종이 34위까지
        self.assertEqual(benchmark.coverage(ranked, relevant), {"found": 30, "until": 34, "ratio": 0.8824})
        out = benchmark._ranking_output(ranked, relevant, {i: 1 - i / 100 for i in ranked}, {i: f"책{i}" for i in ranked})
        self.assertEqual((out["threshold"], out["mixed_total"], [m["rank"] for m in out["mixed"]]), (0.66, 4, [30, 31, 32, 33]))
        self.assertEqual(benchmark.coverage([1, 2], set()), {"found": 0, "until": 0, "ratio": 0.0})

    def test_embedding_run_compares_vector_and_rules(self):
        BenchmarkCase.objects.create(role="embedding", input="자바 책", expected={"book_codes": ["D-001", "D-404"], "keywords": ["파이썬"]})
        self.rank.side_effect = lambda q, kw, vector: [i for i, _ in reversed(vector)]
        run = BenchmarkRun.objects.create(role="embedding", provider="local", model="m")
        with mock.patch.object(client, "embed", side_effect=self._embed):
            benchmark.execute(run)
        run.refresh_from_db()
        self.assertEqual(self.rank.call_args.args[1], ["파이썬"])
        self.assertEqual((run.metrics["cover"], run.metrics["cover_rules"]), (0.5, 1.0))
        out = run.results.get().output
        self.assertEqual((out["vector"]["until"], out["rules"]["until"], out["skipped"]), (2, 1, 1))
        self.assertEqual(out["vector"]["mixed"][0]["title"], "자바")

    def test_embedding_run_and_vector_cache(self):
        BenchmarkCase.objects.create(role="embedding", input="파이썬 책", expected={"book_codes": ["D-001"]})
        BenchmarkCase.objects.create(role="embedding", input="지워진 책", expected={"book_codes": ["D-999"]})
        with mock.patch.object(client, "embed", side_effect=self._embed) as embed:
            first = BenchmarkRun.objects.create(role="embedding", provider="local", model="m")
            benchmark.execute(first)
            calls = embed.call_count
            second = BenchmarkRun.objects.create(role="embedding", provider="local", model="m")
            benchmark.execute(second)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.status, first.metrics["hit1"], first.metrics["cases"], first.metrics["dim"]), ("done", 1.0, 1, 2))
        self.assertIsNone(first.results.get(seq=2).ok)          # 정답 도서가 없는 문항은 채점 제외
        self.assertEqual(embed.call_count - calls, calls - 1)   # 도서 벡터는 다시 만들지 않음
        self.assertEqual(second.metrics["book_ms"], first.metrics["book_ms"])
        self.assertEqual(BenchmarkVector.objects.count(), 2)
        self.assertEqual([r.pk for r in benchmark.comparison("embedding")], [second.pk])   # 모델마다 최근 1건

    def test_changed_book_is_embedded_again(self):
        BenchmarkCase.objects.create(role="embedding", input="파이썬 책", expected={"book_codes": ["D-001"]})
        with mock.patch.object(client, "embed", side_effect=self._embed) as embed:
            benchmark.execute(BenchmarkRun.objects.create(role="embedding", provider="local", model="m"))
            BookList.objects.filter(pk=self.b.pk).update(description="새 소개")
            embed.reset_mock()
            benchmark.execute(BenchmarkRun.objects.create(role="embedding", provider="local", model="m"))
        passages = [c.args[2] for c in embed.call_args_list if c.args[3] == "passage"]
        self.assertEqual(passages, [["자바\n새 소개"]])

    def test_llm_run_counts_errors_as_wrong(self):
        for text, intent in (("q1", "level_based"), ("q2", "compare"), ("q3", "compare")):
            BenchmarkCase.objects.create(role="analyzer", input=text, expected={"intent": intent})
        replies = [({"intent": "level_based"}, 100), ({"intent": "level_based"}, 200), client.ModelApiError("HTTP 500", "x")]
        run = BenchmarkRun.objects.create(role="analyzer", provider="groq", model="m")
        with mock.patch.object(client, "run", side_effect=replies):
            benchmark.execute(run)
        run.refresh_from_db()
        self.assertEqual((run.status, run.metrics["accuracy"], run.metrics["errors"]), ("done", 0.3333, 1))

    def test_dead_model_fails_with_code(self):
        BenchmarkCase.objects.create(role="embedding", input="q", expected={"book_codes": ["D-001"]})
        run = BenchmarkRun.objects.create(role="embedding", provider="nvidia", model="m")
        with mock.patch.object(client, "embed", side_effect=client.ModelApiError("HTTP 404", "없음")):
            benchmark.execute(run)
        run.refresh_from_db()
        self.assertEqual((run.status, run.error), ("failed", "HTTP 404: 없음"))

    def test_queue_restores_local_model_after_local_runs(self):
        for provider, expected in (("local", 1), ("nvidia", 0)):
            BenchmarkRun.objects.create(role="embedding", provider=provider, model="m")
            with mock.patch.object(benchmark, "execute", side_effect=lambda r: BenchmarkRun.objects.filter(pk=r.pk).delete()), \
                 mock.patch.object(benchmark, "close_old_connections"), mock.patch.object(client, "sync_local") as sync:
                benchmark._drain()
            self.assertEqual(sync.call_count, expected)

    FLOW = {
        "nodes": [
            {"node": "analyze", "provider": "nvidia", "model": "a", "output": {"intent": "level_based"}, "next": "route", "ms": 5, "error": ""},
            {"node": "route", "provider": "", "model": "", "output": {"format": "level_ladder"}, "next": "search", "ms": 0, "error": ""},
            {"node": "search", "provider": "local", "model": "e", "output": {"format": "level_ladder", "books": []}, "next": "compose", "ms": 7, "error": ""},
            {"node": "compose", "provider": "nvidia", "model": "b", "output": {"fallback": False, "books": []}, "next": "", "ms": 9, "error": ""},
        ],
        "error": "", "latency_ms": 21, "intent": "level_based", "format": "level_ladder", "summary": "파이썬 책",
    }

    def flow(self, **changes):
        data = json.loads(json.dumps(self.FLOW))
        for node, output in changes.pop("nodes", {}).items():
            next(n for n in data["nodes"] if n["node"] == node)["output"].update(output)
        return {**data, **changes}

    def test_judge_flow_blames_first_wrong_node(self):
        ids = {"D-001": self.a.pk}
        want = {"intent": "level_based", "format": "level_ladder", "book_codes": ["D-001"], "contains": ["파이썬"]}
        found = {"search": {"books": [{"book_list_id": self.a.pk}]}}
        judge = benchmark.judge_flow
        self.assertEqual(judge(want, self.flow(nodes=found), ids), dict(analyze=True, route=True, search=True, compose=True))
        self.assertEqual(judge(want, self.flow(), ids), dict(analyze=True, route=True, search=False, compose=True))
        # 분석이 틀리면 뒤 노드는 따지지 않음
        self.assertEqual(judge({**want, "intent": "compare"}, self.flow(nodes=found), ids), {"analyze": False})
        self.assertEqual(judge({"format": "roadmap"}, self.flow(), ids), dict(route=False, compose=True))
        # 경로는 맞았지만 검색이 양식을 바꿈 / 도서를 못 찾아 안내로 끝남
        changed = self.flow(nodes={"search": {"format": "book_cards"}}, format="book_cards")
        self.assertIs(judge({"format": "level_ladder"}, changed, ids)["search"], False)
        self.assertIs(judge({"format": "level_ladder"}, self.flow(format="notice"), ids)["search"], False)
        self.assertIs(judge({"format": "level_ladder"}, self.flow(nodes={"compose": {"fallback": True}}), ids)["compose"], False)
        self.assertEqual(judge({}, {**self.flow(), "nodes": [], "error": "x"}, ids), {})

    def test_flow_run_saves_results_and_nodes(self):
        BenchmarkCase.objects.create(role="flow", input="q1", expected={"format": "level_ladder", "intent": "level_based"})
        BenchmarkCase.objects.create(role="flow", input="q2", expected={"format": "level_ladder"})
        BenchmarkCase.objects.create(role="flow", input="q3", expected={"format": "level_ladder"})
        broken = self.flow(error="TIMEOUT: x", format="", summary="")
        broken["nodes"] = broken["nodes"][:1]
        broken["nodes"][0]["error"] = "TIMEOUT: x"
        run = BenchmarkRun.objects.create(role="flow", model="조합")
        replies = [self.flow(nodes={"search": {"books": [{"book_list_id": self.a.pk, "score": 0.5}]}}), broken, client.ModelApiError("HTTP 500", "x")]
        with mock.patch.object(client, "flow", side_effect=replies):
            benchmark.execute(run)
        run.refresh_from_db()
        self.assertEqual((run.status, run.metrics["accuracy"], run.metrics["errors"], run.metrics["search_ms"]), ("done", 0.3333, 2, 7))
        self.assertEqual((run.metrics["analyze_ok"], run.metrics["route_ok"]), (0.5, 1))
        first, second, third = run.results.all()
        self.assertEqual([(n.node, n.next_node, n.ok) for n in first.nodes.all()],
                         [("analyze", "route", True), ("route", "search", True), ("search", "compose", True), ("compose", "", True)])
        self.assertEqual(first.nodes.get(node="search").output["books"][0]["title"], "파이썬")
        self.assertEqual((second.ok, second.nodes.count(), third.ok, third.nodes.count()), (False, 1, False, 0))
        # 문항을 지워도 기록은 남음
        BenchmarkCase.objects.all().delete()
        first.refresh_from_db()
        self.assertEqual((first.case, first.input), (None, "q1"))

    def _two_turns(self, after_summary, after_format="level_ladder"):
        ask = self.flow(nodes={"analyze": {"intent": "goal_oriented"}, "route": {"format": "clarify"}},
                        format="clarify", intent="goal_oriented", pending={"topic": "백엔드"})
        ask["nodes"] = ask["nodes"][:2] + [{**ask["nodes"][3], "node": "server"}]
        answer = self.flow(summary=after_summary, format=after_format, nodes={"compose": {"books": [{"book_list_id": self.b.pk}]}})
        answer["nodes"].insert(0, {"node": "resolve", "provider": "", "model": "", "output": {"result": "answer"}, "next": "analyze", "ms": 1, "error": ""})
        return [ask, answer]

    def test_flow_with_reply(self):
        after = {"format": "level_ladder", "excludes": ["스프링"]}
        case = BenchmarkCase.objects.create(role="flow", input="q", expected={"format": "clarify", "reply": "파이썬이요", "after": after})
        def execute(replies):
            run = BenchmarkRun.objects.create(role="flow", model="조합")
            with mock.patch.object(client, "flow", side_effect=replies) as flow:
                benchmark.execute(run)
            return run.results.get(), flow
        r, flow = execute(self._two_turns("파이썬 책"))
        self.assertEqual((r.ok, r.ms, [t["input"] for t in r.output["turns"]]), (True, 42, ["q", "파이썬이요"]))
        self.assertEqual(flow.call_args_list[1].args[0::2], ("파이썬이요", {"topic": "백엔드"}))
        self.assertEqual([(n.node, n.output.get("turn")) for n in r.nodes.all()][2:5], [("server", None), ("resolve", 2), ("analyze", 2)])
        # 두 번째 응답에 없어야 할 말이 있으면 그 노드가 틀림 (요약에 없어도 도서 제목까지 확인)
        r, _ = execute(self._two_turns("스프링 책"))
        self.assertEqual((r.ok, [n.node for n in r.nodes.filter(ok=False)]), (False, ["compose"]))
        case.expected["after"]["excludes"] = ["자바"]
        case.save()
        self.assertFalse(execute(self._two_turns("책"))[0].ok)
        # 되묻지 않으면 다음 답을 보내지 못해 실패
        r, flow = execute([self.flow()])
        self.assertEqual((r.ok, flow.call_count), (False, 1))

    def test_judge_flow_without_analyze(self):
        """'모르겠어요'는 다시 분석하지 않음 → 유형은 답 확인 노드로 채점."""
        data = self.flow(intent="goal_oriented", format="book_groups", nodes={"route": {"format": "book_groups"}})
        data["nodes"] = [{**data["nodes"][0], "node": "resolve"}, data["nodes"][1], {**data["nodes"][3], "node": "server"}]
        self.assertEqual(benchmark.judge_flow({"intent": "goal_oriented", "format": "book_groups"}, data, {}), {"resolve": True, "route": True})

    def test_single_question_is_not_graded_or_compared(self):
        run = BenchmarkRun.objects.create(role="flow", model="조합", question="아무 질문")
        with mock.patch.object(client, "flow", return_value=self.flow()):
            benchmark.execute(run)
        run.refresh_from_db()
        self.assertEqual((run.status, run.results.get().ok, run.results.get().input), ("done", None, "아무 질문"))
        self.assertEqual({n.ok for n in run.results.get().nodes.all()}, {None})
        self.assertNotIn("accuracy", run.metrics)
        self.assertEqual(benchmark.comparison("flow"), [])

    def test_run_deleted_while_running_is_not_restored(self):
        for text in ("q1", "q2"):
            BenchmarkCase.objects.create(role="flow", input=text, expected={"format": "notice"})
        run = BenchmarkRun.objects.create(role="flow", model="조합")

        def delete_then_reply(*args):
            BenchmarkRun.objects.all().delete()
            return self.flow()
        with mock.patch.object(client, "flow", side_effect=delete_then_reply) as flow:
            benchmark.execute(run)
        self.assertFalse(BenchmarkRun.objects.exists())
        flow.assert_called_once()       # 남은 문항은 실행하지 않음

    def test_judge_answer(self):
        ok, _ = benchmark.judge("answer", {"contains": ["혼자 공부하는 파이썬"]}, {"summary": "추천: 혼자공부하는 파이썬"})
        self.assertTrue(ok)
        ok, actual = benchmark.judge("answer", {"contains": ["자바"]}, {"summary": "파이썬"})
        self.assertFalse(ok)
        self.assertIn("빠진 말: 자바", actual)

    def test_clean_expected(self):
        self.assertEqual(benchmark.clean_expected("embedding", "d-001, D-002,d-001"), {"book_codes": ["D-001", "D-002"]})
        for role, raw in (("embedding", "D-777"), ("analyzer", "x"), ("classifier", ""), ("answer", " , ")):
            with self.assertRaises(benchmark.InvalidCase):
                benchmark.clean_expected(role, raw)

    def test_clean_expected_keeps_turns(self):
        raw = {"format": "clarify", "excludes": "a, b", "reply": " 백엔드 ", "after": {
            "format": "clarify", "reply": "파이썬", "after": {"format": "book_cards", "intent": ""}}}
        self.assertEqual(benchmark.clean_expected("flow", raw), {"format": "clarify", "excludes": ["a", "b"], "reply": "백엔드", "after": {
            "format": "clarify", "reply": "파이썬", "after": {"format": "book_cards"}}})
        too_deep = {"format": "clarify", "reply": "x", "after": raw}
        for bad in (too_deep, {"format": "roadmap", "reply": "x"}, {"format": "clarify", "reply": "x"}):
            with self.assertRaises(benchmark.InvalidCase):
                benchmark.clean_expected("flow", bad)
        self.assertEqual(benchmark.clean_expected("embedding", {"book_codes": "D-001", "keywords": "파이썬, 웹", "holdout": True}),
                         {"book_codes": ["D-001"], "keywords": ["파이썬", "웹"], "holdout": True})

    def test_interrupted_runs_are_closed(self):
        run = BenchmarkRun.objects.create(role="answer", provider="groq", model="m", status="running")
        benchmark.fail_interrupted()
        run.refresh_from_db()
        self.assertEqual(run.status, "failed")


CATALOG = {
    "providers": [
        {"id": "local", "label": "Local", "kinds": ["embedding"], "ready": True, "error": "", "llm": [],
         "embedding": [{"id": "same", "space": "s1"}, {"id": "other", "space": "s2"}]},
    ],
    "current": {"embedding": {"provider": "nvidia", "model": "nim", "space": "s1"}},
}


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES, DISCORD_ALERT_WEBHOOK_URL="")     # .env 값에 영향받지 않게
class DevPageTest(AuthTestCase):
    def post(self, name, data, **kwargs):
        return self.client.post(reverse(f"devtools:{name}", **kwargs), json.dumps(data), content_type="application/json")

    def test_admin_only(self):
        urls = [reverse(f"devtools:{n}") for n in ("api_catalog", "api_status", "api_benchmark", "api_benchmark_history", "api_benchmark_books", "api_cases")]
        for login in (lambda: None, lambda: self.login_discord(self.student), lambda: self.login_discord(self.manager)):
            login()
            self.assertRedirects(self.client.get(reverse("devtools:index")), reverse("books:list"), fetch_redirect_response=False)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.post("api_settings", {"streaming": True}).status_code, 403)
        self.assertFalse(DevSetting.objects.exists())

    def test_page_and_nav(self):
        self.login_admin()
        self.assertContains(self.client.get(reverse("devtools:index")), "모델 벤치마크")
        self.assertContains(self.client.get(reverse("books:list")), "개발자</a>")

    def test_streaming_toggle(self):
        self.login_admin()
        self.assertEqual(self.post("api_settings", {"streaming": "yes"}).status_code, 400)
        self.post("api_settings", {"streaming": True})
        self.assertTrue(conf.streaming_enabled())

    def test_model_is_saved_only_when_it_answers(self):
        self.login_admin()
        body = {"role": "answer", "provider": "nvidia", "model": "m2"}
        with mock.patch.object(client, "check", return_value=[result("answer", ok=False)]):
            r = self.post("api_settings", body)
        self.assertEqual(r.status_code, 409)
        self.assertIn("TIMEOUT", r.json()["error"])
        with mock.patch.object(client, "check", return_value=[result("answer", model="m2")]):
            self.assertEqual(self.post("api_settings", body).status_code, 200)
        saved = DevSetting.objects.get(key="model.answer")
        self.assertEqual((saved.value, saved.updated_by), ({"provider": "nvidia", "model": "m2"}, self.staff))
        self.assertTrue(health.latest()["answer"].ok)       # 서버 상태에도 바로 반영

    def test_incompatible_embedding_is_blocked(self):
        self.login_admin()
        with mock.patch.object(client, "catalog", return_value=CATALOG), \
             mock.patch.object(client, "check", return_value=[result("embedding")]), \
             mock.patch.object(client, "sync_local") as sync:
            blocked = self.post("api_settings", {"role": "embedding", "provider": "local", "model": "other"})
            allowed = self.post("api_settings", {"role": "embedding", "provider": "local", "model": "same"})
        self.assertEqual((blocked.status_code, allowed.status_code), (409, 200))
        self.assertIn("도서 벡터", blocked.json()["error"])
        sync.assert_called_once_with(force=True)        # 저장된 선택에 맞춰 로컬 모델을 올리거나 내림

    def test_failed_local_check_restores_selection(self):
        self.login_admin()
        with mock.patch.object(client, "catalog", return_value=CATALOG), \
             mock.patch.object(client, "check", return_value=[result("embedding", ok=False)]), \
             mock.patch.object(client, "sync_local") as sync:
            self.assertEqual(self.post("api_settings", {"role": "embedding", "provider": "local", "model": "same"}).status_code, 409)
        sync.assert_called_once_with(force=True)

    def test_case_crud(self):
        self.login_admin()
        r = self.post("api_cases", {"role": "analyzer", "input": "SQL 입문", "expected": "level_based"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.post("api_cases", {"role": "analyzer", "input": "SQL 입문", "expected": "compare"}).status_code, 409)
        url = reverse("devtools:api_case", args=[r.json()["id"]])
        self.client.patch(url, json.dumps({"is_active": False}), content_type="application/json")
        case = BenchmarkCase.objects.get()
        self.assertEqual((case.is_active, case.expected), (False, {"intent": "level_based"}))
        self.client.delete(url)
        self.assertFalse(BenchmarkCase.objects.exists())

    def test_books_for_picker(self):
        with mock.patch("books.signals.threading.Thread"):
            make_book("D-020", "나중")
            first = make_book("D-010", "먼저")
            Book.objects.create(book_code="D-011", book_list=first)
            BookList.objects.filter(pk=make_book("D-001", "소개 없음").pk).update(description="")
            Book.objects.filter(pk=make_book("D-002", "비활성").books.get().pk).update(is_active=False)
        self.login_admin()
        books = self.client.get(reverse("devtools:api_benchmark_books")).json()["books"]
        self.assertEqual([(b["title"], b["codes"]) for b in books], [("먼저", ["D-010", "D-011"]), ("나중", ["D-020"])])

    def test_history_filters_and_pages(self):
        now = timezone.now()
        for n in range(23):
            BenchmarkRun.objects.create(role="embedding" if n % 2 else "analyzer", provider="local", model=f"m{n}", status="done",
                                        finished_at=now + timedelta(minutes=n))
        BenchmarkRun.objects.create(role="analyzer", provider="local", model="실패", status="failed")
        self.login_admin()
        get = lambda **q: self.client.get(reverse("devtools:api_benchmark_history"), q).json()      # noqa: E731
        first = get()
        self.assertEqual((first["runs"][0]["model"], len(first["runs"]), first["has_next"]), ("m22", 20, True))
        self.assertEqual((len(get(page=2)["runs"]), get(page=2)["has_next"], len(get(page="x")["runs"])), (3, False, 20))
        self.assertEqual({r["role"] for r in get(role="embedding")["runs"]}, {"embedding"})
        self.assertEqual([r["model"] for r in get(q="M21")["runs"]], ["m21"])

    def test_flow_start(self):
        self.login_admin()
        m = {"provider": "nvidia", "model": "a"}
        body = {"role": "flow", "models": {"analyzer": m, "answer": m, "embedding": {"provider": "local", "model": "same"}}, "question": " q "}
        with mock.patch.object(client, "catalog", return_value=CATALOG), mock.patch.object(benchmark.threading, "Thread"):
            r = self.post("api_benchmark", body)
            bad = self.post("api_benchmark", {**body, "models": {**body["models"], "embedding": {"provider": "local", "model": "other"}}})
            missing = self.post("api_benchmark", {**body, "models": {"analyzer": m}})
        run = BenchmarkRun.objects.get(pk=r.json()["ids"][0])
        self.assertEqual((run.question, run.model, run.role_models["analyzer"]), ("q", "분석 a · 답변 a · 임베딩 same", m))
        self.assertEqual((bad.status_code, missing.status_code), (409, 400))

    def test_flow_case(self):
        self.login_admin()
        r = self.post("api_cases", {"role": "flow", "input": "q", "expected": {"format": "roadmap", "intent": "", "contains": "a, b"}})
        self.assertEqual((r.status_code, r.json()["expected"]), (201, {"format": "roadmap", "contains": ["a", "b"]}))
        self.assertEqual(self.post("api_cases", {"role": "flow", "input": "q2", "expected": {"format": "x"}}).status_code, 400)

    def test_benchmark_start_queues_each_model_once(self):
        self.login_admin()
        body = {"role": "analyzer", "models": [{"provider": "groq", "model": "a"}, {"provider": "groq", "model": "a"}]}
        with mock.patch.object(benchmark.threading, "Thread"):
            self.assertEqual(self.post("api_benchmark", body).json()["added"], 1)
        self.assertEqual(self.post("api_benchmark", {"role": "analyzer", "models": []}).status_code, 400)

    def test_status_lists_models_without_history(self):
        self.login_admin()
        with mock.patch.object(health, "services", return_value=[]):
            data = self.client.get(reverse("devtools:api_status")).json()
        self.assertEqual([m["ok"] for m in data["models"]], [None] * 4)
        self.assertFalse(data["alert_ready"])


class StreamingChatTest(TestCase):
    """스트리밍을 켰을 때의 /chat/ 메시지 전송."""

    SID = "11111111-1111-4111-8111-111111111111"

    def setUp(self):
        cache.clear()
        conf.save(conf.STREAMING_KEY, True)

    def send(self, lines):
        resp = mock.MagicMock(status_code=200)
        resp.iter_lines.return_value = [json.dumps(x) for x in lines]
        with mock.patch("config.model_server.httpx.stream") as stream:
            stream.return_value.__enter__.return_value = resp
            r = self.client.post(reverse("chat:api_send_message", args=[self.SID]), json.dumps({"message": "안녕"}),
                                 content_type="application/json", headers={"accept": "text/event-stream"})
            body = b"".join(r.streaming_content).decode()
        return [json.loads(p[6:]) for p in body.split("\n\n") if p]

    def test_events_then_saved(self):
        envelope = {"schema_version": "rf-1", "intent": "out_of_scope", "format": "notice",
                    "blocks": [{"type": "notice", "level": "info", "content": "IT 도서만"}]}
        events = self.send([
            {"type": "stage", "stage": "analyze"}, {"type": "text", "content": "IT"},
            {"type": "final", "data": {"envelope": envelope, "summary": "IT 도서만", "question_type": "out_of_scope",
                                       "recommendations": [], "meta": {}}}])
        self.assertEqual([e["type"] for e in events], ["stage", "text", "done"])
        self.assertEqual(events[-1]["session"]["id"], self.SID)
        self.assertEqual(ChatMessage.objects.count(), 2)

    def test_failure_removes_new_session(self):
        for lines, error in (([{"type": "error", "status": 429}], "busy"), ([{"type": "stage", "stage": "analyze"}], "model_error")):
            events = self.send(lines)
            self.assertEqual((events[-1]["type"], events[-1]["error"]), ("error", error))
            self.assertFalse(ChatSession.objects.exists())

    def test_falls_back_to_json_when_off(self):
        conf.save(conf.STREAMING_KEY, False)
        with mock.patch("chat.services._call_model_server", return_value={"envelope": {"blocks": []}}):
            r = self.client.post(reverse("chat:api_send_message", args=[self.SID]), json.dumps({"message": "안녕"}),
                                 content_type="application/json", headers={"accept": "text/event-stream"})
        self.assertEqual(r["Content-Type"], "application/json")
