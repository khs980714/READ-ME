from django.urls import path
from . import views

app_name = "books"

urlpatterns = [
    path("", views.book_list, name="list"),
    path("stats/", views.stats_page, name="stats"),
    path("stats/api/", views.stats_api, name="stats_api"),
    path("stats/books/", views.stats_books_api, name="stats_books_api"),
    path("stats/chat/", views.chat_stats_api, name="chat_stats_api"),
    path("books/<int:pk>/", views.book_detail, name="detail"),
    # 도서 관리 (staff 전용)
    path("manage/", views.book_manage, name="manage"),
    path("manage/add/", views.book_add, name="add"),
    path("manage/<int:pk>/edit/", views.book_edit, name="edit"),
    path("manage/<int:pk>/delete/", views.book_delete, name="delete"),
    path("manage/<int:pk>/collect/", views.book_collect, name="collect"),
    path("manage/<int:pk>/apply-thumbnail/", views.book_apply_thumbnail, name="apply_thumbnail"),
    path("manage/scrape-url/", views.book_scrape_url, name="scrape_url"),
    path("manage/sync-thumbnails/", views.book_sync_thumbnails, name="sync_thumbnails"),
    # 검색 동의어 (도서 수정 화면 · 데이터 관리 화면 공용 AJAX)
    path("manage/synonyms/save/", views.synonym_save, name="synonym_save"),
    path("manage/synonyms/<int:pk>/delete/", views.synonym_delete, name="synonym_delete"),
    path("manage/synonyms/suggest/", views.synonym_suggest, name="synonym_suggest"),
]
