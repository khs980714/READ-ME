"""Discord OAuth2 로그인 비즈니스 로직.

흐름: authorize URL 생성 → (Discord) → code 교환 → /users/@me 조회 → 사용자 생성/갱신.
scope는 `identify`만 사용합니다 (이메일 미수집).
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from .models import Course, SocialAccount

logger = logging.getLogger(__name__)
User = get_user_model()

DISCORD_AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
DISCORD_TOKEN_URL = "https://discord.com/api/oauth2/token"
DISCORD_ME_URL = "https://discord.com/api/users/@me"
DISCORD_SCOPE = "identify"
REQUEST_TIMEOUT = 10  # 초


class DiscordAuthError(Exception):
    """Discord 토큰 교환·사용자 조회 실패."""


def is_discord_configured() -> bool:
    return bool(settings.DISCORD_CLIENT_ID and settings.DISCORD_CLIENT_SECRET)


def build_authorize_url(state: str, redirect_uri: str) -> str:
    params = {
        "client_id": settings.DISCORD_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": DISCORD_SCOPE,
        "state": state,
    }
    return f"{DISCORD_AUTHORIZE_URL}?{urlencode(params)}"


def fetch_discord_user(code: str, redirect_uri: str) -> dict:
    """authorization code → access token → Discord 사용자 정보. 토큰은 저장하지 않습니다.

    redirect_uri 는 인증 요청 때 보낸 값과 정확히 같아야 합니다 (Discord가 검증).
    """
    try:
        token_resp = requests.post(
            DISCORD_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
            auth=(settings.DISCORD_CLIENT_ID, settings.DISCORD_CLIENT_SECRET),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=REQUEST_TIMEOUT,
        )
        token_resp.raise_for_status()
        access_token = token_resp.json()["access_token"]

        me_resp = requests.get(
            DISCORD_ME_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=REQUEST_TIMEOUT,
        )
        me_resp.raise_for_status()
        data = me_resp.json()
    except (requests.RequestException, KeyError, ValueError) as exc:
        raise DiscordAuthError(str(exc)) from exc

    if not data.get("id"):
        raise DiscordAuthError("Discord 응답에 사용자 ID가 없습니다.")
    return data


@transaction.atomic
def get_or_create_discord_user(data: dict):
    """Discord 사용자 정보로 auth_user를 찾거나 만들고, 프로필을 최신으로 갱신합니다."""
    discord_id = str(data["id"])
    profile = {
        "username": (data.get("username") or "")[:64],
        "display_name": (data.get("global_name") or "")[:64],
        "avatar_hash": data.get("avatar") or "",
        "last_login_at": timezone.now(),
    }

    account = (
        SocialAccount.objects.select_for_update()
        .select_related("user")
        .filter(provider=SocialAccount.Provider.DISCORD, provider_user_id=discord_id)
        .first()
    )
    if account:
        for field, value in profile.items():
            setattr(account, field, value)
        account.save(update_fields=[*profile.keys(), "updated_at"])
        return account.user

    user = User(username=f"discord_{discord_id}")
    user.set_unusable_password()
    user.save()
    SocialAccount.objects.create(
        user=user,
        provider=SocialAccount.Provider.DISCORD,
        provider_user_id=discord_id,
        **profile,
    )
    logger.info("Discord 신규 사용자 생성: user_id=%s", user.pk)
    return user


# ── 교육과정 · 기수 ───────────────────────────────────────────

COHORT_MIN = 1
COHORT_MAX = 999


class CourseError(Exception):
    """교육과정 추가·삭제·배정 검증 실패 (메시지는 화면에 그대로 표시)."""


def selectable_courses():
    """사용자가 선택·배정할 수 있는 교육과정 (시스템 과정 '매니저' 제외)."""
    return Course.objects.filter(is_system=False).order_by("name")


def parse_cohort(raw) -> int:
    try:
        cohort = int(str(raw).strip())
    except (TypeError, ValueError):
        raise CourseError("기수는 숫자로 입력해 주세요.")
    if not COHORT_MIN <= cohort <= COHORT_MAX:
        raise CourseError(f"기수는 {COHORT_MIN}~{COHORT_MAX} 사이로 입력해 주세요.")
    return cohort


def _clean_course_name(name: str, exclude_pk=None) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise CourseError("교육과정명을 입력해 주세요.")
    if len(name) > 50:
        raise CourseError("교육과정명은 50자 이내로 입력해 주세요.")
    if name == Course.MANAGER_NAME:
        raise CourseError(f"'{Course.MANAGER_NAME}'는 매니저 전용 과정이라 사용할 수 없습니다.")
    if Course.objects.filter(name__iexact=name).exclude(pk=exclude_pk).exists():
        raise CourseError(f"'{name}' 교육과정이 이미 있습니다.")
    return name


def create_course(name: str) -> Course:
    return Course.objects.create(name=_clean_course_name(name))


def rename_course(course: Course, name: str) -> Course:
    if course.is_system:
        raise CourseError(f"'{course.name}'는 시스템 과정이라 이름을 바꿀 수 없습니다.")
    course.name = _clean_course_name(name, exclude_pk=course.pk)
    course.save(update_fields=["name"])
    return course


def course_overview():
    """교육과정 편집 화면용: 과정별 전체 인원 + 기수별 인원 [(course, total, [(cohort, n), ...]), ...]."""
    breakdown: dict[int, list[tuple[int, int]]] = {}
    rows = (SocialAccount.objects.filter(course__isnull=False)
            .values("course_id", "cohort").annotate(n=Count("id")).order_by("course_id", "cohort"))
    for r in rows:
        breakdown.setdefault(r["course_id"], []).append((r["cohort"], r["n"]))
    result = []
    for course in Course.objects.order_by("-is_system", "name"):
        cohorts = breakdown.get(course.pk, [])
        result.append((course, sum(n for _, n in cohorts), cohorts))
    return result


def delete_course(course: Course) -> None:
    if course.is_system:
        raise CourseError(f"'{course.name}'는 시스템 과정이라 삭제할 수 없습니다.")
    count = course.members.count()
    if count:
        raise CourseError(f"'{course.name}'에 {count}명이 있어 삭제할 수 없습니다. 먼저 다른 과정으로 옮겨 주세요.")
    course.delete()


def assign_course(account_ids, course: Course, cohort: int) -> tuple[int, int]:
    """선택한 계정들에 교육과정·기수 배정. 매니저는 제외. (배정 수, 제외된 매니저 수) 반환."""
    if course.is_system:
        raise CourseError(f"'{course.name}' 과정은 매니저 역할로만 배정됩니다.")
    qs = SocialAccount.objects.filter(pk__in=account_ids, provider=SocialAccount.Provider.DISCORD)
    skipped = qs.filter(role=SocialAccount.Role.MANAGER).count()
    updated = qs.exclude(role=SocialAccount.Role.MANAGER).update(course=course, cohort=cohort, updated_at=timezone.now())
    return updated, skipped


def filter_accounts(accounts, course: str, cohort: str, role: str):
    """계정 관리 목록 필터 (GET 값 그대로 받음). (필터된 쿼리셋, 기수 선택지) 반환.

    course: 교육과정 pk 또는 "none"(미지정). 기수 선택지는 교육과정 필터만 적용한 결과에서 뽑습니다
    (교육과정을 바꾸면 기수 목록도 그 과정의 기수로 바뀜).
    """
    if course == "none":
        accounts = accounts.filter(course__isnull=True)
    elif course.isdigit():
        accounts = accounts.filter(course_id=int(course))
    cohort_options = sorted(set(
        accounts.exclude(cohort__isnull=True).values_list("cohort", flat=True)
    ))
    if cohort.isdigit():
        accounts = accounts.filter(cohort=int(cohort))
    if role in SocialAccount.Role.values:
        accounts = accounts.filter(role=role)
    return accounts.order_by("course__name", "cohort", "-last_login_at"), cohort_options


def needs_manager_confirm(account: SocialAccount) -> bool:
    """매니저로 바꾸면 기존 교육과정·기수를 덮어쓰게 되는지 (재확인 필요 여부)."""
    return account.course_id is not None and not (account.course and account.course.is_system)


def change_role(account: SocialAccount, new_role: str) -> None:
    """역할 변경. 매니저 → 교육과정 '매니저'·기수 0, 수강생으로 내리면 교육과정 비움(다음 로그인 때 직접 선택)."""
    account.role = new_role
    if new_role == SocialAccount.Role.MANAGER:
        account.course = Course.manager_course()
        account.cohort = 0
    elif account.course_id and account.course.is_system:
        account.course = None
        account.cohort = None
        account.onboarding_done = False   # 다음 로그인 때 본인이 다시 선택
    account.save(update_fields=["role", "course", "cohort", "onboarding_done", "updated_at"])


def needs_onboarding(account: SocialAccount | None) -> bool:
    """가입 후 교육과정 선택을 아직 하지 않은 수강생인지 (고를 과정이 있을 때만).

    '미지정'을 고른 사람은 onboarding_done=True 라서 다시 묻지 않습니다.
    """
    return (
        account is not None
        and account.role == SocialAccount.Role.STUDENT
        and account.course_id is None
        and not account.onboarding_done
        and selectable_courses().exists()
    )


ONBOARDING_UNASSIGNED = "none"   # 교육과정 선택란의 '미지정' 값


def complete_onboarding(account: SocialAccount, course_id, cohort_raw) -> None:
    if course_id == ONBOARDING_UNASSIGNED:
        account.course = None          # 미지정: 기수 없이 저장, 나중에 관리자가 배정
        account.cohort = None
    else:
        course = selectable_courses().filter(pk=course_id).first()
        if course is None:
            raise CourseError("교육과정을 선택해 주세요.")
        account.course = course
        account.cohort = parse_cohort(cohort_raw)
    account.onboarding_done = True
    account.save(update_fields=["course", "cohort", "onboarding_done", "updated_at"])
