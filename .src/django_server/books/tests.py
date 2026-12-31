"""도서 서비스 순수 함수 · 챗봇 카드 정보 테스트 (외부 호출 없음).

    docker exec read-me-backend-1 python manage.py test books --keepdb
"""

from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from .models import Author, Book, BookList, Category, Publisher
from .services import (
    book_cards_payload,
    clean_toc_artifacts,
    code_label,
    extract_edition_info,
    extract_publication_year,
    normalize_book_code,
    parse_book_codes,
)
from .services.book_scrap import _split_description_toc


class BookCodeTest(SimpleTestCase):
    def test_digits_get_prefix(self):
        self.assertEqual(normalize_book_code(" 246 "), "D-246")
        self.assertEqual(normalize_book_code("D-246"), "D-246")
        self.assertEqual(normalize_book_code("E-7"), "E-7")

    def test_comma_list_trims_normalizes_and_dedupes(self):
        self.assertEqual(parse_book_codes("331, 332 ,D-333,, 331"), ["D-331", "D-332", "D-333"])
        self.assertEqual(parse_book_codes("  "), [])

    def test_code_label(self):
        self.assertEqual(code_label([]), "")
        self.assertEqual(code_label(["D-021"]), "D-021")
        self.assertEqual(code_label(["D-021", "D-022", "D-023"]), "D-021~D-023")
        self.assertEqual(code_label(["D-021", "D-030"]), "D-021 외 1권")


class CodeQueryTest(SimpleTestCase):
    def test_parse_code_query(self):
        from .services import parse_code_query
        self.assertEqual(parse_code_query("D-021~D-023, d-090, 331"), ["D-021", "D-022", "D-023", "D-090", "D-331"])
        self.assertIsNone(parse_code_query("D-021"))            # 한 개는 일반 검색
        self.assertIsNone(parse_code_query("파이썬, 자바"))      # 코드 형식이 아니면 일반 검색
        self.assertIsNone(parse_code_query("D-001~E-003"))      # 접두사가 다른 범위
        self.assertIsNone(parse_code_query("D-001~D-999"))      # 과도한 범위

    def test_compact_codes(self):
        from .services import compact_codes
        self.assertEqual(compact_codes(["D-021", "D-022", "D-023", "D-090", "E-7"]), ["D-021~D-023", "D-090", "E-7"])


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class SearchTermTest(TestCase):
    """동의어 표는 DB(search_synonyms, 마이그레이션 0017 초기값)에서 읽음."""

    def setUp(self):
        from django.core.cache import cache as _cache
        _cache.clear()

    def test_search_term_groups(self):
        from .services import search_term_groups
        self.assertEqual(search_term_groups("python"), [["python", "파이썬"]])
        self.assertEqual(search_term_groups(" 파이썬  입문 "), [["파이썬", "Python"], ["입문"]])
        self.assertEqual(search_term_groups("spring boot"), [["spring boot", "스프링 부트"]])
        self.assertEqual(search_term_groups(""), [])


class TitleParsingTest(SimpleTestCase):
    def test_edition_extracted_from_title(self):
        self.assertEqual(extract_edition_info("파이썬 코딩의 기술 (개정2판)"), ("(개정2판)", "파이썬 코딩의 기술"))
        self.assertEqual(extract_edition_info("Real MySQL 8.0 1권"), ("1권", "Real MySQL 8.0"))
        self.assertEqual(extract_edition_info("클린 코드"), ("", "클린 코드"))

    def test_publication_year_title_first_then_description(self):
        self.assertEqual(extract_publication_year("2025 시나공 정보처리기사"), 2025)
        self.assertEqual(extract_publication_year("이기적 SQLD", "2026 최신 기출 반영"), 2026)
        self.assertIsNone(extract_publication_year("클린 코드", "소개"))


class TocTextTest(SimpleTestCase):
    def test_clean_toc_artifacts(self):
        raw = "1장 시작\n미리보기\n2장 끝 접어보기\n\n\n\n3장"
        self.assertEqual(clean_toc_artifacts(raw), "1장 시작\n\n2장 끝 3장")

    def test_split_description_toc(self):
        text = "이 책은 자바 입문서입니다.\n목차\n1장 자바 시작하기\n2장 변수와 타입"
        desc, toc = _split_description_toc(text)
        self.assertEqual(desc, "이 책은 자바 입문서입니다.")
        self.assertTrue(toc.startswith("목차"))
        self.assertEqual(_split_description_toc("목차 없는 소개"), ("목차 없는 소개", ""))


