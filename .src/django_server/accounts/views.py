import logging
import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth import logout as auth_logout
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from chat import usage as chat_usage

from . import roles, services
from .tokens import (
    clear_admin_cookie,
    clear_jwt_cookies,
    create_access_token,
    create_admin_token,
    create_refresh_token,
    set_access_cookie,
    set_admin_cookie,
    set_refresh_cookie,
)
from .models import Course, SocialAccount

logger = logging.getLogger(__name__)


# ── 관리자 로그인 (/accounts/login/) ──────────────────────────
# 조건: ① Discord 로그인 상태 ② 그 Discord username이 ADMIN_DISCORD_USERNAMES에 있음
#       ③ 관리자(is_staff) 계정 ID/PW 일치 → readme_admin 쿠키 발급 → role = admin

def login_page(request):
    next_url = _safe_next(request, request.POST.get("next") or request.GET.get("next"))
    if roles.has_role(request, roles.ADMIN):
        return HttpResponseRedirect(next_url)

    account = request.discord_account
    context = {"next": next_url, "error": None, "state": "form", "discord_account": account}
    if account is None:
        context["state"] = "need_discord"
    elif not roles.is_admin_discord_username(account.username):
        context["state"] = "not_allowed"
    elif request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        admin_user = authenticate(request, username=username, password=password)
        if admin_user and admin_user.is_active and admin_user.is_staff:
            logger.info("관리자 로그인: admin_user_id=%s discord=%s", admin_user.pk, account.username)
            response = HttpResponseRedirect(next_url)
            set_admin_cookie(response, create_admin_token(request.user, admin_user))
            return response
        context["error"] = "아이디 또는 비밀번호가 올바르지 않습니다."

    status = 403 if context["state"] == "not_allowed" else 200
    return render(request, "accounts/login.html", context, status=status)


@require_POST
def admin_logout_view(request):
    """관리자 로그인만 해제 (Discord 로그인은 유지)."""
    response = HttpResponseRedirect(reverse("books:list"))
    clear_admin_cookie(response)
    return response


@require_POST
def logout_view(request):
    """전체 로그아웃: Discord 로그인 + 관리자 로그인 모두 해제."""
    # Django 세션 제거 (Admin 세션 병행 사용 시에도 안전하게 처리)
    try:
        auth_logout(request)
    except Exception as exc:
        logger.warning("auth_logout 처리 중 예외 (JWT 쿠키 삭제는 계속 진행): %s", exc)

    response = HttpResponseRedirect(reverse("books:list"))
    # 로그인 시와 동일한 속성으로 삭제해야 브라우저가 확실히 제거
    clear_jwt_cookies(response)
    return response


# ── 계정 관리 (관리자 전용) ────────────────────────────────────

def _manage_redirect(request) -> HttpResponseRedirect:
    """처리 후 보던 필터를 유지한 채 목록으로."""
    query = request.POST.get("return_query", "")
    url = reverse("accounts:manage")
    return HttpResponseRedirect(f"{url}?{query}" if query else url)


def _handle_manage_post(request):
    action = request.POST.get("action")
    try:
        if action == "assign":
            ids = request.POST.getlist("account_ids")
            if not ids:
                raise services.CourseError("교육과정을 배정할 사람을 선택해 주세요.")
            course = services.selectable_courses().filter(pk=request.POST.get("course_id")).first()
            if course is None:
                raise services.CourseError("배정할 교육과정을 선택해 주세요.")
            cohort = services.parse_cohort(request.POST.get("cohort"))
            updated, skipped = services.assign_course(ids, course, cohort)
            msg = f"{updated}명을 '{course.name} {cohort}기'로 배정했습니다."
            if skipped:
                msg += f" (매니저 {skipped}명은 제외 — 매니저는 교육과정이 '매니저'로 고정됩니다)"
            messages.success(request, msg)

        elif action == "change_role":
            account = get_object_or_404(SocialAccount.objects.select_related("course"), pk=request.POST.get("account_id"))
            new_role = request.POST.get("role")
            if new_role not in SocialAccount.Role.values or new_role == account.role:
                return _manage_redirect(request)
            # 매니저로 바꾸면 기존 교육과정·기수를 덮어씀 → 재확인
            if (new_role == SocialAccount.Role.MANAGER and services.needs_manager_confirm(account)
                    and request.POST.get("confirm") != "1"):
                query = request.POST.get("return_query", "")
                sep = "&" if query else ""
                return HttpResponseRedirect(f"{reverse('accounts:manage')}?{query}{sep}confirm_manager={account.pk}")
            old_role = account.role
            services.change_role(account, new_role)
            logger.info("역할 변경: account_id=%s %s→%s (by admin_user_id=%s)",
                        account.pk, old_role, new_role, request.admin_user.pk)
            msg = f"{account.name}님의 역할을 '{account.get_role_display()}'(으)로 변경했습니다."
            if new_role == SocialAccount.Role.MANAGER:
                msg += " (교육과정: 매니저, 기수: 0)"
            elif account.course_id is None:
                msg += " 교육과정은 다음 로그인 때 본인이 선택합니다."
            messages.success(request, msg)
    except services.CourseError as exc:
        messages.error(request, str(exc))
    return _manage_redirect(request)


