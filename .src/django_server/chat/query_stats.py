"""AI 챗봇 질문 통계 — 질문마다 분석 결과를 ChatQueryStat에 쌓고, 기간별로 집계합니다.

기록: chat.services.send_message (응답 저장 후, FastAPI meta.analysis · recommendations 사용)
화면: 도서 통계 페이지의 "AI 챗봇 통계" (books.views.chat_stats_api → static/js/chat_stats.js)
"""

import logging
from collections import Counter
from datetime import date, timedelta

from django.db.models import Count
from django.utils import timezone

from .models import ChatMessage, ChatQueryStat

logger = logging.getLogger(__name__)

MAX_TOPICS = 5
TOPIC_MAX_LEN = 40
TOP_N = 15

# 기간 버튼: 값 → (표시 이름, 일수 — None이면 전체)
PERIODS = {
    "7d": ("최근 7일", 7),
    "30d": ("최근 30일", 30),
    "90d": ("최근 90일", 90),
    "all": ("전체", None),
}
DEFAULT_PERIOD = "30d"
MAX_RANGE_DAYS = 366 * 3


def _str_list(v, limit: int) -> list[str]:
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for x in v:
        t = " ".join(str(x).split())[:TOPIC_MAX_LEN]
        if t and t.lower() not in (o.lower() for o in out):
            out.append(t)
    return out[:limit]


def group_of(user) -> dict:
    """질문 당시 그룹 스냅숏 — 역할·교육과정·기수 (비로그인은 anon)."""
    G = ChatQueryStat.Group
    if user is None:
        return {"role": G.ANONYMOUS, "course_id": None, "cohort": None}
    from accounts.models import SocialAccount
    sa = SocialAccount.objects.filter(user=user).only("role", "course_id", "cohort").first()
    if sa is None:
        return {"role": G.STUDENT, "course_id": None, "cohort": None}
    role = G.MANAGER if sa.role == SocialAccount.Role.MANAGER else G.STUDENT
    return {"role": role, "course_id": sa.course_id, "cohort": sa.cohort}


def record(meta: dict | None, recommendations: list | None, user=None) -> None:
    """질문 1건 기록. 실패해도 응답에는 영향 없이 로그만 남김."""
    try:
        from books.services import canonical_term

        analysis = (meta or {}).get("analysis") if isinstance(meta, dict) else None
        analysis = analysis if isinstance(analysis, dict) else {}
        intent = analysis.get("intent") or ""
        topics = _str_list([canonical_term(k) for k in _str_list(analysis.get("keywords"), MAX_TOPICS * 2)], MAX_TOPICS)
        book_ids = []
        for r in recommendations or []:
            try:
                book_ids.append(int(r["book_list_id"]))
            except (KeyError, TypeError, ValueError):
                continue
        ChatQueryStat.objects.create(
            date=timezone.localdate(),
            intent=intent if intent in ChatMessage.QuestionType.values else "",
            topics=topics,
            domains=_str_list(analysis.get("domains"), 3),
            level=str(analysis.get("level") or "")[:10],
            book_ids=book_ids[:10],
            is_followup=bool(analysis.get("is_followup")),
            **group_of(user),
        )
    except Exception:
        logger.exception("챗봇 질문 통계 기록 실패")


def _parse_date(v) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def resolve_range(period: str = "", start: str = "", end: str = "") -> tuple[date | None, date, str]:
    """(시작일 또는 None=처음부터, 종료일, 표시 이름). start/end가 있으면 직접 지정 기간."""
    today = timezone.localdate()
    s, e = _parse_date(start), _parse_date(end)
    if s or e:
        e = min(e or today, today)
        s = s or e - timedelta(days=29)
        if s > e:
            s, e = e, s
        s = max(s, e - timedelta(days=MAX_RANGE_DAYS))
        return s, e, f"{s.isoformat()} ~ {e.isoformat()}"
    label, days = PERIODS.get(period, PERIODS[DEFAULT_PERIOD])
    return (today - timedelta(days=days - 1) if days else None), today, label


def _merge_case(counter: Counter) -> list[dict]:
    """대소문자만 다른 표기는 합치고 가장 많이 쓰인 표기로 표시."""
    by_key: dict[str, Counter] = {}
    for name, n in counter.items():
        by_key.setdefault(name.lower(), Counter())[name] += n
    rows = [{"name": c.most_common(1)[0][0], "count": sum(c.values())} for c in by_key.values()]
    return sorted(rows, key=lambda r: (-r["count"], r["name"]))


