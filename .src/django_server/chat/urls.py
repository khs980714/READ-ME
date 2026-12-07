from django.urls import path
from . import views

app_name = "chat"

# 챗봇 페이지 + 채팅 API (메시지 전송 시 FastAPI /chat/respond 호출).
urlpatterns = [
    path("", views.chatbot_page, name="page"),
    path("api/sessions/", views.api_sessions, name="api_sessions"),
    path("api/sessions/<uuid:session_id>/", views.api_session_detail, name="api_session_detail"),
    path("api/sessions/<uuid:session_id>/messages/", views.api_send_message, name="api_send_message"),
]
