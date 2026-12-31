"""챗봇 API ↔ FastAPI 연동 테스트 (모델 서버 호출은 mock).

    docker exec read-me-backend-1 python manage.py test chat
"""

import json
import uuid
from unittest import mock

import httpx
from django.core.cache import cache
from django.test import TestCase, override_settings

from books.models import Author, Book, BookList, Publisher

from .models import ChatMessage, ChatRecommendation, ChatSession, ChatUsage

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def _envelope(*ids):
    return {
        "schema_version": "rf-1", "intent": "specific_search", "format": "book_cards",
        "blocks": [
            {"type": "text", "content": "골랐습니다."},
            {"type": "book_cards", "title": None,
             "items": [{"book_list_id": i, "reason": "이유"} for i in ids]},
            {"type": "followups", "suggestions": ["다음"]},
        ],
    }


def _response(data, status=200):
    return httpx.Response(status, json=data, request=httpx.Request("POST", "http://model/chat/respond"))


@override_settings(CACHES=LOCMEM, INTERNAL_API_TOKEN="secret-token", CHAT_RATE_PER_MINUTE=10, CHAT_RATE_PER_DAY=100)
class ChatApiTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        author = Author.objects.create(name="저자")
        pub = Publisher.objects.create(name="출판사")
        cls.bl1 = BookList.objects.create(title="Do it! 점프 투 장고", author=author, publisher=pub, difficulty="입문")
        cls.bl2 = BookList.objects.create(title="파이썬 웹 프로그래밍", author=author, publisher=pub, difficulty="중급")
        # bulk_create: post_save 시그널(외부 도서 수집 파이프라인 스레드)을 피함
        Book.objects.bulk_create([
            Book(book_code="D-021", book_list=cls.bl1), Book(book_code="D-022", book_list=cls.bl1),
            Book(book_code="D-023", book_list=cls.bl1), Book(book_code="D-090", book_list=cls.bl2),
        ])

    def setUp(self):
        cache.clear()
        self.sid = uuid.uuid4()

    def _send(self, text="장고 책 추천해줘", sid=None):
        return self.client.post(
            f"/chat/api/sessions/{sid or self.sid}/messages/",
            data=json.dumps({"message": text}), content_type="application/json",
        )

    def _ok(self, *ids):
        return _response({
            "envelope": _envelope(*ids), "question_type": "specific_search", "format": "book_cards",
            "summary": "골랐습니다.\n추천 도서: Do it! 점프 투 장고",
            "recommendations": [{"book_list_id": i, "score": 0.5, "rank": n} for n, i in enumerate(ids, 1)],
            "meta": {},
        })

    @mock.patch("config.model_server.httpx.post")
    def test_clarify_pending_goes_back_to_model_but_not_to_browser(self, post):
        pending = {"topic": "백엔드", "need": "사용 언어", "asked": ["백엔드"], "question": "백엔드 취업",
                   "options": ["Java · Spring", "아직 모르겠어요"], "analysis": {"intent": "goal_oriented"}}
        env = {"schema_version": "rf-1", "intent": "goal_oriented", "format": "clarify", "pending": pending, "blocks": [
            {"type": "text", "content": "언어마다 달라요."},
            {"type": "clarify", "need": "사용 언어", "question": "어떤 언어요?", "options": pending["options"],
             "examples": ["자바로 할래요"], "hint": "직접 입력", "allow_free_text": True}]}
        post.return_value = _response({"envelope": env, "question_type": "goal_oriented", "format": "clarify",
                                       "summary": "어떤 언어요?", "recommendations": [], "meta": {}})
        res = self._send("백엔드 취업")
        self.assertIsNone(post.call_args.kwargs["json"]["pending"])
        self.assertNotIn("pending", res.json()["reply"]["envelope"])
        self.assertEqual(res.json()["reply"]["envelope"]["blocks"][1]["need"], "사용 언어")
        self.assertNotIn("pending", self.client.get(f"/chat/api/sessions/{self.sid}/").content.decode())
        # 바로 다음 메시지에만 이어짐
        post.return_value = self._ok(self.bl1.pk)
        self._send("파이썬이요")
        self.assertEqual(post.call_args.kwargs["json"]["pending"], pending)
        self.assertEqual(ChatMessage.objects.filter(role="user").order_by("-id").first().content, "파이썬이요")
        self._send("다른 책")
        self.assertIsNone(post.call_args.kwargs["json"]["pending"])

    @mock.patch("config.model_server.httpx.post")
    def test_success_saves_messages_and_enriches_blocks(self, post):
        post.return_value = self._ok(self.bl1.pk, 99999)
        res = self._send()
        self.assertEqual(res.status_code, 200)
        reply = res.json()["reply"]
        cards = reply["envelope"]["blocks"][1]["items"]
        # 없는 책(99999)은 빠지고, 도서 정보는 서버가 채움
        self.assertEqual(len(cards), 1)
        book = cards[0]["book"]
        self.assertEqual(book["title"], "Do it! 점프 투 장고")
        self.assertEqual(book["code_label"], "D-021~D-023")
        self.assertEqual(book["copies"], 3)
        self.assertTrue(book["detail_url"].startswith("/books/"))

        msgs = list(ChatMessage.objects.filter(session_id=self.sid).order_by("id"))
        self.assertEqual([m.role for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[1].question_type, "specific_search")
        saved_items = msgs[1].blocks["blocks"][1]["items"]
        self.assertTrue(all("book" not in i for i in saved_items))  # 저장본에는 id만 (표시 값은 조회 시 채움)
        self.assertEqual(ChatRecommendation.objects.filter(message=msgs[1]).count(), 1)

        # 내부 토큰·해시된 소유자 키 전송
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Internal-Token"], "secret-token")
        self.assertEqual(len(headers["X-Owner-Key"]), 32)

    def test_book_table_more_ids_become_code_search_link(self):
        from urllib.parse import parse_qs, urlsplit

        from .envelope import enrich_envelope
        env = {"schema_version": "rf-1", "intent": "keyword_search", "format": "book_table", "blocks": [
            {"type": "book_table", "keyword": "장고", "total": 12,
             "rows": [{"book_list_id": self.bl2.pk}], "more_ids": [self.bl2.pk, self.bl1.pk, 99999]}]}
        block = enrich_envelope(env)["blocks"][0]
        self.assertNotIn("more_ids", block)
        url = urlsplit(block["more_url"])
        self.assertEqual(url.path, "/")
        self.assertEqual(parse_qs(url.query)["q"], ["D-090, D-021~D-023"])   # 챗봇 순서 · 연속 코드는 범위로

    def test_book_groups_get_link_per_group_and_hide_empty(self):
        from urllib.parse import parse_qs, urlsplit

        from .envelope import enrich_envelope
        env = {"schema_version": "rf-1", "intent": "keyword_search", "format": "book_groups", "blocks": [
            {"type": "book_groups", "topic": "백엔드", "axis": "사용 언어", "groups": [
                {"label": "Java", "total": 7, "rows": [{"book_list_id": self.bl1.pk}], "more_ids": [self.bl1.pk]},
                {"label": "Python", "total": 1, "rows": [{"book_list_id": self.bl2.pk}], "more_ids": []},
                {"label": "Go", "total": 1, "rows": [{"book_list_id": 99999}], "more_ids": []}]}]}     # 사라진 책
        java, python = enrich_envelope(env)["blocks"][0]["groups"]
        self.assertEqual(parse_qs(urlsplit(java["more_url"]).query)["q"], ["D-021~D-023"])     # 그 묶음의 책만
        self.assertNotIn("more_ids", java)
        self.assertEqual(java["rows"][0]["book"]["code_label"], "D-021~D-023")
        self.assertNotIn("more_url", python)

    @mock.patch("config.model_server.httpx.post")
    def test_usage_accumulates_per_day_and_survives_session_delete(self, post):
        resp = self._ok(self.bl1.pk)
        data = resp.json()
        data["meta"] = {"usage": {"input_tokens": 1200, "output_tokens": 300, "llm_calls": 2}}
        post.return_value = _response(data)
        self._send()
        self._send("다른 책은?")
        row = ChatUsage.objects.get(user__isnull=True)
        self.assertEqual((row.requests, row.input_tokens, row.output_tokens), (2, 2400, 600))
        ChatSession.objects.filter(pk=self.sid).delete()
        self.assertTrue(ChatUsage.objects.filter(pk=row.pk).exists())

    @mock.patch("config.model_server.httpx.post")
    def test_failed_reply_records_no_usage(self, post):
        post.side_effect = httpx.ConnectError("down")
        self._send()
        self.assertFalse(ChatUsage.objects.exists())

    @mock.patch("config.model_server.httpx.post")
    def test_history_comes_from_db_and_excludes_previous_recommendations(self, post):
        post.return_value = self._ok(self.bl1.pk)
        self._send("장고 책 추천해줘")
        post.return_value = self._ok(self.bl2.pk)
        self._send("그거 말고 다른 거")
        payload = post.call_args.kwargs["json"]
        self.assertEqual([h["role"] for h in payload["history"]], ["user", "assistant"])
        self.assertEqual(payload["history"][0]["content"], "장고 책 추천해줘")
        self.assertEqual(payload["exclude_book_list_ids"], [self.bl1.pk])

    @mock.patch("config.model_server.httpx.post")
    def test_model_failure_saves_nothing_and_removes_new_session(self, post):
        post.side_effect = httpx.ConnectError("down")
        res = self._send()
        self.assertEqual(res.status_code, 502)
        self.assertFalse(ChatSession.objects.filter(pk=self.sid).exists())

    @mock.patch("config.model_server.httpx.post")
    def test_model_busy_returns_503(self, post):
        post.return_value = _response({"detail": "busy"}, status=429)
        self.assertEqual(self._send().status_code, 503)

    @mock.patch("config.model_server.httpx.post")
    def test_malformed_model_response_is_error(self, post):
        post.return_value = _response({"envelope": "not-a-dict"})
        self.assertEqual(self._send().status_code, 502)

    @override_settings(CHAT_RATE_PER_MINUTE=2)
    @mock.patch("config.model_server.httpx.post")
    def test_rate_limit(self, post):
        post.return_value = self._ok(self.bl1.pk)
        self.assertEqual(self._send().status_code, 200)
        self.assertEqual(self._send().status_code, 200)
        res = self._send()
        self.assertEqual(res.status_code, 429)
        self.assertIn("Retry-After", res)
        self.assertEqual(post.call_count, 2)

    @mock.patch("config.model_server.httpx.post")
    def test_session_detail_reenriches_and_drops_deactivated_books(self, post):
        post.return_value = self._ok(self.bl1.pk, self.bl2.pk)
        self._send()
        Book.objects.filter(book_list=self.bl2).update(is_active=False)
        res = self.client.get(f"/chat/api/sessions/{self.sid}/")
        msgs = res.json()["messages"]
        self.assertNotIn("envelope", msgs[0])
        items = msgs[1]["envelope"]["blocks"][1]["items"]
        self.assertEqual([i["book_list_id"] for i in items], [self.bl1.pk])

    @mock.patch("config.model_server.httpx.post")
    def test_other_owner_cannot_post_to_session(self, post):
        post.return_value = self._ok(self.bl1.pk)
        self._send()
        self.client.cookies.clear()
        self.assertEqual(self._send().status_code, 404)

    @mock.patch("config.model_server.httpx.post")
    def test_rename_session(self, post):
        post.return_value = self._ok(self.bl1.pk)
        self._send()
        before = ChatSession.objects.get(pk=self.sid).last_active_at
        url = f"/chat/api/sessions/{self.sid}/"
        res = self.client.patch(url, data=json.dumps({"title": "  장고   공부  "}), content_type="application/json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["title"], "장고 공부")
        session = ChatSession.objects.get(pk=self.sid)
        self.assertEqual(session.title, "장고 공부")
        self.assertEqual(session.last_active_at, before)  # 목록 순서·보존 기한 유지
        for bad in ("", "   ", "가" * 51):
            res = self.client.patch(url, data=json.dumps({"title": bad}), content_type="application/json")
            self.assertEqual(res.status_code, 400)
        self.client.cookies.clear()  # 다른 소유자
        res = self.client.patch(url, data=json.dumps({"title": "탈취"}), content_type="application/json")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(ChatSession.objects.get(pk=self.sid).title, "장고 공부")


    # ── 입력 검증 · 소유자 · 한도 (chatbot-test-questions.md §13 X5·X6·X8) ──
    @mock.patch("config.model_server.httpx.post")
    def test_message_length_and_empty_rejected_without_model_call(self, post):
        from django.conf import settings
        res = self._send("가" * (settings.CHAT_MESSAGE_MAX_LENGTH + 1))
        self.assertEqual((res.status_code, res.json()["error"]), (400, "too_long"))
        for blank in ("", "   \n "):
            self.assertEqual(self._send(blank).status_code, 400)
        post.assert_not_called()
        self.assertFalse(ChatSession.objects.exists())

    @mock.patch("config.model_server.httpx.post")
    def test_other_owner_cannot_read_or_delete_session(self, post):
        post.return_value = self._ok(self.bl1.pk)
        self._send()
        url = f"/chat/api/sessions/{self.sid}/"
        self.client.cookies.clear()   # 다른 익명 소유자
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.delete(url)
        self.assertTrue(ChatSession.objects.filter(pk=self.sid).exists())
        self.assertEqual(self.client.get("/chat/api/sessions/").json()["sessions"], [])

    @override_settings(CHAT_MAX_SESSIONS=1)
    @mock.patch("config.model_server.httpx.post")
    def test_session_limit_blocks_new_session_only(self, post):
        post.return_value = self._ok(self.bl1.pk)
        self._send()
        res = self._send(sid=uuid.uuid4())
        self.assertEqual((res.status_code, res.json()["error"]), (409, "session_limit"))
        self.assertEqual(self._send("이어서 질문").status_code, 200)   # 기존 세션은 계속 사용


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class ChatQueryStatTest(TestCase):
    """AI 챗봇 질문 통계 — 채팅 삭제와 무관하게 남고, 주제는 검색 동의어 대표 표기로 합쳐짐."""

    def setUp(self):
        cache.clear()

    def test_record_and_summary(self):
        from datetime import timedelta

        from django.utils import timezone

        from chat import query_stats
        from chat.models import ChatQueryStat

        meta = {"analysis": {"intent": "keyword_search", "keywords": ["파이썬", "python", "  백엔드 "],
                             "domains": ["웹 개발"], "level": "입문", "is_followup": False}}
        query_stats.record(meta, [{"book_list_id": 7}, {"book_list_id": "x"}])
        query_stats.record({"analysis": {"intent": "nope", "keywords": ["Python"]}}, None)
        query_stats.record(None, None)   # 분석이 없어도 질문 수는 셈
        old = ChatQueryStat.objects.create(date=timezone.localdate() - timedelta(days=40), intent="compare")

        row = ChatQueryStat.objects.order_by("id").first()
        self.assertEqual(row.topics, ["Python", "백엔드"])
        self.assertEqual(row.book_ids, [7])

        d = query_stats.summary("30d")
        self.assertEqual(d["total"], 3)
        self.assertEqual(d["topics"][:2], [{"name": "Python", "count": 2}, {"name": "백엔드", "count": 1}])
        intents = {r["key"]: (r["name"], r["count"]) for r in d["intents"]}
        self.assertEqual(intents["keyword_search"], ("도서 목록 조회", 1))
        self.assertEqual(intents[""], ("분류 없음", 2))
        self.assertEqual(d["levels"].get("입문"), 1)
        self.assertEqual(len(d["daily"]), 30)
        self.assertEqual(query_stats.summary("all")["total"], 4)
        day = old.date.isoformat()
        self.assertEqual(query_stats.summary(start=day, end=day)["total"], 1)

    def test_group_snapshot_and_filter(self):
        from accounts.models import Course, SocialAccount
        from accounts.tests import make_discord_user
        from chat import query_stats
        from chat.models import ChatQueryStat

        be = Course.objects.create(name="백엔드")
        fe = Course.objects.create(name="프론트엔드")
        s1, a1 = make_discord_user("q-s1", course=be)
        a1.cohort = 1
        a1.save()
        s2, a2 = make_discord_user("q-s2", course=be)
        a2.cohort = 2
        a2.save()
        s3, _ = make_discord_user("q-s3", course=fe)
        mgr, ma = make_discord_user("q-mgr", role=SocialAccount.Role.MANAGER, course=Course.manager_course())
        ma.cohort = 0
        ma.save()

        for user in (s1, s1, s2, s3, mgr, None):
            query_stats.record({"analysis": {"intent": "keyword_search", "keywords": ["Python"]}}, None, user)

        row = ChatQueryStat.objects.filter(role="manager").get()
        self.assertEqual(row.cohort, 0)
        # 질문 뒤 기수가 바뀌어도 기록은 질문 당시 값
        a1.cohort = 3
        a1.save()
        self.assertEqual(ChatQueryStat.objects.filter(course=be, cohort=1).count(), 2)

        total = lambda **kw: query_stats.summary("30d", **kw)["total"]
        self.assertEqual(total(), 6)
        self.assertEqual(total(group="manager"), 1)
        self.assertEqual(total(group=str(be.pk)), 3)
        self.assertEqual(total(group=str(be.pk), cohort="1"), 2)
        self.assertEqual(total(group=str(be.pk), cohort="2"), 1)
        self.assertEqual(total(group=str(fe.pk)), 1)
        self.assertEqual(total(group="none"), 1)          # 비로그인
        self.assertEqual(total(group="bogus", cohort="1"), 6)   # 알 수 없는 값은 전체
        self.assertEqual(total(group="manager", cohort="1"), 1)  # 기수는 교육과정에만
        self.assertEqual(query_stats.summary(group=str(be.pk), cohort="1")["group"], {"group": str(be.pk), "cohort": 1})

        opts = {c["name"]: c["cohorts"] for c in query_stats.group_options()["courses"]}
        self.assertEqual(opts, {"백엔드": [1, 2, 3], "프론트엔드": []})
