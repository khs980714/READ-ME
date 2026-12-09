"""데이터 관리 파이프라인(/pipeline/) 동작 고정 테스트.

백그라운드 스레드는 같은 스레드에서 바로 실행되게 바꾸고(SyncThread), 외부 호출(외부 도서 사이트·FastAPI)은 mock.
SSE 이벤트 순서·형식을 그대로 확인합니다 (템플릿 JS가 이 형식에 의존).
"""

import json
import threading
import types
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import SocialAccount
from accounts.tests import make_discord_user
from accounts.tokens import ACCESS_COOKIE, create_access_token
from books.models import Author, Book, BookList, Category, ScrapCandidate, Publisher

# 작업 스레드를 띄우는 모듈 (리팩토링 후 jobs.py)
JOBS_MODULE = "data_pipeline.jobs"
WORKERS_MODULE = "data_pipeline.workers"
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


class SyncThread:
    """start() 시 target을 바로 실행하는 Thread 대용."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


def fake_threading():
    return types.SimpleNamespace(Thread=SyncThread, Event=threading.Event, Lock=threading.Lock)


@override_settings(CACHES=LOCMEM)
class PipelineJobTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager, _ = make_discord_user("pipe", role=SocialAccount.Role.MANAGER)
        author = Author.objects.create(name="저자")
        pub = Publisher.objects.create(name="출판사")
        with mock.patch("books.signals.threading.Thread"):
            cls.a = BookList.objects.create(title="가 책", author=author, publisher=pub, description="소개 가")
            cls.b = BookList.objects.create(title="나 책", author=author, publisher=pub, description="")
            Book.objects.create(book_code="D-901", book_list=cls.a)
            Book.objects.create(book_code="D-902", book_list=cls.b)
        cls.web = Category.objects.get_or_create(name="웹 개발")[0]

    def setUp(self):
        cache.clear()
        self.client.cookies[ACCESS_COOKIE] = create_access_token(self.manager)
        mock.patch(f"{JOBS_MODULE}.threading", fake_threading()).start()
        mock.patch(f"{WORKERS_MODULE}.time.sleep").start()
        self.addCleanup(mock.patch.stopall)

    def run_job(self, name, body=None):
        """run → stream 끝까지 읽어 이벤트 목록 반환."""
        resp = self.client.post(reverse(f"pipeline:{name}_run" if name != "pipeline" else "pipeline:run"),
                                json.dumps(body or {}), content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        job_id = resp.json()["job_id"]
        stream_name = f"pipeline:{name}_stream" if name != "pipeline" else "pipeline:stream"
        stream = self.client.get(reverse(stream_name, args=[job_id]))
        self.assertEqual(stream["Content-Type"], "text/event-stream")
        body = b"".join(stream.streaming_content).decode()
        return [json.loads(line[6:]) for line in body.split("\n\n") if line.startswith("data: ")]

    def test_collect(self):
        info = {"description": "새 소개", "toc": "1장", "thumbnail_url": ""}
        with mock.patch(f"{WORKERS_MODULE}.fetch_book_info", return_value=info):
            events = self.run_job("collect")
        self.assertEqual(events, [
            {"type": "start", "total": 1},
            {"type": "progress", "done": 0, "total": 1, "current": "나 책"},
            {"type": "log", "status": "success", "title": "나 책", "messages": ["description", "toc"]},
            {"type": "complete", "done": 1, "errors": 0, "total": 1},
        ])
        self.b.refresh_from_db()
        self.assertEqual(self.b.description, "새 소개")

    def test_embed_with_one_error(self):
        with mock.patch(f"{WORKERS_MODULE}.refresh_embedding", side_effect=RuntimeError("down")):
            events = self.run_job("embed")
        self.assertEqual(events[2], {"type": "log", "status": "error", "title": "가 책", "error": "down"})
        self.assertEqual(events[-1], {"type": "complete", "done": 0, "errors": 1, "total": 1})

    def test_classify_preview_then_apply(self):
        with mock.patch(f"{WORKERS_MODULE}.classify_difficulty", return_value="고급"):
            events = self.run_job("classify")
        self.assertEqual(events[2], {"type": "log", "status": "success", "title": "가 책", "difficulty": "고급"})
        self.assertEqual(events[-1], {"type": "preview", "done": 1, "errors": 0, "total": 1, "results": [
            {"book_list_id": self.a.pk, "title": "가 책", "old_difficulty": "", "new_difficulty": "고급"}]})
        self.a.refresh_from_db()
        self.assertEqual(self.a.difficulty, "")   # 미리보기만, 저장 안 함

        resp = self.client.post(reverse("pipeline:classify_apply"), json.dumps(
            {"items": [{"book_list_id": self.a.pk, "difficulty": "고급"}, {"book_list_id": self.b.pk, "difficulty": "없음"}]}),
            content_type="application/json")
        self.assertEqual(resp.json(), {"ok": True, "applied": 1})

    def test_classify_invalid_answer_is_error(self):
        with mock.patch(f"{WORKERS_MODULE}.classify_difficulty", return_value="최상급"):
            events = self.run_job("classify")
        self.assertEqual(events[2]["error"], "분류 실패 (응답: '최상급')")
        self.assertEqual(events[-1]["results"], [])

    def test_selected_books_only(self):
        # 일괄이면 소개 없는 "나 책"만 수집 대상이지만, 고르면 고른 도서(가 책)만
        with mock.patch(f"{WORKERS_MODULE}.fetch_book_info", return_value={}):
            events = self.run_job("collect", {"book_list_ids": [self.a.pk]})
        self.assertEqual(events[0], {"type": "start", "total": 1})
        self.assertEqual(events[1]["current"], "가 책")

    def test_selected_validation(self):
        url = reverse("pipeline:embed_run")
        post = lambda body: self.client.post(url, json.dumps(body), content_type="application/json")
        self.assertEqual(post({"book_list_ids": []}).status_code, 400)
        self.assertEqual(post({"book_list_ids": ["x"]}).status_code, 400)
        self.assertEqual(post({"book_list_ids": [self.b.pk]}).status_code, 404)   # 소개 없는 도서는 임베딩 불가

    def test_synonym_job(self):
        with mock.patch(f"{WORKERS_MODULE}.extract_and_save", return_value=[["Celery", "셀러리"]]):
            events = self.run_job("synonym")
        self.assertEqual(events[2], {"type": "log", "status": "success", "title": "가 책", "messages": ["Celery, 셀러리"]})

    def test_select_books_api(self):
        url = reverse("pipeline:select_books")
        data = self.client.get(url, {"status": "uncollected"}).json()
        self.assertEqual([r["title"] for r in data["rows"]], ["나 책"])
        self.assertEqual(data["rows"][0]["code"], "D-902")
        self.assertEqual(self.client.get(url, {"q": "D-901", "ids": "1"}).json(), {"ids": [self.a.pk], "truncated": False})

    def test_category_preview_then_apply(self):
        with mock.patch(f"{WORKERS_MODULE}.classify_category", side_effect=[["웹 개발"]]):
            events = self.run_job("category")
        self.assertEqual(events[-1]["results"], [
            {"book_list_id": self.a.pk, "title": "가 책", "old_categories": [], "new_categories": ["웹 개발"]}])
        resp = self.client.post(reverse("pipeline:category_apply"), json.dumps(
            {"items": [{"book_list_id": self.a.pk, "categories": ["웹 개발"]}]}), content_type="application/json")
        self.assertEqual(resp.json()["applied"], 1)
        self.assertEqual(list(self.a.categories.all()), [self.web])

    def test_category_empty_answer_is_error(self):
        with mock.patch(f"{WORKERS_MODULE}.classify_category", return_value=[]):
            events = self.run_job("category")
        self.assertEqual(events[2]["error"], "카테고리 반환 없음")

    def test_year(self):
        with mock.patch(f"{WORKERS_MODULE}.extract_publication_year", side_effect=[2024, None]):
            events = self.run_job("year")
        logs = [e for e in events if e["type"] == "log"]
        self.assertEqual([(e["title"], e["year"]) for e in logs], [("가 책", "2024"), ("나 책", "미등록")])

    def test_scrap_resume_skips_existing_and_saves_candidates(self):
        ScrapCandidate.objects.create(book_list=self.a, title="x", href="http://k/x")
        cands = [{"title": "나 책", "href": "http://k/1"}, {"title": "나 책 2판", "href": "http://k/2", "edition_info": "2판"}]
        with mock.patch(f"{WORKERS_MODULE}.fetch_scrap_candidates", return_value=cands):
            events = self.run_job("scrap")
        self.assertEqual(events[0], {"type": "start", "total": 1, "skipped": 1})
        self.assertEqual(events[2], {"type": "log", "status": "success", "title": "나 책", "count": 2})
        self.assertEqual(ScrapCandidate.objects.filter(book_list=self.b).count(), 2)

    def test_full_pipeline_emits_steps_and_candidates(self):
        def fake(bl, progress_callback, return_candidates):
            progress_callback("수집 완료")
            return [{"title": "1"}, {"title": "2"}] if bl.pk == self.a.pk else []
        with mock.patch(f"{WORKERS_MODULE}.run_booklist_pipeline", side_effect=fake):
            events = self.run_job("pipeline")
        types_ = [e["type"] for e in events]
        self.assertEqual(types_[0], "start")
        self.assertEqual(types_[-1], "complete")
        self.assertEqual(types_.count("step"), 2)
        cand = [e for e in events if e["type"] == "candidates"]
        self.assertEqual(cand, [{"type": "candidates", "title": "가 책", "book_list_id": self.a.pk,
                                 "candidates": [{"title": "1"}, {"title": "2"}]}])

    def test_empty_targets_404_and_busy_409(self):
        BookList.objects.update(description="")
        resp = self.client.post(reverse("pipeline:embed_run"), "{}", content_type="application/json")
        self.assertEqual((resp.status_code, resp.json()), (404, {"error": "임베딩할 도서가 없습니다."}))

        # 스레드가 끝나지 않아 실행 중 표시가 남아 있으면 409, force면 다시 시작
        never_runs = mock.patch(f"{JOBS_MODULE}.threading", types.SimpleNamespace(
            Thread=mock.MagicMock(), Event=threading.Event, Lock=threading.Lock))
        never_runs.start()
        self.client.post(reverse("pipeline:year_run"), "{}", content_type="application/json")
        resp = self.client.post(reverse("pipeline:year_run"), "{}", content_type="application/json")
        self.assertEqual((resp.status_code, resp.json()), (409, {"error": "이미 연도 추출이 진행 중입니다."}))
        never_runs.stop()
        # force로 끝까지 실행 → 실행 중 표시 해제 (다른 테스트에 남지 않게)
        with mock.patch(f"{WORKERS_MODULE}.extract_publication_year", return_value=None):
            resp = self.client.post(reverse("pipeline:year_run"), '{"force": true}', content_type="application/json")
        self.assertIn("job_id", resp.json())
        self.assertEqual(self.client.post(reverse("pipeline:year_run"), "{}", content_type="application/json").status_code, 200)

    def test_stop_unknown_job_and_bad_stream(self):
        resp = self.client.post(reverse("pipeline:stop", args=["nope"]))
        self.assertEqual(resp.status_code, 404)
        stream = self.client.get(reverse("pipeline:embed_stream", args=["nope"]))
        body = b"".join(stream.streaming_content).decode()
        self.assertEqual(json.loads(body[6:]), {"type": "error", "error": "잘못된 job_id입니다."})

    def test_cancel_stops_loop(self):
        """첫 항목 처리 중 중단 요청 → cancelled 이벤트, complete 없음."""
        from data_pipeline import jobs

        def stop_now(*_):
            for e in list(jobs._cancel_flags.values()):
                e.set()
            return 2020
        with mock.patch(f"{WORKERS_MODULE}.extract_publication_year", side_effect=stop_now):
            events = self.run_job("year")
        self.assertEqual(events[-1], {"type": "cancelled", "done": 1, "total": 2})

    # ── 페이지 · 수집 후보 · 썸네일 ──
    def test_page_and_books_list(self):
        resp = self.client.get(reverse("pipeline:index"))
        self.assertEqual(resp.context["pending"], 1)
        data = self.client.get(reverse("pipeline:books_list"), {"type": "uncollected"}).json()
        self.assertEqual(data["books"][0]["book_code"], "D-902")
        self.assertEqual(self.client.get(reverse("pipeline:books_list"), {"type": "x"}).status_code, 400)

    def test_scrap_candidates_list_apply_dismiss(self):
        ScrapCandidate.objects.create(book_list=self.a, title="가 책 개정판", href="http://k/a")
        ScrapCandidate.objects.create(book_list=self.b, title="나 책", href="http://k/b")
        groups = self.client.get(reverse("pipeline:scrap_candidates")).json()["groups"]
        self.assertEqual([g["book_codes"] for g in groups], [["D-901"], ["D-902"]])

        detail = {"title": "가 책 개정판", "description": "소개 가", "edition_info": "2판"}
        with mock.patch("data_pipeline.views_scrap.fetch_scrap_book_detail", return_value=detail), \
                mock.patch("data_pipeline.views_scrap.threading.Thread"):   # 실제 FastAPI 임베딩 호출 방지
            resp = self.client.post(reverse("pipeline:scrap_apply"),
                                    json.dumps({"book_list_id": self.a.pk, "href": "http://k/a"}), content_type="application/json")
        self.assertEqual(resp.json()["updated_fields"], ["title", "description", "edition", "source_url"])
        self.a.refresh_from_db()
        self.assertEqual((self.a.title, self.a.edition), ("가 책 개정판", "2판"))
        self.assertFalse(ScrapCandidate.objects.filter(book_list=self.a).exists())

        resp = self.client.post(reverse("pipeline:scrap_dismiss"), json.dumps({"book_list_id": self.b.pk}),
                                content_type="application/json")
        self.assertEqual(resp.json(), {"ok": True, "deleted": 1})

    def test_book_candidate_search_and_apply(self):
        with mock.patch("data_pipeline.views_scrap.fetch_scrap_candidates", return_value=[{"title": "t"}]):
            resp = self.client.post(reverse("pipeline:candidates_search"), json.dumps({"book_list_id": self.b.pk}),
                                    content_type="application/json")
        self.assertEqual(resp.json(), {"candidates": [{"title": "t"}]})
        with mock.patch("data_pipeline.views_scrap.fetch_scrap_book_detail", return_value={"toc": "목차"}):
            resp = self.client.post(reverse("pipeline:candidates_apply"),
                                    json.dumps({"book_list_id": self.b.pk, "href": "http://k/b"}), content_type="application/json")
        self.assertEqual(resp.json(), {"ok": True, "updated_fields": ["toc", "source_url"]})

    def test_thumbnail_scan(self):
        with mock.patch("data_pipeline.views_scrap.default_storage.listdir", return_value=([], ["a.jpg"])):
            self.assertEqual(self.client.get(reverse("pipeline:thumbnails_scan")).json(),
                             {"count": 1, "files": ["thumbnails/a.jpg"]})

    def test_pages_need_manager(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get(reverse("pipeline:index")).status_code, 302)
        self.assertEqual(self.client.post(reverse("pipeline:embed_run")).status_code, 302)
