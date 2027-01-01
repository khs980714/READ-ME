"""모델 평가 채점·문항 옮기기 테스트."""

from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from . import conf, evaluation as ev
from .models import Area, BenchmarkCase, BenchmarkResult, BenchmarkRun


class GradeTest(SimpleTestCase):
    def check(self, field, answer, rule, analysis, hits, extra=()):
        self.assertEqual(ev.grade(field, answer, rule, analysis), {"hits": hits, "extra": list(extra)})

    def test_work_order_table(self):
        self.check("intent", [["specific_search"], ["level_based"]], "any", {"intent": "level_based"}, [True])
        self.check("keywords", [["Colab", "코랩"], ["머신러닝"]], "all", {"keywords": ["코랩", "머신 러닝"]}, [True, True])
        self.check("keywords", [["Colab"], ["머신러닝"]], "all", {"keywords": ["코랩", "머신러닝"]}, [False, True], ["코랩"])
        self.check("keywords", [["UX/UI"]], "all", {"keywords": ["ux/ui"]}, [True])
        self.check("keywords", [["Java"]], "all", {"keywords": ["JavaScript"]}, [False], ["JavaScript"])
        self.check("level", [["입문"], ["중급"]], "all", {"level": "입문", "level_range": ["입문", "중급"]}, [True, True])
        self.check("level", [["초급"]], "all", {"level": None, "level_range": None}, [False])
        self.check("goal", [["백엔드 취업"]], "all", {"goal": "백엔드 개발자 취업"}, [True])
        self.check("keywords", [], "all", {"keywords": ["Python"]}, [], ["Python"])     # 정답이 없으면 채점 안 함

    def test_percent_and_threshold_never_round_up(self):
        self.assertEqual([ev.percent(*x) for x in ((199, 200), (200, 200), (71, 81), (0, 3), (0, 0))], [99, 100, 88, 0, None])
        self.assertEqual([ev.floor3(x) for x in (0.5529, 0.553, 0.29)], [0.552, 0.553, 0.29])


class StoredResultTest(TestCase):
    """저장된 응답은 그대로 두고 지금 정답으로 채점."""

    def setUp(self):
        self.case = BenchmarkCase.objects.create(role=Area.EVAL, input="코랩 책", expected={
            "answers": {"intent": [["specific_search"]], "keywords": [["Colab"], ["머신러닝"]]}})

    def save(self, role, output):
        run = BenchmarkRun.objects.create(role=role, provider="nvidia", model="m")
        return BenchmarkResult.objects.create(run=run, case=self.case, seq=1, input=self.case.input, output=output)

    def score(self, result):
        result.refresh_from_db()
        self.case.refresh_from_db()
        g = ev.grade_result(self.case, result, *conf.eval_settings())
        return None if g is None else ev.tally([g])["total"]

    def answer(self, output):
        return self.save(Area.EVAL_ANALYZER, output)

    def test_changing_answer_changes_score_only(self):
        r = self.answer({"analysis": {"intent": "specific_search", "keywords": ["코랩", "머신러닝"]}, "raw": {"intent": "specific_search"}})
        before = r.output
        self.assertEqual(self.score(r), (2, 3))
        self.case.expected["answers"]["keywords"][0].append("코랩")
        self.case.save()
        self.assertEqual(self.score(r), (3, 3))
        self.assertEqual(r.output, before)

    def test_changed_question_is_not_evaluated_until_restored(self):
        r = self.answer({"analysis": {"intent": "specific_search"}, "raw": {"intent": "specific_search"}})
        for text, want in (("코랩 책?", None), ("코랩 책", (1, 3))):
            self.case.input = text
            self.case.save()
            self.assertEqual(self.score(r), want)

    def test_unknown_raw_intent_and_format_error_are_wrong(self):
        r = self.answer({"analysis": {"intent": "specific_search"}, "raw": {"intent": "recommend"}})
        self.assertEqual(self.score(r), (0, 3))
        r.output = {"nth": 1, "format_error": True}
        r.save()
        self.assertEqual(self.score(r), (0, 3))

    def test_intent_fixed_by_rule_is_graded_by_raw(self):
        """"코랩 책 찾아줘"는 서비스가 keyword_search로 고치지만, 모델은 specific_search로 답한 것."""
        self.case.expected = {"answers": {"intent": [["keyword_search"]]}}
        self.case.save()
        r = self.answer({"analysis": {"intent": "keyword_search"}, "raw": {"intent": "specific_search"}})
        self.assertEqual(self.score(r), (0, 1))

    def test_embedding(self):
        r = self.save(Area.EVAL_EMBEDDING, {"ranked": [[1, 0.9], [2, 0.8], [3, 0.5529]], "rules": [1, 3, 2]})
        books = {1, 2, 3}
        self.assertEqual(ev.score_ranking(self.case, r, {1, 3, 99}, books),
                         {"found": 2, "until": 3, "ratio": 0.6667, "threshold": 0.5529, "skipped": 1})
        ruled = ev.score_ranking(self.case, r, {1, 3}, books, by="rules")
        self.assertEqual((ruled["ratio"], ruled["threshold"]), (1.0, None))
        self.assertIsNone(ev.score_ranking(self.case, r, {1, 4}, books | {4}))      # 실행 뒤 들어온 책
        self.assertIsNone(ev.score_ranking(self.case, r, {99}, books))              # 채점할 정답 없음


class ConvertTest(TestCase):
    def convert(self, *args):
        call_command("convert_eval_cases", *args, stdout=StringIO())
        return BenchmarkCase.objects.filter(role=Area.EVAL)

    def test_seed_cases(self):
        call_command("seed_benchmark", stdout=StringIO())
        old = BenchmarkCase.objects.count()
        self.assertEqual(self.convert().count(), 0)     # 미리 보기는 저장하지 않음
        for _ in range(2):
            cases = self.convert("--apply")
            self.assertEqual(cases.count(), 83)
            self.assertEqual(sum(c.expected.get("holdout") is True for c in cases), 10)
        self.assertEqual(BenchmarkCase.objects.exclude(role=Area.EVAL).count(), old)

    def test_merges_same_question_and_keeps_edited(self):
        BenchmarkCase.objects.create(role=Area.ANALYZER, input="q", expected={"intent": "level_based"})
        BenchmarkCase.objects.create(role=Area.EMBEDDING, input="q", expected={"book_codes": ["D-1"], "keywords": ["A", "B"], "holdout": True})
        case = self.convert("--apply").get()
        self.assertEqual(case.expected, {"answers": {"intent": [["level_based"]], "keywords": [["A"], ["B"]]},
                                         "book_codes": ["D-1"], "holdout": True})
        case.expected, case.is_active = {"book_codes": ["D-2"]}, False
        case.save()
        self.assertEqual(self.convert("--apply").get().expected, {"book_codes": ["D-2"]})
