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

from .models import ChatMessage, ChatRecommendation, ChatSession

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def _envelope(*ids):
    return {
        "schema_version": "rf-1", "intent": "specific_search", "format": "book_cards",
        "blocks": [
            {"type": "text", "content": "골랐습니다."},
            {"type": "book_cards", "title": None,
             "items": [{"book_list_id": i, "reason": "이유", "highlight": None} for i in ids]},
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
        # bulk_create: post_save 시그널(교보 수집 파이프라인 스레드)을 피함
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

