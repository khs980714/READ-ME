from django.urls import path

from . import views

app_name = "devtools"

# 개발자 페이지 (관리자 전용)
urlpatterns = [
    path("", views.index, name="index"),
    path("api/catalog/", views.api_catalog, name="api_catalog"),
    path("api/settings/", views.api_settings, name="api_settings"),
    path("api/status/", views.api_status, name="api_status"),
    path("api/status/check/", views.api_status_check, name="api_status_check"),
    path("api/benchmark/", views.api_benchmark, name="api_benchmark"),
    path("api/benchmark/runs/<int:run_id>/", views.api_benchmark_run, name="api_benchmark_run"),
    path("api/benchmark/history/", views.api_benchmark_history, name="api_benchmark_history"),
    path("api/benchmark/books/", views.api_benchmark_books, name="api_benchmark_books"),
    path("api/benchmark/cases/", views.api_cases, name="api_cases"),
    path("api/benchmark/cases/<int:case_id>/", views.api_case, name="api_case"),
]
