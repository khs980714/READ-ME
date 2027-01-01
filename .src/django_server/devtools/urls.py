from django.urls import path

from . import eval_views, views

app_name = "devtools"

# 개발자 페이지 (관리자 전용)
urlpatterns = [
    path("", views.index, name="index"),
    path("eval/", eval_views.page, name="eval"),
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
    path("api/eval/", eval_views.api_eval, name="api_eval"),
    path("api/eval/cases/", eval_views.api_eval_cases, name="api_eval_cases"),
    path("api/eval/books/", eval_views.api_eval_books, name="api_eval_books"),
    path("api/eval/cases/bulk/", eval_views.api_eval_bulk, name="api_eval_bulk"),
    path("api/eval/cases/<int:case_id>/", eval_views.api_eval_case, name="api_eval_case"),
    path("api/eval/analysis/", eval_views.api_eval_analysis, name="api_eval_analysis"),
    path("api/eval/analysis/<int:case_id>/", eval_views.api_eval_analysis_case, name="api_eval_analysis_case"),
    path("api/eval/embedding/", eval_views.api_eval_embedding, name="api_eval_embedding"),
    path("api/eval/embedding/<int:case_id>/", eval_views.api_eval_embedding_case, name="api_eval_embedding_case"),
    path("api/eval/settings/", eval_views.api_eval_settings, name="api_eval_settings"),
    path("api/eval/runs/", eval_views.api_eval_runs, name="api_eval_runs"),
    path("api/eval/runs/<int:run_id>/stop/", eval_views.api_eval_stop, name="api_eval_stop"),
    path("api/eval/runs/<int:run_id>/resume/", eval_views.api_eval_resume, name="api_eval_resume"),
]