# 그룹 필터 값: "" 전체 · "manager" 매니저 · "none" 소속 없음(교육과정 미지정·비로그인) · "<교육과정 id>"
GROUP_ALL, GROUP_MANAGER, GROUP_NONE = "", "manager", "none"


def _parse_int(v) -> int | None:
    try:
        return int(v) if str(v).strip() != "" else None
    except (TypeError, ValueError):
        return None


def filter_group(qs, group: str = "", cohort: str = ""):
    """(필터된 qs, 적용된 그룹 dict). 알 수 없는 값은 전체로 봄. 기수는 교육과정을 고른 경우에만."""
    G = ChatQueryStat.Group
    if group == GROUP_MANAGER:
        return qs.filter(role=G.MANAGER), {"group": GROUP_MANAGER, "cohort": None}
    if group == GROUP_NONE:
        return qs.filter(course__isnull=True).exclude(role=G.MANAGER), {"group": GROUP_NONE, "cohort": None}
    course_id = _parse_int(group)
    if course_id is None:
        return qs, {"group": GROUP_ALL, "cohort": None}
    qs = qs.filter(course_id=course_id).exclude(role=G.MANAGER)
    n = _parse_int(cohort)
    if n is not None:
        qs = qs.filter(cohort=n)
    return qs, {"group": str(course_id), "cohort": n}


def group_options() -> dict:
    """필터 선택지: 교육과정(시스템 과정 제외)과 과정별 기수 (소속 인원 + 통계에 남은 값)."""
    from accounts.models import Course, SocialAccount
    courses = list(Course.objects.filter(is_system=False).order_by("name").values("id", "name"))
    ids = [c["id"] for c in courses]
    cohorts: dict[int, set] = {i: set() for i in ids}
    pairs = list(SocialAccount.objects.filter(course_id__in=ids, cohort__isnull=False)
                 .values_list("course_id", "cohort").distinct())
    pairs += list(ChatQueryStat.objects.filter(course_id__in=ids, cohort__isnull=False)
                  .values_list("course_id", "cohort").distinct())
    for cid, n in pairs:
        cohorts[cid].add(n)
    return {"courses": [{**c, "cohorts": sorted(cohorts[c["id"]])} for c in courses]}


def summary(period: str = "", start: str = "", end: str = "", group: str = "", cohort: str = "") -> dict:
    s, e, label = resolve_range(period, start, end)
    qs = ChatQueryStat.objects.filter(date__lte=e)
    if s:
        qs = qs.filter(date__gte=s)
    qs, applied = filter_group(qs, group, cohort)

    topics, domains, books = Counter(), Counter(), Counter()
    total = followups = 0
    for t, d, b, f in qs.values_list("topics", "domains", "book_ids", "is_followup").iterator(chunk_size=2000):
        total += 1
        followups += bool(f)
        topics.update(t or [])
        domains.update(d or [])
        books.update(b or [])

    intent_labels = dict(ChatMessage.QuestionType.choices)
    intents = [{"key": r["intent"], "name": intent_labels.get(r["intent"], "분류 없음"), "count": r["n"]}
               for r in qs.values("intent").annotate(n=Count("id")).order_by("-n")]
    levels = {r["level"] or "": r["n"] for r in qs.values("level").annotate(n=Count("id"))}

    daily_map = {r["date"]: r["n"] for r in qs.values("date").annotate(n=Count("id"))}
    first = s or (min(daily_map) if daily_map else e)
    days = (e - first).days + 1
    daily = [{"date": (first + timedelta(days=i)).isoformat(), "count": daily_map.get(first + timedelta(days=i), 0)}
             for i in range(days)]

    top_books = []
    if books:
        from books.models import BookList
        ids = [i for i, _ in books.most_common(TOP_N * 2)]
        titles = dict(BookList.objects.filter(pk__in=ids).values_list("pk", "title"))
        top_books = [{"id": i, "name": titles[i], "count": n} for i, n in books.most_common(TOP_N * 2) if i in titles][:TOP_N]

    topic_rows = _merge_case(topics)
    return {
        "range": {"start": first.isoformat() if total or s else None, "end": e.isoformat(), "label": label},
        "group": applied,
        "total": total,
        "followups": followups,
        "daily_avg": round(total / days, 1) if days > 0 else 0,
        "topic_total": len(topic_rows),
        "topics": topic_rows[:TOP_N * 2],
        "intents": intents,
        "domains": [{"name": k, "count": n} for k, n in domains.most_common(TOP_N)],
        "levels": levels,
        "daily": daily,
        "books": top_books,
    }
