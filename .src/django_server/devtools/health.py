"""서비스·모델 상태 점검과 Discord 알림.

자동 점검(manage.py monitor_models --loop, compose model_monitor): 마지막 질문(또는 마지막 점검) 이후
한국 시간 0~8시는 60분, 그 외는 30분이 지나면 지금 쓰는 모델을 모두 점검합니다.
성공한 질문은 모델이 정상이라는 뜻이므로 그때부터 다시 셉니다 (실패한 질문은 통계에 남지 않아 미루지 않음).
이상이 있는 동안에는 복구를 빨리 알리도록 질문과 관계없이 5분마다 점검합니다.
"""

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from django.conf import settings
from django.db import connection
from django.utils import timezone

from chat.models import ChatQueryStat

from . import client
from .models import ModelHealth, Role

logger = logging.getLogger(__name__)

KST = ZoneInfo("Asia/Seoul")
NIGHT_END_HOUR = 8
NIGHT_INTERVAL = timedelta(hours=1)
DAY_INTERVAL = timedelta(minutes=30)
BROKEN_INTERVAL = timedelta(minutes=5)
KEEP_DAYS = 30


# ── 점검 시각 ─────────────────────────────────────────────────

def interval_at(now: datetime) -> timedelta:
    return NIGHT_INTERVAL if now.astimezone(KST).hour < NIGHT_END_HOUR else DAY_INTERVAL


def last_question_at() -> datetime | None:
    return ChatQueryStat.objects.order_by("-created_at").values_list("created_at", flat=True).first()


def next_check_at(now: datetime | None = None) -> datetime:
    now = now or timezone.now()
    last_check = ModelHealth.objects.order_by("-checked_at").values_list("checked_at", flat=True).first()
    if last_check is None:
        return now      # 한 번도 점검하지 않았으면 바로
    if any(not h.ok for h in latest().values()):
        return last_check + BROKEN_INTERVAL
    return max(filter(None, (last_check, last_question_at()))) + interval_at(now)


# ── 모델 점검 ─────────────────────────────────────────────────

def latest() -> dict[str, ModelHealth]:
    """역할별 가장 최근 점검."""
    rows = ModelHealth.objects.order_by("role", "-checked_at", "-id").distinct("role")
    return {h.role: h for h in rows}


def _probe_all() -> list[dict]:
    try:
        results = client.check()
        failed = [r for r in results if not r["ok"]]
        if failed:      # 일시적인 오류로 알림을 보내지 않도록 실패한 것만 한 번 더
            retry = client.check([{k: r[k] for k in ("role", "provider", "model")} for r in failed])
            by_role = {r["role"]: r for r in retry}
            results = [by_role.get(r["role"], r) for r in results]
        return results
    except client.ModelApiError as exc:     # 모델 서버 자체가 죽음 → 모든 역할 실패
        return [{"role": role, "provider": "", "model": "", "ok": False, "error_code": exc.code,
                 "error_message": exc.message, "latency_ms": 0} for role in Role.values]


def record(results: list[dict], trigger: str) -> list[ModelHealth]:
    now = timezone.now()
    return ModelHealth.objects.bulk_create([ModelHealth(
        role=r["role"], provider=r["provider"], model=r["model"], ok=r["ok"],
        error_code=r["error_code"][:60], error_message=r["error_message"][:500],
        latency_ms=r["latency_ms"], trigger=trigger, checked_at=now,
    ) for r in results])


def record_and_notify(results: list[dict], trigger: str) -> list[ModelHealth]:
    """저장하고, 직전 상태에서 고장·복구로 바뀐 것이 있으면 알림."""
    before = latest()
    rows = record(results, trigger)
    notify(before, rows)
    return rows


def run_check(trigger: str = ModelHealth.Trigger.AUTO) -> list[ModelHealth]:
    rows = record_and_notify(_probe_all(), trigger)
    ModelHealth.objects.filter(checked_at__lt=timezone.now() - timedelta(days=KEEP_DAYS)).delete()
    return rows


# ── Discord 알림 ──────────────────────────────────────────────

def _changed(before: dict[str, ModelHealth], rows: list[ModelHealth]) -> tuple[list, list]:
    """(새로 고장 난 것, 복구된 것). 같은 고장이 이어지는 동안에는 다시 알리지 않음."""
    broken, recovered = [], []
    for r in rows:
        prev = before.get(r.role)
        if not r.ok and (prev is None or prev.ok or prev.model != r.model and r.model):
            broken.append(r)
        elif r.ok and prev is not None and not prev.ok:
            recovered.append(r)
    return broken, recovered


def notify(before: dict[str, ModelHealth], rows: list[ModelHealth]) -> bool:
    broken, recovered = _changed(before, rows)
    if not broken and not recovered:
        return False
    lines = []
    if broken:
        lines.append("🔴 **READ:ME 모델 이상**")
        lines += [f"- {Role(r.role).label}: `{r.model or 'FastAPI 모델 서버'}` — `{r.error_code}` {r.error_message[:200]}"
                  for r in broken]
    if recovered:
        lines.append("🟢 **READ:ME 모델 복구**")
        lines += [f"- {Role(r.role).label}: `{r.model}` ({r.latency_ms}ms)" for r in recovered]
    return send_discord("\n".join(lines))


def send_discord(content: str) -> bool:
    url = settings.DISCORD_ALERT_WEBHOOK_URL
    if not url:
        logger.warning("DISCORD_ALERT_WEBHOOK_URL 미설정 — 알림을 보내지 않음: %s", content)
        return False
    try:
        # 오류 문구에 @everyone 등이 섞여도 멘션되지 않게 함
        httpx.post(url, json={"content": content[:1900], "allowed_mentions": {"parse": []}}, timeout=10).raise_for_status()
        return True
    except httpx.HTTPError as exc:
        logger.error("Discord 알림 실패: %s", type(exc).__name__)    # 예외 문구에는 웹훅 주소가 들어 있어 남기지 않음
        return False


# ── 서비스 상태 ───────────────────────────────────────────────

def _service(key: str, name: str, probe) -> dict:
    t0 = timezone.now()
    try:
        detail = probe() or ""
        ok, code, message = True, "", ""
    except Exception as exc:
        ok, detail = False, ""
        code = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        message = str(exc)[:500]
    return {"key": key, "name": name, "ok": ok, "detail": detail, "error_code": code, "error_message": message,
            "latency_ms": round((timezone.now() - t0).total_seconds() * 1000)}


def _probe_db():
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM book_embeddings")
        return f"도서 벡터 {cur.fetchone()[0]}개"


def _probe_redis():
    from django_redis import get_redis_connection
    get_redis_connection("default").ping()


def _probe_http(url: str):
    resp = httpx.get(url, timeout=5)
    resp.raise_for_status()
    return resp.json()


def _probe_local():
    data = _probe_http(f"{settings.LOCAL_MODEL_URL}/health")
    if data.get("error"):
        raise RuntimeError(data["error"])
    if data.get("loading"):
        return f"모델 올리는 중: {data['loading']}"
    return "올라온 모델: " + (", ".join(data.get("loaded") or []) or "없음")


def services() -> list[dict]:
    return [
        _service("django", "Django", lambda: ""),
        _service("fastapi", "FastAPI", lambda: _probe_http(f"{settings.MODEL_SERVER_URL}/health") and ""),
        _service("db", "PostgreSQL", _probe_db),
        _service("redis", "Redis", _probe_redis),
        _service("local_models", "로컬 모델 서버", _probe_local),
    ]
