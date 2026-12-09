"""인증 · 역할 · 교육과정 테스트 (Discord API 호출은 mock).

    docker exec read-me-backend-1 python manage.py test accounts --keepdb
"""

from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from chat.models import ChatUsage

from . import services
from .models import Course, SocialAccount
from .tokens import (
    ACCESS_COOKIE,
    ADMIN_COOKIE,
    REFRESH_COOKIE,
    _create_token,
    create_access_token,
    create_admin_token,
    create_refresh_token,
    decode_token,
)

User = get_user_model()
HOME = reverse("books:list")
ADMIN_NAMES = {"boss"}


def make_discord_user(username: str, role=SocialAccount.Role.STUDENT, course=None, onboarding_done=True):
    user = User.objects.create(username=f"discord_{username}")
    account = SocialAccount.objects.create(
        user=user, provider=SocialAccount.Provider.DISCORD, provider_user_id=f"id-{username}",
        username=username, role=role, course=course, onboarding_done=onboarding_done,
    )
    return user, account


class AuthTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.course = Course.objects.create(name="백엔드")
        cls.student, cls.student_acc = make_discord_user("stu", course=cls.course)
        cls.manager, cls.manager_acc = make_discord_user("mgr", role=SocialAccount.Role.MANAGER)
        cls.boss, cls.boss_acc = make_discord_user("boss", role=SocialAccount.Role.MANAGER)
        cls.staff = User.objects.create_user("admin", password="pw-1234", is_staff=True)

    def login_discord(self, user):
        self.client.cookies[ACCESS_COOKIE] = create_access_token(user)

    def login_admin(self, discord_user=None, admin_user=None):
        discord_user = discord_user or self.boss
        self.login_discord(discord_user)
        self.client.cookies[ADMIN_COOKIE] = create_admin_token(discord_user, admin_user or self.staff)

    def assertDenied(self, url):
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302, url)
        self.assertEqual(resp["Location"], HOME, url)

    def assertAllowed(self, url):
        self.assertEqual(self.client.get(url).status_code, 200, url)


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES)
class RoleAccessTest(AuthTestCase):
    MEMBERS = reverse("accounts:manage")
    STATS = reverse("books:stats")
    USAGE = reverse("accounts:usage")

    def test_anonymous(self):
        self.assertAllowed(HOME)
        self.assertDenied(self.STATS)
        self.assertDenied(self.MEMBERS)

    def test_student(self):
        self.login_discord(self.student)
        self.assertAllowed(HOME)
        self.assertDenied(self.STATS)
        self.assertDenied(self.MEMBERS)

    def test_manager(self):
        self.login_discord(self.manager)
        self.assertAllowed(self.STATS)
        self.assertDenied(self.MEMBERS)
        self.assertDenied(self.USAGE)

    def test_admin(self):
        self.login_admin()
        self.assertAllowed(self.STATS)
        self.assertAllowed(self.MEMBERS)
        self.assertAllowed(self.USAGE)

    def test_usage_page_lists_users_by_tokens_with_period(self):
        today = timezone.localdate()
        ChatUsage.objects.create(user=self.student, date=today, requests=3, input_tokens=900, output_tokens=100)
        ChatUsage.objects.create(user=self.manager, date=today, requests=1, input_tokens=5000, output_tokens=500)
        ChatUsage.objects.create(user=self.student, date=today - timedelta(days=60), requests=9,
                                 input_tokens=99000, output_tokens=1000)
        ChatUsage.objects.create(user=None, date=today, requests=2, input_tokens=10, output_tokens=5)
        self.login_admin()
        resp = self.client.get(self.USAGE)   # 기본 최근 30일
        self.assertEqual([r["account"].pk for r in resp.context["rows"]], [self.manager_acc.pk, self.student_acc.pk])
        self.assertEqual(resp.context["rows"][1]["total_tokens"], 1000)
        self.assertEqual(resp.context["anon"]["requests"], 2)
        self.assertEqual(resp.context["totals"]["total_tokens"], 6515)
        resp = self.client.get(self.USAGE, {"period": "all"})
        self.assertEqual(resp.context["rows"][0]["account"].pk, self.student_acc.pk)
        self.assertContains(resp, "101,000")

    def test_admin_token_is_bound_to_its_discord_user(self):
        # boss에게 발급한 관리자 토큰을 다른 Discord 사용자(stu)의 쿠키에 붙여도 무효
        self.login_discord(self.student)
        self.client.cookies[ADMIN_COOKIE] = create_admin_token(self.boss, self.staff)
        self.assertDenied(self.MEMBERS)

    def test_admin_requires_staff_account(self):
        self.login_admin(admin_user=self.student)   # is_staff 아님
        self.assertDenied(self.MEMBERS)

    def test_removed_from_admin_list_is_denied_next_request(self):
        self.login_admin()
        self.assertAllowed(self.MEMBERS)
        with self.settings(ADMIN_DISCORD_USERNAMES=set()):
            self.assertDenied(self.MEMBERS)

    def test_tampered_or_wrong_type_token_is_ignored(self):
        self.client.cookies[ACCESS_COOKIE] = create_refresh_token(self.manager)   # type이 다름
        self.assertDenied(self.STATS)
        self.client.cookies[ACCESS_COOKIE] = create_access_token(self.manager) + "x"
        self.assertDenied(self.STATS)

    def test_django_admin_only_for_admin_login(self):
        admin_index = reverse("admin:index")
        self.login_discord(self.student)
        self.assertDenied(admin_index)
        self.login_discord(self.boss)   # 관리자 후보지만 관리자 로그인 전 → 관리자 로그인 화면
        resp = self.client.get(admin_index)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith(reverse("accounts:login")))


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES)
class AdminLoginTest(AuthTestCase):
    URL = reverse("accounts:login")

    def test_requires_discord_login(self):
        resp = self.client.get(self.URL)
        self.assertEqual(resp.context["state"], "need_discord")

    def test_not_allowed_discord_user(self):
        self.login_discord(self.student)
        self.assertEqual(self.client.get(self.URL).status_code, 403)

    def test_wrong_password(self):
        self.login_discord(self.boss)
        resp = self.client.post(self.URL, {"username": "admin", "password": "wrong"})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(ADMIN_COOKIE, resp.cookies)

    def test_success_sets_admin_cookie_for_this_discord_user(self):
        self.login_discord(self.boss)
        resp = self.client.post(self.URL, {"username": "admin", "password": "pw-1234", "next": "/stats/"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/stats/")
        payload = decode_token(resp.cookies[ADMIN_COOKIE].value, "admin")
        self.assertEqual((payload["user_id"], payload["admin_user_id"]), (self.boss.pk, self.staff.pk))


@override_settings(ADMIN_DISCORD_USERNAMES=ADMIN_NAMES)
class LogoutAndSlidingTest(AuthTestCase):
    def test_admin_logout_clears_only_admin_cookie(self):
        self.login_admin()
        resp = self.client.post(reverse("accounts:admin_logout"))
        self.assertEqual(resp.cookies[ADMIN_COOKIE].value, "")
        self.assertNotIn(ACCESS_COOKIE, resp.cookies)

    def test_logout_clears_all_cookies(self):
        self.login_admin()
        resp = self.client.post(reverse("accounts:logout"))
        for name in (ACCESS_COOKIE, REFRESH_COOKIE, ADMIN_COOKIE):
            self.assertEqual(resp.cookies[name].value, "", name)

    def test_refresh_token_reissues_access_token(self):
        self.client.cookies[REFRESH_COOKIE] = create_refresh_token(self.student)
        resp = self.client.get(HOME)
        self.assertEqual(resp.status_code, 200)
        payload = decode_token(resp.cookies[ACCESS_COOKIE].value, "access")
        self.assertEqual(payload["user_id"], self.student.pk)

    def test_fresh_access_token_is_not_reissued(self):
        self.login_discord(self.student)
        self.assertNotIn(ACCESS_COOKIE, self.client.get(HOME).cookies)

    def test_expiring_access_token_is_reissued(self):
        with self.settings(JWT_ACCESS_TOKEN_LIFETIME=timedelta(minutes=60)):
            self.client.cookies[ACCESS_COOKIE] = _create_token(self.student, "access", timedelta(minutes=5))
            self.assertIn(ACCESS_COOKIE, self.client.get(HOME).cookies)


class OnboardingTest(AuthTestCase):
    def test_student_without_course_is_sent_to_onboarding(self):
        user, _ = make_discord_user("newbie", onboarding_done=False)
        self.login_discord(user)
        resp = self.client.get(HOME)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp["Location"].startswith(reverse("accounts:onboarding")))

    def test_unassigned_choice_is_not_asked_again(self):
        user, account = make_discord_user("newbie", onboarding_done=False)
        services.complete_onboarding(account, services.ONBOARDING_UNASSIGNED, None)
        self.login_discord(user)
        self.assertEqual(self.client.get(HOME).status_code, 200)

    def test_onboarding_saves_course_and_cohort(self):
        user, account = make_discord_user("newbie", onboarding_done=False)
        self.login_discord(user)
        resp = self.client.post(reverse("accounts:onboarding"), {"course_id": self.course.pk, "cohort": "3"})
        self.assertEqual(resp.status_code, 302)
        account.refresh_from_db()
        self.assertEqual((account.course_id, account.cohort, account.onboarding_done), (self.course.pk, 3, True))

    @override_settings(ADMIN_DISCORD_USERNAMES={"newbie"})
    def test_admin_login_skips_onboarding(self):
        user, _ = make_discord_user("newbie", onboarding_done=False)
        self.login_admin(discord_user=user)
        self.assertEqual(self.client.get(HOME).status_code, 200)

    def test_not_forced_when_no_course_to_choose(self):
        SocialAccount.objects.filter(course__is_system=False).update(course=None)
        Course.objects.filter(is_system=False).delete()
        user, _ = make_discord_user("newbie", onboarding_done=False)
        self.login_discord(user)
        self.assertEqual(self.client.get(HOME).status_code, 200)


@override_settings(
    DISCORD_CLIENT_ID="cid", DISCORD_CLIENT_SECRET="secret",
    DISCORD_REDIRECT_URIS=["http://testserver/accounts/discord/callback/"],
)
class DiscordLoginTest(TestCase):
    ME = {"id": "998877", "username": "newuser", "global_name": "새 사용자", "avatar": "abc"}

    def start_login(self, next_url="/chat/") -> str:
        resp = self.client.get(reverse("accounts:discord_login"), {"next": next_url})
        self.assertEqual(resp.status_code, 302)
        query = parse_qs(urlsplit(resp["Location"]).query)
        self.assertEqual(query["scope"], ["identify"])   # 이메일 미수집
        return query["state"][0]

    def mock_discord(self, me):
        token_resp = mock.Mock(**{"json.return_value": {"access_token": "t"}})
        me_resp = mock.Mock(**{"json.return_value": me})
        return (mock.patch("accounts.services.requests.post", return_value=token_resp),
                mock.patch("accounts.services.requests.get", return_value=me_resp))

    def callback(self, state, me=None):
        post, get = self.mock_discord(me or self.ME)
        with post, get:
            return self.client.get(reverse("accounts:discord_callback"), {"code": "c", "state": state})

    def test_first_login_creates_user_and_sets_cookies(self):
        resp = self.callback(self.start_login())
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/chat/")
        account = SocialAccount.objects.get(provider_user_id="998877")
        self.assertEqual((account.user.username, account.display_name), ("discord_998877", "새 사용자"))
        self.assertFalse(account.user.has_usable_password())
        self.assertEqual(decode_token(resp.cookies[ACCESS_COOKIE].value, "access")["user_id"], account.user_id)
        self.assertIn(REFRESH_COOKIE, resp.cookies)

    def test_second_login_updates_profile_without_new_user(self):
        self.callback(self.start_login())
        self.client.cookies.clear()
        self.callback(self.start_login(), me={**self.ME, "global_name": "바뀐 이름"})
        self.assertEqual(SocialAccount.objects.filter(provider_user_id="998877").count(), 1)
        self.assertEqual(SocialAccount.objects.get(provider_user_id="998877").display_name, "바뀐 이름")

    def test_state_mismatch_is_rejected(self):
        self.start_login()
        resp = self.callback("forged-state")
        self.assertEqual(resp["Location"], HOME)
        self.assertFalse(SocialAccount.objects.exists())

    def test_cancel_goes_home(self):
        self.start_login()
        resp = self.client.get(reverse("accounts:discord_callback"), {"error": "access_denied"})
        self.assertEqual(resp["Location"], HOME)

    def test_discord_api_error_returns_502(self):
        state = self.start_login()
        with mock.patch("accounts.services.requests.post", side_effect=services.requests.ConnectionError("down")):
            resp = self.client.get(reverse("accounts:discord_callback"), {"code": "c", "state": state})
        self.assertEqual(resp.status_code, 502)

    @override_settings(DISCORD_CLIENT_ID="")
    def test_not_configured_returns_503(self):
        self.assertEqual(self.client.get(reverse("accounts:discord_login")).status_code, 503)

    def test_external_next_is_replaced_with_home(self):
        self.callback(self.start_login(next_url="https://evil.example.com/"))
        self.client.cookies.clear()
        resp = self.callback(self.start_login(next_url="https://evil.example.com/"))
        self.assertEqual(resp["Location"], HOME)


class AccountServiceTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = Course.objects.create(name="A과정")
        cls.b = Course.objects.create(name="B과정")
        _, cls.s1 = make_discord_user("s1", course=cls.a)
        cls.s1.cohort = 1
        cls.s1.save()
        _, cls.s2 = make_discord_user("s2", course=cls.a)
        cls.s2.cohort = 2
        cls.s2.save()
        _, cls.s3 = make_discord_user("s3")
        _, cls.m1 = make_discord_user("m1", role=SocialAccount.Role.MANAGER)

    def accounts(self):
        return SocialAccount.objects.filter(provider=SocialAccount.Provider.DISCORD)

    def test_filter_by_course_limits_cohort_options(self):
        qs, cohorts = services.filter_accounts(self.accounts(), str(self.a.pk), "", "")
        self.assertEqual(set(qs), {self.s1, self.s2})
        self.assertEqual(cohorts, [1, 2])

    def test_filter_unassigned_and_role(self):
        qs, _ = services.filter_accounts(self.accounts(), "none", "", SocialAccount.Role.STUDENT)
        self.assertEqual(set(qs), {self.s3})

    def test_invalid_filter_values_are_ignored(self):
        qs, _ = services.filter_accounts(self.accounts(), "abc", "x", "owner")
        self.assertEqual(qs.count(), 4)

    def test_assign_course_skips_managers(self):
        updated, skipped = services.assign_course([self.s3.pk, self.m1.pk], self.b, 5)
        self.assertEqual((updated, skipped), (1, 1))
        self.s3.refresh_from_db()
        self.assertEqual((self.s3.course_id, self.s3.cohort), (self.b.pk, 5))

    def test_change_role_to_manager_and_back(self):
        services.change_role(self.s1, SocialAccount.Role.MANAGER)
        self.assertEqual((self.s1.course.name, self.s1.cohort), (Course.MANAGER_NAME, 0))
        services.change_role(self.s1, SocialAccount.Role.STUDENT)
        self.assertEqual((self.s1.course, self.s1.cohort, self.s1.onboarding_done), (None, None, False))

    def test_course_in_use_cannot_be_deleted(self):
        with self.assertRaises(services.CourseError):
            services.delete_course(self.a)
