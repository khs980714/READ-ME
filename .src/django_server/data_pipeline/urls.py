from django.urls import path

from . import views, views_kyobo

app_name = "pipeline"


def _job_urls(job: str, prefix: str, run_name: str, stream_name: str) -> list:
    """작업 하나의 run/stream URL. URL 이름은 템플릿이 쓰는 기존 이름 그대로."""
    return [
        path(f"{prefix}run/", views.run_job, {"job": job}, name=run_name),
        path(f"{prefix}stream/<str:job_id>/", views.job_stream, {"job": job}, name=stream_name),
    ]


urlpatterns = [
    path("", views.pipeline_page, name="index"),
    path("books-list/", views.books_list_api, name="books_list"),
    path("stop/<str:job_id>/", views.stop_job, name="stop"),
    *_job_urls("pipeline", "", "run", "stream"),
    *_job_urls("collect", "collect/", "collect_run", "collect_stream"),
    *_job_urls("embed", "embed/", "embed_run", "embed_stream"),
    *_job_urls("classify", "classify/", "classify_run", "classify_stream"),
    *_job_urls("year", "year/", "year_run", "year_stream"),
    *_job_urls("category", "category/", "category_run", "category_stream"),
    *_job_urls("kyobo", "kyobo/", "kyobo_run", "kyobo_stream"),
    path("classify/apply/", views.classify_apply, name="classify_apply"),
    path("category/apply/", views.category_apply, name="category_apply"),
    path("candidates/search/", views_kyobo.search_book_candidates, name="candidates_search"),
    path("candidates/apply/", views_kyobo.apply_book_candidate, name="candidates_apply"),
    path("thumbnails/scan/", views_kyobo.scan_thumbnails, name="thumbnails_scan"),
    path("thumbnails/clean/", views_kyobo.clean_thumbnails, name="thumbnails_clean"),
    path("kyobo/candidates/", views_kyobo.get_kyobo_candidates, name="kyobo_candidates"),
    path("kyobo/apply/", views_kyobo.apply_kyobo_candidate, name="kyobo_apply"),
    path("kyobo/dismiss/", views_kyobo.dismiss_kyobo_candidates, name="kyobo_dismiss"),
    path("kyobo/reset/", views_kyobo.reset_kyobo_candidates, name="kyobo_reset"),
]
