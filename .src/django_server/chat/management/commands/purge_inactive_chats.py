"""만료된 챗봇 세션 삭제.

  비로그인: 마지막 대화 후 settings.CHAT_ANON_TTL (24시간)
  로그인:   마지막 대화 후 settings.CHAT_USER_TTL (약 6개월)

docker-compose의 chat_purge 서비스가 1시간마다 실행합니다.
  docker exec read-me-backend-1 python manage.py purge_inactive_chats
"""

from django.core.management.base import BaseCommand

from chat.services import purge_expired


class Command(BaseCommand):
    help = "마지막 대화 후 보존 기간이 지난 챗봇 세션을 삭제합니다."

    def handle(self, *args, **options):
        deleted = purge_expired()
        self.stdout.write(f"만료 채팅 세션 {deleted}개 삭제")
