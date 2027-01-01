"""모델 평가 결과 API 테스트 — 저장된 응답을 지금 정답으로 채점."""

from django.test import override_settings
from django.urls import reverse

from accounts.tests import ADMIN_NAMES, AuthTestCase
from books.models import Book, Category

from . import conf
from .models import Area, BenchmarkCase, BenchmarkResult, BenchmarkRun
from .tests import make_book


class ResultTestCase(AuthTestCase):
    def setUp(self):
        self.login_admin()

    def get(self, name, *args, **params):
        return self.client.get(reverse(f"devtools:{name}", args=args), params)

    @staticmethod
    def case(text, **expected):
        return BenchmarkCase.objects.create(role=Area.EVAL, input=text, expected=expected)

    @staticmethod
    def run_of(role, model="m", **extra):
        return BenchmarkRun.objects.create(**{"role": role, "provider": "nvidia", "model": model, "status": "done", **extra})

    @staticmethod
    def add(run, case, output):
        return BenchmarkResult.objects.create(run=run, case=case, seq=run.results.count() + 1, input=case.input, output={"nth": 1, **output})


def said(**analysis):
    a = {"intent": "level_based", **analysis}
    return {"analysis": a, "raw": a}


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES)
class AnalysisTest(ResultTestCase):
    def setUp(self):
        super().setUp()
        conf.save(conf.EVAL_COLUMNS_KEY, ["intent", "keywords", "goal"])
        self.good = self.case("맞음", answers={"intent": [["level_based"]]})
        self.bad = self.case("틀림", answers={"intent": [["level_based"]], "keywords": [["Colab", "코랩"], ["SQL"]]})
        self.empty = self.case("정답 없음")
        self.new = self.case("미평가", answers={"intent": [["compare"]]})
        self.a = self.run_of(Area.EVAL_ANALYZER, "a", metrics={"prompt_version": "v1"})
        self.b = self.run_of(Area.EVAL_ANALYZER, "b")
        self.add(self.a, self.good, said())
        self.add(self.a, self.bad, said(keywords=["코랩", "파이썬", "파이썬"]))
        self.add(self.a, self.bad, {"nth": 2, "format_error": True})
        self.add(self.b, self.bad, said(keywords=["SQL", "파이썬"]))
        self.add(self.b, self.empty, said(goal="취업"))

    def test_models_and_cases(self):
        data = self.get("api_eval_analysis").json()
        self.assertEqual([(m["model"], m["total"], m["cases"], m["targets"]) for m in data["models"]], [
            ("b", {"hit": 2, "total": 3, "pct": 67}, 1, 3), ("a", {"hit": 3, "total": 7, "pct": 43}, 2, 3)])
        self.assertEqual(data["models"][1]["fields"]["keywords"], {"hit": 1, "total": 4, "pct": 25})
        self.assertEqual([(r["id"], r["n"], r["pct"]) for r in data["cases"]],
                         [(self.bad.pk, 3, 44), (self.good.pk, 1, 100), (self.empty.pk, 1, None), (self.new.pk, 0, None)])
        self.assertEqual(data["cases"][0]["items"]["keywords"], [{"alts": ["Colab", "코랩"], "hit": 1}, {"alts": ["SQL"], "hit": 1}])
        self.assertEqual(data["waiting"], 1)

    def test_one_model(self):
        rows = self.get("api_eval_analysis", run=self.b.pk).json()
        self.assertEqual({r["id"]: r["n"] for r in rows["cases"]}, {self.bad.pk: 1, self.empty.pk: 1, self.good.pk: 0, self.new.pk: 0})
        self.assertEqual(len(rows["models"]), 2)

    def test_case_responses(self):
        data = self.get("api_eval_analysis_case", self.bad.pk).json()
        rows = {(r["run"], r["nth"]): r for r in data["rows"]}
        first = rows[(self.a.pk, 1)]
        self.assertEqual(first["cells"]["keywords"], {"hit": ["코랩"], "miss": [["SQL"]], "extra": ["파이썬"]})
        self.assertEqual((first["hit"], first["total"], first["raw"]["keywords"]), (2, 3, ["코랩", "파이썬", "파이썬"]))
        broken = rows[(self.a.pk, 2)]
        self.assertEqual((broken["format_error"], broken["hit"], broken["total"], broken["raw"]), (True, 0, 3, None))
        self.assertEqual(data["extras"], [{"field": "keywords", "value": "파이썬", "count": 2}])      # 응답 단위로 셈

    def test_answer_change_is_reflected_at_once(self):
        self.client.patch(reverse("devtools:api_eval_case", args=[self.bad.pk]), {"answers": {"keywords": [["파이썬"]]}}, content_type="application/json")
        data = self.get("api_eval_analysis_case", self.bad.pk).json()
        self.assertEqual([(e["value"], e["count"]) for e in data["extras"]], [("코랩", 1), ("SQL", 1)])
        self.assertEqual(self.get("api_eval_analysis").json()["cases"][0]["pct"], 67)

    def test_empty_field_shows_values(self):
        data = self.get("api_eval_analysis_case", self.empty.pk).json()
        self.assertEqual(data["rows"][0]["cells"]["goal"], {"hit": [], "miss": [], "extra": ["취업"]})
        self.assertEqual((data["rows"][0]["total"], data["rows"][0]["pct"]), (0, None))

    def test_no_runs_and_permissions(self):
        BenchmarkRun.objects.all().delete()
        data = self.get("api_eval_analysis").json()
        self.assertEqual((data["models"], data["waiting"]), ([], 3))
        self.assertEqual(self.get("api_eval_analysis_case", self.good.pk).json()["rows"], [])
        self.assertEqual(self.get("api_eval_analysis_case", 999999).status_code, 404)
        self.client.cookies.clear()
        for name, args in (("api_eval_analysis", ()), ("api_eval_analysis_case", (self.good.pk,))):
            self.assertEqual(self.get(name, *args).status_code, 403)


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES)
class EmbeddingTest(ResultTestCase):
    """순위: 책1 0.9, 책2 0.8, 책3 0.5529, 책4~ 0.4 … 정답은 책1·책3"""

    def setUp(self):
        super().setUp()
        self.books = [make_book(f"D-90{n}", f"책{n}") for n in range(1, 8)]
        self.books[1].categories.add(*[Category.objects.get_or_create(name=n)[0] for n in ("웹 개발", "데이터베이스")])
        self.q = self.case("질문", book_codes=["D-901", "D-903"], answers={"keywords": [["SQL", "에스큐엘"]]})
        self.perfect = self.case("완벽", book_codes=["D-901"])
        self.run_ = self.run_of(Area.EVAL_EMBEDDING)
        ids = [b.pk for b in self.books]
        ranked = list(map(list, zip(ids, (0.9, 0.8, 0.5529, 0.4, 0.3, 0.2, 0.1))))
        for c in (self.q, self.perfect):
            self.add(self.run_, c, {"ranked": ranked, "rules": [ids[0], ids[2], ids[1], *ids[3:]], "keywords": ["SQL"] if c is self.q else []})

    def rows(self, **params):
        return {r["id"]: r["runs"].get(str(self.run_.pk)) for r in self.get("api_eval_embedding", **params).json()["cases"]}

    def test_list(self):
        data = self.get("api_eval_embedding").json()
        m = data["models"][0]
        self.assertEqual((m["pct"], m["clean"], m["cases"], m["threshold"], m["mixed"]), (83, 1, 2, 0.552, [["데이터베이스", 1]]))      # 첫 카테고리는 이름순
        self.assertEqual([r["id"] for r in data["cases"]], [self.q.pk, self.perfect.pk])
        self.assertEqual(data["cases"][0]["runs"][str(self.run_.pk)], {"found": 2, "until": 3, "pct": 67, "threshold": 0.552, "strip": "101"})
        self.assertNotIn("책1", str(data))      # 목록에는 도서 순위를 넣지 않음

    def test_rules_have_no_threshold_and_need_same_keywords(self):
        self.assertEqual(self.rows(by="rules")[self.q.pk], {"found": 2, "until": 2, "pct": 100, "threshold": None, "strip": "11"})
        self.client.patch(reverse("devtools:api_eval_case", args=[self.q.pk]), {"answers": {"keywords": [["MySQL"]]}}, content_type="application/json")
        self.assertIsNone(self.rows(by="rules")[self.q.pk])
        self.assertEqual(self.rows()[self.q.pk]["pct"], 67)
        self.assertEqual(self.get("api_eval_embedding", by="rules").json()["waiting"], 1)

    def test_case(self):
        data = self.get("api_eval_embedding_case", self.q.pk).json()
        col = data["models"][0]
        self.assertEqual([(b["title"], b["ok"], b["sim"]) for b in col["books"]][:3], [("책1", True, 0.9), ("책2", False, 0.8), ("책3", True, 0.552)])
        self.assertEqual((len(col["books"]), col["books"][1]["category"], data["need"], data["skipped"]), (6, "데이터베이스", 2, 0))

    def test_adding_book_changes_ratio(self):
        self.client.patch(reverse("devtools:api_eval_case", args=[self.q.pk]), {"book_codes": ["D-901", "D-902", "D-903"]}, content_type="application/json")
        self.assertEqual(self.rows()[self.q.pk]["strip"], "111")

    def test_hidden_and_new_books(self):
        Book.objects.filter(book_code="D-903").update(is_active=False)
        self.assertEqual(self.rows()[self.q.pk], {"found": 1, "until": 1, "pct": 100, "threshold": 0.9, "strip": "1"})
        self.assertEqual(self.get("api_eval_embedding_case", self.q.pk).json()["skipped"], 1)
        make_book("D-999", "새 책")
        self.client.patch(reverse("devtools:api_eval_case", args=[self.q.pk]), {"book_codes": ["D-901", "D-999"]}, content_type="application/json")
        self.assertIsNone(self.rows()[self.q.pk])       # 실행할 때 없던 책은 순위를 모름
        self.assertEqual(self.get("api_eval_embedding_case", self.q.pk).json()["models"], [])

    def test_no_runs_and_permissions(self):
        BenchmarkRun.objects.all().delete()
        self.assertEqual(self.get("api_eval_embedding").json()["waiting"], 2)
        self.client.cookies.clear()
        for name, args in (("api_eval_embedding", ()), ("api_eval_embedding_case", (self.q.pk,))):
            self.assertEqual(self.get(name, *args).status_code, 403)