class BookCardsPayloadTest(TestCase):
    @classmethod
    @mock.patch("books.signals.threading.Thread")   # Book 생성 시그널의 수집 파이프라인(외부 호출)을 띄우지 않음
    def setUpTestData(cls, _thread):
        author = Author.objects.create(name="저자")
        pub = Publisher.objects.create(name="출판사")
        cls.bl = BookList.objects.create(title="혼자 공부하는 자바", author=author, publisher=pub, difficulty="입문")
        cls.bl.categories.add(Category.objects.get_or_create(name="프로그래밍 언어")[0])
        for code in ("D-001", "D-002", "D-003"):
            Book.objects.create(book_code=code, book_list=cls.bl, is_active=True)
        Book.objects.create(book_code="D-009", book_list=cls.bl, is_active=False)
        cls.inactive = BookList.objects.create(title="비활성 도서", author=author, publisher=pub)
        Book.objects.create(book_code="D-100", book_list=cls.inactive, is_active=False)

    def test_payload_uses_active_copies_only(self):
        data = book_cards_payload([self.bl.pk, self.inactive.pk, 999999, "x"])
        self.assertEqual(list(data), [self.bl.pk])
        card = data[self.bl.pk]
        self.assertEqual(card["codes"], ["D-001", "D-002", "D-003"])
        self.assertEqual(card["code_label"], "D-001~D-003")
        self.assertEqual(card["copies"], 3)
        self.assertEqual(card["difficulty"], "입문")
        self.assertEqual(card["categories"], ["프로그래밍 언어"])

    def test_empty_input(self):
        self.assertEqual(book_cards_payload([]), {})


# ── 도서 관리 화면 (book_add / book_edit / delete / 통계) ─────────────────────
# 리팩토링 전 동작을 고정하는 테스트. 외부 호출(모델 서버·스레드)은 mock.

import httpx  # noqa: E402
from django.core.cache import cache  # noqa: E402
from django.test import override_settings  # noqa: E402
from django.urls import reverse  # noqa: E402

from accounts.models import SocialAccount  # noqa: E402
from accounts.tests import make_discord_user  # noqa: E402
from accounts.tokens import ACCESS_COOKIE, create_access_token  # noqa: E402

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def _fake_model_server(path, payload, timeout=30, owner_key=None):
    data = {
        "/embed/classify": {"difficulty": "중급"},
        "/embed/classify-category": {"categories": ["웹 개발"]},
        "/embed/book": {"book_list_id": payload.get("book_list_id"), "status": "ok"},
        "/embed/classify-synonyms": {"groups": [["Django", "장고"], ["Celery", "셀러리"]]},
    }[path]
    return httpx.Response(200, json=data, request=httpx.Request("POST", "http://model" + path))


