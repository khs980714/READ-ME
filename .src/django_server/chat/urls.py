from django.urls import path
from . import views

app_name = "chat"

# 챗봇 페이지 + 채팅 저장 API.
# (기존 send_message / stream_message LLM API는 feature/AI-Search 브랜치에서 연동 예정)
urlpatterns = [
    path("", views.chatbot_page, name="page"),
    path("api/sessions/", views.api_sessions, name="api_sessions"),
    path("api/sessions/<uuid:session_id>/", views.api_session_detail, name="api_session_detail"),
    path("api/sessions/<uuid:session_id>/messages/", views.api_send_message, name="api_send_message"),
]