@roles.admin_required
def account_manage(request):
    """Discord 가입자 목록 · 역할 변경 · 교육과정 관리/배정 · 필터."""
    if request.method == "POST":
        return _handle_manage_post(request)

    base = SocialAccount.objects.filter(provider=SocialAccount.Provider.DISCORD)

    # ── 필터 (교육과정 / 기수 / 역할) ──
    f_course = request.GET.get("course", "")
    f_cohort = request.GET.get("cohort", "")
    f_role = request.GET.get("role", "")
    accounts, cohort_options = services.filter_accounts(base.select_related("course"), f_course, f_cohort, f_role)

    # 매니저 전환 재확인 대상
    confirm_account = None
    if request.GET.get("confirm_manager", "").isdigit():
        candidate = base.select_related("course").filter(pk=int(request.GET["confirm_manager"])).first()
        if candidate and candidate.role != SocialAccount.Role.MANAGER and services.needs_manager_confirm(candidate):
            confirm_account = candidate

    query = request.GET.copy()
    query.pop("confirm_manager", None)

    courses = Course.objects.order_by("-is_system", "name")
    rows = [{"account": a, "is_admin_discord": roles.is_admin_discord_username(a.username)} for a in accounts]
    return render(request, "accounts/manage.html", {
        "rows": rows,
        "total_count": base.count(),
        "manager_count": base.filter(role=SocialAccount.Role.MANAGER).count(),
        "student_count": base.filter(role=SocialAccount.Role.STUDENT).count(),
        "unassigned_count": base.filter(course__isnull=True).count(),
        "role_choices": SocialAccount.Role.choices,
        # 필터 목록: 이름이 정확히 '매니저'인 과정은 제외 (매니저는 역할 필터로 조회)
        "filter_courses": [c for c in courses if c.name != Course.MANAGER_NAME],
        "assignable_courses": [c for c in courses if not c.is_system],
        "cohort_options": cohort_options,
        "f_course": f_course,
        "f_cohort": f_cohort,
        "f_role": f_role,
        "return_query": query.urlencode(),
        "confirm_account": confirm_account,
    })


# ── 교육과정 편집 (관리자 전용) ────────────────────────────────

@roles.admin_required
def course_manage(request):
    """교육과정 추가·이름 수정·삭제 + 과정별/기수별 인원."""
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "add":
                course = services.create_course(request.POST.get("name"))
                messages.success(request, f"교육과정 '{course.name}'을(를) 추가했습니다.")
            elif action == "rename":
                course = get_object_or_404(Course, pk=request.POST.get("course_id"))
                old = course.name
                services.rename_course(course, request.POST.get("name"))
                if old != course.name:
                    messages.success(request, f"'{old}' → '{course.name}'(으)로 이름을 바꿨습니다.")
            elif action == "delete":
                course = get_object_or_404(Course, pk=request.POST.get("course_id"))
                name = course.name
                services.delete_course(course)
                messages.success(request, f"교육과정 '{name}'을(를) 삭제했습니다.")
        except services.CourseError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(reverse("accounts:courses"))

    overview = services.course_overview()
    return render(request, "accounts/courses.html", {
        "overview": overview,
        "course_count": sum(1 for c, _, _ in overview if not c.is_system),
        "unassigned_count": SocialAccount.objects.filter(
            provider=SocialAccount.Provider.DISCORD, course__isnull=True).count(),
    })


# ── AI 챗봇 사용량 (관리자 전용) ───────────────────────────────

@roles.admin_required
def usage_manage(request):
    """개인별 챗봇 LLM 토큰 사용량 (기간 필터). 집계는 chat/usage.py."""
    period = request.GET.get("period", chat_usage.DEFAULT_PERIOD)
    if period not in chat_usage.PERIODS:
        period = chat_usage.DEFAULT_PERIOD
    data = chat_usage.summary(period)

    user_ids = [r["user"] for r in data["rows"]]
    socials = {
        s.user_id: s for s in SocialAccount.objects.filter(
            user_id__in=user_ids, provider=SocialAccount.Provider.DISCORD).select_related("course")
    }
    users = get_user_model().objects.in_bulk(user_ids)
    for r in data["rows"]:
        r["account"] = socials.get(r["user"])
        r["django_user"] = users.get(r["user"])
    return render(request, "accounts/usage.html", {
        **data,
        "period": period,
        "periods": [(k, label) for k, (label, _) in chat_usage.PERIODS.items()],
        "period_label": chat_usage.PERIODS[period][0],
    })


