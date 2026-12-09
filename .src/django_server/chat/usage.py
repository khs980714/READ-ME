"""챗봇 LLM 토큰 사용량 기록·집계 (계정 관리 > 사용량, accounts/views.usage_manage).

FastAPI 응답 meta.usage = {input_tokens, output_tokens, llm_calls}를 사용자·날짜별로 누적합니다.
"""

import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import F, Max, Sum
from django.utils import timezone

from .models import ChatUsage

logger = logging.getLogger(__name__)

# 사용량 화면 기간 필터: 값 → (표시 이름, 일수 — None이면 전체)
PERIODS = {
    "today": ("오늘", 1),
    "7d": ("최근 7일", 7),
    "30d": ("최근 30일", 30),
    "all": ("전체", None),
}
DEFAULT_PERIOD = "30d"


def _int(v) -> int:
    try:
        return max(int(v or 0), 0)
    except (TypeError, ValueError):
        return 0


def record(user, meta: dict | None) -> None:
    """질문 1건의 사용량을 누적. 실패해도 응답에는 영향 없이 로그만 남김."""
    usage = (meta or {}).get("usage") if isinstance(meta, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    inc = {
        "requests": F("requests") + 1,
        "input_tokens": F("input_tokens") + _int(usage.get("input_tokens")),
        "output_tokens": F("output_tokens") + _int(usage.get("output_tokens")),
        "updated_at": timezone.now(),
    }
    key = {"user": user, "date": timezone.localdate()}
    try:
        if ChatUsage.objects.filter(**key).update(**inc):
            return
        try:
            with transaction.atomic():
                ChatUsage.objects.create(**key)
        except IntegrityError:
            pass  # 동시 요청이 먼저 만듦
        ChatUsage.objects.filter(**key).update(**inc)
    except Exception:
        logger.exception("챗봇 사용량 기록 실패")


def summary(period: str) -> dict:
    """기간 내 사용자별 합계 (토큰 많은 순) + 비로그인 합계 + 전체 합계."""
    days = PERIODS.get(period, PERIODS[DEFAULT_PERIOD])[1]
    qs = ChatUsage.objects.all()
    if days:
        qs = qs.filter(date__gte=timezone.localdate() - timedelta(days=days - 1))
    agg = dict(
        requests=Sum("requests"), input_tokens=Sum("input_tokens"),
        output_tokens=Sum("output_tokens"), last_used=Max("updated_at"),
    )
    rows = list(
        qs.filter(user__isnull=False).values("user").annotate(**agg)
        .annotate(total_tokens=F("input_tokens") + F("output_tokens"))
        .order_by("-total_tokens", "-requests")
    )
    anon = qs.filter(user__isnull=True).aggregate(**agg)
    if anon["requests"]:
        anon["total_tokens"] = (anon["input_tokens"] or 0) + (anon["output_tokens"] or 0)
    else:
        anon = None
    totals = qs.aggregate(requests=Sum("requests"), input_tokens=Sum("input_tokens"),
                          output_tokens=Sum("output_tokens"))
    totals = {k: v or 0 for k, v in totals.items()}
    totals["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    totals["users"] = len(rows)
    return {"rows": rows, "anon": anon, "totals": totals}