@override_settings(CACHES=LOCMEM)
class BookManageViewTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager, _ = make_discord_user("mgr", role=SocialAccount.Role.MANAGER)
        cls.web = Category.objects.get_or_create(name="웹 개발")[0]
        cls.db = Category.objects.get_or_create(name="데이터베이스")[0]

    def setUp(self):
        cache.clear()
        self.client.cookies[ACCESS_COOKIE] = create_access_token(self.manager)
        self.thread = mock.patch("threading.Thread").start()   # 시그널 수집·임베딩 재생성 스레드
        self.model = mock.patch("config.model_server.post", side_effect=_fake_model_server).start()
        self.addCleanup(mock.patch.stopall)

    def form(self, **kw):
        data = {"book_code": "331, 332", "title": "장고 입문", "author": "홍길동", "publisher": "한빛",
                "difficulty": "입문", "categories": [self.web.pk], "is_active": "on", "description": ""}
        data.update(kw)
        return data

    # ── 추가 ──
    def test_add_creates_one_booklist_with_all_codes(self):
        resp = self.client.post(reverse("books:add"), self.form())
        self.assertRedirects(resp, reverse("books:manage"), fetch_redirect_response=False)
        bl = BookList.objects.get(title="장고 입문")
        self.assertEqual(sorted(bl.books.values_list("book_code", flat=True)), ["D-331", "D-332"])
        self.assertEqual(list(bl.categories.all()), [self.web])
        self.model.assert_not_called()   # 난이도·카테고리를 골랐으면 자동 분류 안 함

    def test_add_requires_fields(self):
        resp = self.client.post(reverse("books:add"), self.form(title=""))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("필수", resp.context["error"])
        self.assertFalse(BookList.objects.exists())

    def test_add_rejects_existing_code_without_creating_anything(self):
        self.client.post(reverse("books:add"), self.form(book_code="333"))
        resp = self.client.post(reverse("books:add"), self.form(book_code="334, 333", title="다른 책"))
        self.assertIn("D-333", resp.context["error"])
        self.assertFalse(Book.objects.filter(book_code="D-334").exists())

    def test_add_duplicate_warns_then_links_all_codes(self):
        self.client.post(reverse("books:add"), self.form(book_code="331"))
        resp = self.client.post(reverse("books:add"), self.form(book_code="335, 336"))
        self.assertEqual(resp.status_code, 200)
        existing = BookList.objects.get(title="장고 입문")
        self.assertEqual(resp.context["duplicate_book_list"], existing)
        self.assertFalse(Book.objects.filter(book_code="D-335").exists())

        resp = self.client.post(reverse("books:add"), self.form(book_code="335, 336", confirm_link="true"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(BookList.objects.count(), 1)
        self.assertEqual(sorted(existing.books.values_list("book_code", flat=True)), ["D-331", "D-335", "D-336"])

    def test_add_auto_classifies_blank_difficulty_and_categories(self):
        self.client.post(reverse("books:add"), self.form(difficulty="", categories=[], description="장고 소개"))
        bl = BookList.objects.get(title="장고 입문")
        self.assertEqual(bl.difficulty, "중급")
        self.assertEqual(list(bl.categories.all()), [self.web])

    # ── 수정 ──
    def make_book(self, code="D-401", title="원래 제목", description="원래 소개"):
        author = Author.objects.get_or_create(name="홍길동")[0]
        pub = Publisher.objects.get_or_create(name="한빛")[0]
        bl = BookList.objects.create(title=title, author=author, publisher=pub, difficulty="입문", description=description)
        bl.categories.set([self.db])
        return Book.objects.create(book_code=code, book_list=bl, is_active=True)

    def edit_form(self, book, **kw):
        bl = book.book_list
        data = {"title": bl.title, "author": "홍길동", "publisher": "한빛", "difficulty": bl.difficulty,
                "categories": [self.db.pk], "is_active": "on", "description": bl.description}
        data.update(kw)
        return data

    def test_edit_page_prefills(self):
        book = self.make_book()
        resp = self.client.get(reverse("books:edit", args=[book.pk]))
        self.assertEqual(resp.context["form_data"]["title"], "원래 제목")
        self.assertEqual(resp.context["selected_category_ids"], {self.db.pk})

    def test_edit_saves_and_schedules_reembed_when_text_changes(self):
        book = self.make_book()
        resp = self.client.post(reverse("books:edit", args=[book.pk]), self.edit_form(book, title="새 제목"), follow=True)
        book.book_list.refresh_from_db()
        self.assertEqual(book.book_list.title, "새 제목")
        self.assertIn("임베딩 재생성", [str(m) for m in resp.context["messages"]][0])
        self.assertTrue(self.thread.called)

    def test_edit_without_text_change_does_not_reembed(self):
        book = self.make_book()
        resp = self.client.post(reverse("books:edit", args=[book.pk]), self.edit_form(book, difficulty="고급"), follow=True)
        self.assertNotIn("임베딩", [str(m) for m in resp.context["messages"]][0])
        book.book_list.refresh_from_db()
        self.assertEqual(book.book_list.difficulty, "고급")

    def test_edit_duplicate_warns_then_relinks_and_removes_empty_booklist(self):
        target = self.make_book(code="D-500", title="대상 책")
        book = self.make_book(code="D-501", title="옮길 책")
        old_bl_pk = book.book_list_id
        resp = self.client.post(reverse("books:edit", args=[book.pk]), self.edit_form(book, title="대상 책"))
        self.assertEqual(resp.context["duplicate_book_list"], target.book_list)

        resp = self.client.post(reverse("books:edit", args=[book.pk]), self.edit_form(book, title="대상 책", confirm_link="true"))
        self.assertEqual(resp.status_code, 302)
        book.refresh_from_db()
        self.assertEqual(book.book_list_id, target.book_list_id)
        self.assertFalse(BookList.objects.filter(pk=old_bl_pk).exists())

    def test_delete(self):
        book = self.make_book()
        resp = self.client.post(reverse("books:delete", args=[book.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Book.objects.filter(pk=book.pk).exists())


    def test_deleting_last_code_removes_orphan_booklist(self):
        a = self.make_book(code="D-921", title="두 권 있는 책")
        b = Book.objects.create(book_code="D-922", book_list=a.book_list, is_active=True)
        self.client.post(reverse("books:delete", args=[a.pk]))
        self.assertTrue(BookList.objects.filter(pk=b.book_list_id).exists())   # 아직 D-922가 남음
        self.client.post(reverse("books:delete", args=[b.pk]))
        self.assertFalse(BookList.objects.filter(pk=b.book_list_id).exists())
    # ── 목록 · 통계 ──
    def test_public_list_search_and_suggestions(self):
        self.make_book(title="스프링 부트")
        self.client.cookies.clear()
        resp = self.client.get(reverse("books:list"), {"q": "스프링"})
        self.assertEqual(len(resp.context["books"]), 1)
        resp = self.client.get(reverse("books:list"), {"q": "없는책"})
        self.assertTrue(resp.context["suggested_categories"])

    def test_public_list_search_includes_korean_english_synonyms(self):
        py = self.make_book(code="D-911", title="Python 머신러닝")
        ko = self.make_book(code="D-912", title="혼자 공부하는 파이썬")
        self.make_book(code="D-913", title="자바의 정석")
        self.client.cookies.clear()
        for q in ("python", "파이썬", "PYTHON"):
            resp = self.client.get(reverse("books:list"), {"q": q})
            self.assertEqual({bk.pk for bk in resp.context["books"]}, {py.pk, ko.pk}, q)
        resp = self.client.get(reverse("books:list"), {"q": "python 혼자"})   # 단어끼리는 AND
        self.assertEqual([bk.pk for bk in resp.context["books"]], [ko.pk])

    def test_seed_synonyms_makes_korean_titles_searchable(self):
        from io import StringIO

        from django.core.management import call_command

        from .models import SearchSynonym
        titles = {"Claude": "클로드 코드 완벽 가이드", "Unity": "유니티 교과서", "Hadoop": "하둡 완벽 가이드", "Spark": "스파크 입문"}
        books = {q: self.make_book(code=f"D-92{n}", title=t) for n, (q, t) in enumerate(titles.items())}
        SearchSynonym.objects.create(terms=["클로드", "Claude AI"], source="ai")
        before = list(SearchSynonym.objects.order_by("id").values_list("id", "terms"))
        call_command("seed_synonyms", stdout=(out := StringIO()))
        self.assertIn("[합침] 클로드, Claude AI  ← Claude", out.getvalue())
        self.assertEqual(list(SearchSynonym.objects.order_by("id").values_list("id", "terms")), before)     # 미리 보기는 저장 안 함

        call_command("seed_synonyms", "--apply", stdout=StringIO())
        self.assertEqual(SearchSynonym.objects.get(terms__contains=["클로드"]).terms, ["클로드", "Claude AI", "Claude"])
        self.assertEqual(SearchSynonym.objects.get(terms__contains=["쿠버네티스"]).terms, ["Kubernetes", "쿠버네티스", "k8s"])
        self.client.cookies.clear()
        for q, book in books.items():
            resp = self.client.get(reverse("books:list"), {"q": q})
            self.assertEqual([bk.pk for bk in resp.context["books"]], [book.pk], q)

        call_command("seed_synonyms", "--apply", stdout=(out := StringIO()))     # 다시 실행해도 그대로
        self.assertIn("새 묶음 0개, 합침 0개, 그대로 41개", out.getvalue())

    def test_public_list_searches_multiple_codes_in_order(self):
        # 챗봇 "도서 목록에서 더 보기"(/?q=D-902, D-901): 입력한 코드만, 입력 순서대로
        a = self.make_book(code="D-901", title="Python 입문")
        b = self.make_book(code="D-902", title="파이썬 데이터 분석")
        self.make_book(code="D-903", title="자바 입문")
        self.make_book(code="D-9010", title="비슷한 코드")   # 부분 일치로 섞이지 않음
        self.client.cookies.clear()
        resp = self.client.get(reverse("books:list"), {"q": "D-902, D-901"})
        self.assertEqual([bk.pk for bk in resp.context["books"]], [b.pk, a.pk])
        self.assertEqual(resp.context["query"], "D-902, D-901")   # 검색창에 코드가 그대로
        resp = self.client.get(reverse("books:list"), {"q": "D-901~D-903"})
        self.assertEqual(len(resp.context["books"]), 3)

    def test_stats_api_shape(self):
        self.make_book(title="스프링 부트 핵심")
        data = self.client.get(reverse("books:stats_api")).json()
        self.assertEqual(set(data), {"summary", "cat_counts", "stack_data", "diff_counts", "pub_top", "heat_data"})
        self.assertEqual(data["summary"]["unique_books"], 1)
        self.assertEqual(data["diff_counts"], {"입문": 1})
        self.assertEqual(data["heat_data"]["데이터베이스"], {"입문": 1, "초급": 0, "중급": 0, "고급": 0})
        self.assertIn({"name": "Spring", "count": 1}, data["stack_data"]["웹 개발"])

    def test_stats_books_api(self):
        self.make_book(title="스프링 부트 핵심")
        data = self.client.get(reverse("books:stats_books_api"), {"cat": "웹 개발", "tech": "Spring"}).json()
        self.assertEqual((data["total"], data["books"][0]["title"]), (1, "스프링 부트 핵심"))
        self.assertEqual(self.client.get(reverse("books:stats_books_api"), {"cat": "x", "tech": "y"}).json()["total"], 0)


@override_settings(CACHES=LOCMEM)
class SynonymTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager, _ = make_discord_user("syn", role=SocialAccount.Role.MANAGER)

    def setUp(self):
        cache.clear()
        self.client.cookies[ACCESS_COOKIE] = create_access_token(self.manager)
        self.model = mock.patch("config.model_server.post", side_effect=_fake_model_server).start()
        self.addCleanup(mock.patch.stopall)

    def post(self, name, body, *args):
        import json
        return self.client.post(reverse(name, args=args), json.dumps(body), content_type="application/json")

    def test_seeded_and_used_by_search(self):
        from .models import SearchSynonym
        self.assertTrue(SearchSynonym.objects.filter(source="seed").exists())
        from .services import search_term_groups
        self.assertEqual(search_term_groups("celery"), [["celery"]])
        resp = self.post("books:synonym_save", {"terms": "Celery, 셀러리 , celery"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["group"]["terms"], ["Celery", "셀러리"])
        self.assertEqual(search_term_groups("celery"), [["celery", "셀러리"]])   # 캐시 무효화 확인

    def test_overlapping_groups_merge(self):
        from .models import SearchSynonym
        from .services import save_group
        a, _ = save_group(["Celery", "셀러리"])
        b, _ = save_group(["Airflow", "에어플로"])
        resp = self.post("books:synonym_save", {"id": a.pk, "terms": "Celery, 셀러리, 에어플로"})
        self.assertEqual(resp.json()["merged"], [b.pk])
        self.assertFalse(SearchSynonym.objects.filter(pk=b.pk).exists())
        a.refresh_from_db()
        self.assertEqual(a.terms, ["Celery", "셀러리", "에어플로", "Airflow"])
        # 새로 추가했는데 기존 묶음과 겹치면 기존 묶음에 합쳐짐
        resp = self.post("books:synonym_save", {"terms": "Airflow, 아파치 에어플로우"})
        self.assertEqual(resp.json()["group"]["id"], a.pk)

    def test_invalid_and_delete(self):
        self.assertEqual(self.post("books:synonym_save", {"terms": "혼자"}).status_code, 400)
        from .services import save_group
        g, _ = save_group(["Celery", "셀러리"])
        self.assertEqual(self.post("books:synonym_delete", {}, g.pk).json(), {"ok": True})
        self.assertEqual(self.post("books:synonym_delete", {}, g.pk).status_code, 404)

    def test_suggest_returns_only_new(self):
        resp = self.post("books:synonym_suggest", {"title": "장고와 셀러리", "description": "Django Celery"})
        self.assertEqual(resp.json(), {"ok": True, "groups": [["Celery", "셀러리"]]})   # Django는 이미 있음
        self.assertEqual(self.post("books:synonym_suggest", {"title": ""}).status_code, 400)

    def test_extract_and_save_and_book_groups(self):
        from .services import extract_and_save, groups_for_text
        author = Author.objects.create(name="저자")
        pub = Publisher.objects.create(name="출판사")
        with mock.patch("books.signals.threading.Thread"):
            bl = BookList.objects.create(title="장고와 셀러리", author=author, publisher=pub, description="Celery 작업 큐")
        self.assertEqual(extract_and_save(bl), [["Celery", "셀러리"]])
        self.assertEqual(extract_and_save(bl), [])   # 두 번째는 새것 없음
        terms = [g["terms"] for g in groups_for_text("장고와 셀러리 Celery")]
        self.assertIn(["Celery", "셀러리"], terms)
        self.assertIn(["Django", "장고"], terms)

    def test_staff_only(self):
        self.client.cookies.clear()
        self.assertNotEqual(self.post("books:synonym_save", {"terms": "a, b"}).status_code, 200)
