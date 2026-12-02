from django.urls import path
from . import views

app_name = "chat"

# 프로토타입 단계: 챗봇 페이지만 노출합니다.
# (기존 send_message / stream_message API는 feature/AI-Search 브랜치에서 연동 예정)
urlpatterns = [
    path("", views.chatbot_page, name="page"),
]