# ── 최초 가입: 교육과정 선택 ──────────────────────────────────

def onboarding(request):
    """처음 가입한 수강생이 본인 교육과정·기수를 선택 (매니저 과정 제외)."""
    account = request.discord_account
    next_url = _safe_next(request, request.POST.get("next") or request.GET.get("next"))
    if not services.needs_onboarding(account):
        return HttpResponseRedirect(next_url)

    error = None
    if request.method == "POST":
        try:
            services.complete_onboarding(account, request.POST.get("course_id"), request.POST.get("cohort"))
            messages.success(request, "교육과정이 저장되었습니다.")
            return HttpResponseRedirect(next_url)
        except services.CourseError as exc:
            error = str(exc)

    return render(request, "accounts/onboarding.html", {
        "courses": services.selectable_courses(),
        "next": next_url,
        "error": error,
        "selected_course": request.POST.get("course_id", ""),
        "cohort": request.POST.get("cohort", ""),
    })


# ── Discord OAuth2 로그인 ─────────────────────────────────────

_DISCORD_STATE_KEY = "discord_oauth_state"
_DISCORD_NEXT_KEY = "discord_oauth_next"
_DISCORD_REDIRECT_KEY = "discord_oauth_redirect_uri"


def _discord_redirect_uri(request) -> str:
    """Discord가 로그인 후 돌려보낼 주소: .env DISCORD_REDIRECT_URI 목록 중 접속한 주소와 맞는 것.

    localhost:8000 으로 접속하면 localhost 항목, 다른 PC가 192.168.x.x:8000 으로 접속하면 그 항목.
    맞는 항목이 없으면 첫 번째 항목을 씁니다.
    """
    uris = settings.DISCORD_REDIRECT_URIS
    host = request.get_host().lower()
    for uri in uris:
        if urlsplit(uri).netloc.lower() == host:
            return uri
    return uris[0]


def _safe_next(request, candidate: str | None, default: str | None = None) -> str:
    """오픈 리다이렉트 방지: 같은 호스트의 경로만 허용."""
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return default or reverse("books:list")


@require_GET
def discord_login(request):
    """Discord 인증 화면으로 보냅니다. ?next= 로 로그인 후 돌아갈 경로를 지정합니다."""
    next_url = _safe_next(request, request.GET.get("next"))
    if request.user.is_authenticated:
        return HttpResponseRedirect(next_url)

    if not services.is_discord_configured():
        logger.error("DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET 환경변수가 설정되지 않았습니다.")
        return HttpResponse("Discord 로그인이 아직 설정되지 않았습니다. 관리자에게 문의하세요.",
                            status=503, content_type="text/plain; charset=utf-8")

    state = secrets.token_urlsafe(32)
    request.session[_DISCORD_STATE_KEY] = state
    request.session[_DISCORD_NEXT_KEY] = next_url
    redirect_uri = _discord_redirect_uri(request)
    request.session[_DISCORD_REDIRECT_KEY] = redirect_uri   # 토큰 교환 때 같은 값을 보내야 함
    return HttpResponseRedirect(services.build_authorize_url(state, redirect_uri))


@require_GET
def discord_callback(request):
    """Discord가 code·state를 붙여 되돌려 보내는 주소. 검증 후 JWT 쿠키를 발급합니다."""
    expected_state = request.session.pop(_DISCORD_STATE_KEY, None)
    next_url = _safe_next(request, request.session.pop(_DISCORD_NEXT_KEY, None))
    redirect_uri = request.session.pop(_DISCORD_REDIRECT_KEY, None) or _discord_redirect_uri(request)

    # 사용자가 Discord 화면에서 '취소'한 경우 등 → 홈으로
    if request.GET.get("error"):
        return HttpResponseRedirect(reverse("books:list"))

    state = request.GET.get("state", "")
    code = request.GET.get("code", "")
    if not expected_state or not code or not secrets.compare_digest(state, expected_state):
        logger.warning("Discord 콜백 state 불일치 또는 code 누락")
        return HttpResponseRedirect(reverse("books:list"))

    try:
        discord_user = services.fetch_discord_user(code, redirect_uri)
        user = services.get_or_create_discord_user(discord_user)
    except services.DiscordAuthError as exc:
        logger.warning("Discord 로그인 실패: %s", exc)
        return HttpResponse("Discord 로그인에 실패했습니다. 잠시 후 다시 시도해 주세요.",
                            status=502, content_type="text/plain; charset=utf-8")

    if not user.is_active:
        return HttpResponseRedirect(reverse("books:list"))

    response = HttpResponseRedirect(next_url)
    set_access_cookie(response, create_access_token(user))
    set_refresh_cookie(response, create_refresh_token(user))
    return response
