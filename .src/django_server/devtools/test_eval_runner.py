"""모델 평가 실행·API 테스트 (FastAPI 호출은 mock, 기다리는 시간은 건너뜀)."""

import json
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.tests import ADMIN_NAMES, AuthTestCase
from books.models import Category

from . import benchmark, client, conf, eval_runner
from .models import Area, BenchmarkCase, BenchmarkRun, DevSetting
from .tests import make_book

LIMIT = client.ModelApiError("HTTP 429", "한도")


def reply(intent="level_based", version="v1"):
    a = {"intent": intent, "keywords": []}
    return {"analysis": a, "raw": dict(a), "prompt_version": version}, 100


class RunnerTest(TestCase):
    def setUp(self):
        self.cases = [BenchmarkCase.objects.create(role=Area.EVAL, input=q, expected={"answers": {"intent": [["level_based"]]}}) for q in "ab"]
        BenchmarkCase.objects.create(role=Area.EVAL, input="정답 없음", expected={})
        BenchmarkCase.objects.create(role=Area.EVAL, input="지운 질문", expected=self.cases[0].expected, is_active=False)
        self.sleep = self.enterContext(mock.patch.object(eval_runner.time, "sleep"))
        self.enterContext(mock.patch.object(eval_runner.logger, "warning"))
        self.enterContext(mock.patch.object(benchmark, "_worker", None))       # 가짜 스레드가 다른 테스트에 남지 않게

    def run_eval(self, replies, run=None, reps=1, role=Area.EVAL_ANALYZER):
        run = run or BenchmarkRun.objects.create(role=role, provider="nvidia", model="m", metrics={"reps": reps})
        with mock.patch.object(client, "run", side_effect=replies) as call:
            benchmark.execute(run)
        run.refresh_from_db()
        return run, [c.args[3] for c in call.call_args_list]

    def resume(self, run, replies):
        with mock.patch.object(benchmark.threading, "Thread"):
            self.assertTrue(benchmark.resume(run.pk))
        run.refresh_from_db()
        return self.run_eval(replies, run)

    def test_repeats_whole_round_first(self):
        run, asked = self.run_eval([reply()] * 4, reps=2)
        self.assertEqual(asked, ["a", "b", "a", "b"])       # 정답이 없거나 지운 질문은 보내지 않음
        self.assertEqual((run.status, run.total, run.progress), ("done", 4, 4))
        self.assertEqual({k: run.metrics[k] for k in ("ms", "errors", "cases", "prompt_version")},
                         {"ms": 100, "errors": 0, "cases": 2, "prompt_version": "v1"})
        self.assertEqual([r.output["nth"] for r in run.results.all()], [1, 1, 2, 2])

    def test_rate_limit_waits_and_continues(self):
        run, asked = self.run_eval([LIMIT, LIMIT, reply(), reply()])
        self.assertEqual((run.status, asked), ("done", ["a", "a", "a", "b"]))
        self.assertEqual((run.results.count(), run.metrics["errors"]), (2, 0))      # 오답으로 남지 않음
        self.assertGreaterEqual(sum(c.args[0] for c in self.sleep.call_args_list), 30)     # 10초 + 20초

    def test_pauses_when_limit_lasts_then_resumes(self):
        run, _ = self.run_eval([reply()] + [LIMIT] * 6)
        self.assertEqual((run.status, run.error, run.results.count(), eval_runner.can_resume(run)), ("failed", "HTTP 429: 한도", 1, True))
        self.assertEqual(eval_runner.shown_runs(Area.EVAL_ANALYZER), [run])     # 완료한 적이 없으면 멈춘 실행
        run, asked = self.resume(run, [reply()])
        self.assertEqual((run.status, asked), ("done", ["b"]))      # 받은 응답은 다시 요청하지 않음

    def test_stop_keeps_response_in_flight(self):
        def stop_then_reply(*args, **kwargs):
            eval_runner.stop(BenchmarkRun.objects.get().pk)
            return reply()
        run, asked = self.run_eval(stop_then_reply)
        self.assertEqual((run.status, run.error, asked, run.results.count()), ("failed", "중지했습니다.", ["a"], 1))
        run, asked = self.resume(run, [reply()])
        self.assertEqual((run.status, asked), ("done", ["b"]))

    def test_restart_keeps_responses(self):
        run, _ = self.run_eval([reply()] + [LIMIT] * 6)
        BenchmarkRun.objects.update(status="running")
        benchmark.fail_interrupted()
        run.refresh_from_db()
        self.assertEqual((run.results.count(), eval_runner.can_resume(run)), (1, True))

    def test_stopped_while_queued_is_not_run(self):
        run = BenchmarkRun.objects.create(role=Area.EVAL_ANALYZER, provider="nvidia", model="m")
        eval_runner.stop(run.pk)
        self.assertEqual(self.run_eval([], run)[0].status, "failed")

    def test_edited_question_is_asked_again(self):
        run, _ = self.run_eval([reply()] + [LIMIT] * 6)
        BenchmarkCase.objects.filter(pk=self.cases[0].pk).update(input="a2")
        self.assertEqual(self.resume(run, [reply(), reply()])[1], ["a2", "b"])

    def test_format_error_is_an_answer(self):
        for code in ("FORMAT", "ValueError", "JSONDecodeError", "ValidationError"):
            run, _ = self.run_eval([client.ModelApiError(code, "x"), reply()])
            first = run.results.first()
            self.assertEqual((run.status, first.output, run.metrics["errors"]), ("done", {"nth": 1, "format_error": True}, 0))

    def test_single_rejection_is_left_out(self):
        run, _ = self.run_eval([client.ModelApiError("HTTP 400", "x"), reply()])
        self.assertEqual((run.status, run.results.count(), run.metrics["errors"]), ("done", 1, 1))

    def test_unusable_model_stops_after_three(self):
        run, asked = self.run_eval([client.ModelApiError("HTTP 404", "없음")] * 9, reps=3)
        self.assertEqual((run.status, run.error, len(asked), eval_runner.can_resume(run)), ("failed", "HTTP 404: 없음", 3, False))

    def test_changed_prompt_is_not_mixed(self):
        run, _ = self.run_eval([reply()] + [LIMIT] * 6)
        run, _ = self.resume(run, [reply(version="v2")])
        self.assertEqual((run.status, run.results.count(), eval_runner.can_resume(run)), ("failed", 1, False))

    def test_shows_last_finished_run(self):
        done, _ = self.run_eval([reply()] * 2)
        self.run_eval([reply()] + [LIMIT] * 6)
        self.assertEqual(eval_runner.shown_runs(Area.EVAL_ANALYZER), [done])

    def test_embedding(self):
        with mock.patch("books.signals.threading.Thread"):
            py, java = make_book("D-001", "파이썬"), make_book("D-002", "자바")
        BenchmarkCase.objects.create(role=Area.EVAL, input="파이썬 책", expected={
            "answers": {"keywords": [["Python", "파이썬"]]}, "book_codes": ["D-001"]})
        embed = lambda p, m, texts, kind, normalize=False: ([[2.0, 0.0] if "파이썬" in t else [1.0, 1.0] for t in texts], 7)     # noqa: E731
        run = BenchmarkRun.objects.create(role=Area.EVAL_EMBEDDING, provider="local", model="m", metrics={"reps": 1})
        with mock.patch.object(client, "embed", side_effect=embed) as call, \
             mock.patch.object(client, "rank", side_effect=lambda q, k, v: [i for i, _ in reversed(v)]):
            benchmark.execute(run)
        run.refresh_from_db()
        out = run.results.get().output
        self.assertEqual((run.status, [i for i, _ in out["ranked"]], out["rules"], out["keywords"]),
                         ("done", [py.pk, java.pk], [java.pk, py.pk], ["Python"]))
        self.assertAlmostEqual(out["ranked"][1][1], 0.70710678, places=6)      # 반올림하지 않은 유사도
        self.assertTrue(call.call_args.kwargs["normalize"])
        self.sleep.assert_not_called()      # 로컬 모델은 간격을 두지 않음


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES, EVAL_CALL_INTERVAL_SEC=2)
class EvalApiTest(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(benchmark, "_worker", None))

    def send(self, method, name, data=None, *args):
        return getattr(self.client, method)(reverse(f"devtools:{name}", args=args), json.dumps(data or {}), content_type="application/json")

    def test_admin_only(self):
        for login in (lambda: None, lambda: self.login_discord(self.student), lambda: self.login_discord(self.manager)):
            login()
            self.assertEqual(self.client.get(reverse("devtools:api_eval")).status_code, 403)
            for method, name, *args in (("post", "api_eval_cases"), ("patch", "api_eval_case", 1), ("delete", "api_eval_case", 1),
                                        ("patch", "api_eval_settings"), ("post", "api_eval_runs"), ("post", "api_eval_stop", 1),
                                        ("post", "api_eval_resume", 1)):
                self.assertEqual(self.send(method, name, {}, *args).status_code, 403)

    def test_cases(self):
        Category.objects.get_or_create(name="웹 개발")
        with mock.patch("books.signals.threading.Thread"):
            make_book("D-001", "장고")
        self.login_admin()
        r = self.send("post", "api_eval_cases", {"input": " 장고 책 ", "book_codes": ["d-001", "D-001"], "answers": {
            "keywords": [["Django", "장고", "django"], ["UX/UI"], [" "]], "domains": [["웹 개발"]], "intent": [["specific_search"]], "goal": []}})
        self.assertEqual(r.status_code, 201)
        pk = r.json()["id"]
        self.assertEqual(BenchmarkCase.objects.get().expected, {"book_codes": ["D-001"], "answers": {
            "keywords": [["Django", "장고"], ["UX/UI"]], "domains": [["웹 개발"]], "intent": [["specific_search"]]}})
        self.assertEqual(self.send("post", "api_eval_cases", {"input": "장고 책"}).status_code, 409)
        for bad in ({"intent": [["x"]]}, {"domains": [["요리"]]}, {"level": [["왕초보"]]}, {"exam_type": [["면접"]]}, {"x": []},
                    {"keywords": "a"}, {"keywords": ["a"]}, {"keywords": [[str(n)] for n in range(21)]}):
            self.assertEqual(self.send("patch", "api_eval_case", {"answers": bad}, pk).status_code, 400, bad)
        self.assertEqual(self.send("patch", "api_eval_case", {"book_codes": ["D-999"]}, pk).status_code, 400)

        case = BenchmarkCase.objects.get()
        case.expected["holdout"] = True
        case.save()
        self.send("patch", "api_eval_case", {"answers": {"keywords": []}}, pk)      # 보낸 항목만 바뀜
        case.refresh_from_db()
        self.assertEqual((sorted(case.expected["answers"]), case.expected["book_codes"], case.expected["holdout"]),
                         (["domains", "intent"], ["D-001"], True))

        self.send("delete", "api_eval_case", None, pk)
        self.assertEqual(self.client.get(reverse("devtools:api_eval")).json()["cases"], [])
        r = self.send("post", "api_eval_cases", {"input": "장고 책", "answers": {"level": [["입문"]]}})     # 지운 줄을 되살림
        self.assertEqual((r.status_code, r.json()["id"]), (200, pk))
        case.refresh_from_db()
        self.assertEqual((case.is_active, case.expected), (True, {"answers": {"level": [["입문"]]}, "holdout": True}))

    def test_settings(self):
        self.login_admin()
        for bad in ({"columns": []}, {"columns": ["x"]}, {"rules": {"intent": "some"}}, {"rules": {"x": "all"}}):
            self.assertEqual(self.send("patch", "api_eval_settings", bad).status_code, 400)
        self.assertFalse(DevSetting.objects.exists())
        r = self.send("patch", "api_eval_settings", {"columns": ["level", "intent"], "rules": {"level": "any"}}).json()
        self.assertEqual((r["columns"], r["rules"]["level"], r["rules"]["intent"], r["rules"]["goal"]), (["intent", "level"], "any", "any", "all"))
        self.assertEqual(conf.eval_settings()[0], ["intent", "level"])

    def test_start_asks_when_many_calls(self):
        self.login_admin()
        body = {"analyzers": [{"provider": "nvidia", "model": "a"}, {"provider": "nvidia", "model": "b"}], "reps": 3}
        self.assertEqual(self.send("post", "api_eval_runs", body).status_code, 400)       # 정답 있는 질문이 없음
        BenchmarkCase.objects.bulk_create(BenchmarkCase(role=Area.EVAL, input=str(n), expected={"answers": {"level": [["입문"]]}}) for n in range(83))
        with mock.patch.object(benchmark.threading, "Thread"):
            r = self.send("post", "api_eval_runs", body)
            self.assertEqual((r.status_code, r.json()["confirm"]), (409, {"calls": 498, "seconds": 498 * 4}))
            self.assertFalse(BenchmarkRun.objects.exists())
            r = self.send("post", "api_eval_runs", {**body, "confirmed": True})
            self.assertEqual((r.status_code, r.json()["added"]), (202, 2))
            run = BenchmarkRun.objects.get(pk=r.json()["ids"][0])
            self.assertEqual((run.role, run.metrics), ("eval_analyzer", {"reps": 3}))
            for bad in ({}, {**body, "reps": 0}, {**body, "reps": True}, {"analyzers": [{"provider": "p", "model": str(n)} for n in range(51)]}):
                self.assertEqual(self.send("post", "api_eval_runs", bad).status_code, 400)
            self.assertEqual(self.send("post", "api_eval_stop", None, run.pk).status_code, 200)
            self.assertEqual(self.send("post", "api_eval_stop", None, run.pk).status_code, 409)
            self.assertEqual(self.send("post", "api_eval_resume", None, run.pk).status_code, 202)
            self.assertEqual(self.send("post", "api_eval_resume", None, run.pk).status_code, 409)

    def test_old_benchmark_page_ignores_eval(self):
        BenchmarkRun.objects.create(role=Area.EVAL_ANALYZER, provider="nvidia", model="m", status="done")
        self.login_admin()
        self.assertEqual(self.client.get(reverse("devtools:index")).status_code, 200)
        self.assertEqual(self.client.get(reverse("devtools:api_benchmark_history")).json()["runs"], [])
        self.assertEqual(self.client.get(reverse("devtools:api_benchmark"), {"role": "eval"}).status_code, 400)


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES)
class EvalPageTest(AuthTestCase):
    """화면과 정답표 편집용 API (붙여넣기, 도서 선택)."""

    def setUp(self):
        self.login_admin()
        self.books = [make_book("D-901", "파이썬 입문"), make_book("D-902", "Python 웹")]
        Category.objects.get_or_create(name="데이터베이스")

    def post(self, name, data):
        return self.client.post(reverse(f"devtools:{name}"), json.dumps(data), content_type="application/json")

    def test_admin_only(self):
        self.assertContains(self.client.get(reverse("devtools:eval")), "eval-config")
        self.assertContains(self.client.get(reverse("devtools:index")), reverse("devtools:eval"))
        self.client.cookies.clear()
        self.login_discord(self.manager)
        self.assertDenied(reverse("devtools:eval"))
        self.assertEqual(self.client.get(reverse("devtools:api_eval_books")).status_code, 403)
        self.assertEqual(self.post("api_eval_bulk", {"text": "a\tb"}).status_code, 403)

    def test_paste_matches_columns_by_title(self):
        text = '질문\t분야\t키워드\t도서 코드\r\n"두 줄\n질문"\t데이터베이스\tSQL / 에스큐엘, UX/UI\td-901, D-902\r\n\r\n모르는 분야\t요리\t\t\n없는 책\t\t\tX-1\n\t데이터베이스\t\t\n'
        data = self.post("api_eval_bulk", {"text": text, "columns": ["intent"]}).json()
        self.assertEqual([(c["input"], c["answers"], [b[1] for b in c["books"]]) for c in data["added"]],
                         [("두 줄\n질문", {"domains": [["데이터베이스"]], "keywords": [["SQL", "에스큐엘"], ["UX/UI"]]}, ["D-901", "D-902"])])
        self.assertEqual([p["line"] for p in data["problems"]], [4, 5, 6])
        self.assertIn("요리", data["problems"][0]["reason"])
        self.assertIn("X-1", data["problems"][1]["reason"])

    def test_paste_without_titles_uses_shown_columns(self):
        data = self.post("api_eval_bulk", {"text": "a\t수준별 추천\tD-901\nb\n a \t수준별 추천\nc\t없는 의도\nd\t\t\t\t더", "columns": ["intent"]}).json()
        self.assertEqual([c["answers"] for c in data["added"]], [{"intent": [["level_based"]]}, {}])
        self.assertEqual([p["line"] for p in data["problems"]], [3, 4, 5])       # 같은 질문, 없는 의도, 남는 열
        self.assertEqual(self.post("api_eval_bulk", {"text": "a", "columns": ["nope"]}).status_code, 400)

    def test_books_are_searched_with_synonyms(self):
        ids = {b.pk for b in self.books}
        url = reverse("devtools:api_eval_books")
        cards = {c["id"]: c for c in self.client.get(url).json()["books"]}
        self.assertLessEqual(ids, set(cards))
        self.assertEqual(cards[self.books[0].pk]["codes"], ["D-901"])
        with mock.patch("devtools.eval_views.search_term_groups", return_value=[["파이썬", "Python"]]):
            self.assertLessEqual(ids, set(self.client.get(url, {"q": "파이썬"}).json()["ids"]))
        self.assertEqual(self.client.get(url, {"q": "D-901"}).json()["ids"], [self.books[0].pk])

    def test_answer_books_outside_search_are_sent(self):
        self.post("api_eval_cases", {"input": "q", "book_codes": ["D-901", "D-902"]})
        self.books[0].books.update(is_active=False)
        self.books[1].delete()
        data = self.client.get(reverse("devtools:api_eval")).json()
        self.assertEqual(data["cases"][0]["books"], [[self.books[0].pk, "D-901"], [None, "D-902"]])
        self.assertEqual([b["id"] for b in data["hidden_books"]], [self.books[0].pk])
        self.assertEqual(list(self.client.get(reverse("devtools:api_eval"), {"jobs": 1}).json()), ["jobs"])
