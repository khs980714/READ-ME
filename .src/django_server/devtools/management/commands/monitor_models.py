"""사용 중인 모델 자동 점검 — 주기는 devtools/health.py 머리말.

    docker exec read-me-backend-1 python manage.py monitor_models           # 지금 한 번 점검
    python manage.py monitor_models --loop                                  # compose model_monitor 서비스가 실행
"""

import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from devtools import client, health

POLL_SECONDS = 20     # 로컬 모델 서버가 재시작된 뒤 선택한 모델을 다시 올리기까지의 최대 대기
# 컨테이너를 켜거나 배포할 때 모델 서버(FastAPI·로컬)가 늦게 떠도 이상으로 알리지 않고 기다리는 시간.
# 이 시간이 지나도 응답이 없으면 실제 고장으로 보고 점검·알림
STARTUP_GRACE_SECONDS = 180


class Command(BaseCommand):
    help = "사용 중인 모델이 동작하는지 점검하고 이상이 있으면 Discord로 알립니다."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="계속 실행하며 점검 시각이 될 때마다 점검")

    def handle(self, *args, **opts):
        if not opts["loop"]:
            self._check()
            return
        down_since = None       # 모델 서버가 응답하지 않기 시작한 시각
        while True:
            try:
                close_old_connections()
                if client.sync_local():     # 로컬 모델 서버가 재시작됐어도 선택한 모델이 올라와 있게
                    down_since = None
                elif down_since is None:
                    down_since = time.monotonic()
                waiting = down_since is not None and time.monotonic() - down_since < STARTUP_GRACE_SECONDS
                now = timezone.now()
                if not waiting and now >= health.next_check_at(now):    # 같은 시각으로 비교해야 첫 점검이 바로 실행됨
                    self._check()
            except Exception as exc:    # DB 재시작·마이그레이션 전 등 — 다음 주기에 다시 시도
                self.stderr.write(f"점검 실패: {type(exc).__name__}: {exc}")
            time.sleep(POLL_SECONDS)

    def _check(self):
        for r in health.run_check():
            self.stdout.write(f"{'정상' if r.ok else '이상'} {r.role} {r.model} {r.latency_ms}ms {r.error_code}")
