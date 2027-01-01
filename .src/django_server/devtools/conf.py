"""실행 중 설정 읽기·쓰기 (dev_settings)."""

from .models import DevSetting

STREAMING_KEY = "chat.streaming"
EVAL_COLUMNS_KEY = "eval.columns"
EVAL_RULES_KEY = "eval.rules"
EVAL_COLUMNS = ["intent", "keywords", "domains", "level", "goal", "mentioned_books"]
EVAL_RULES = {"intent": "any"}


def model_key(role: str) -> str:
    return f"model.{role}"


def streaming_enabled() -> bool:
    return DevSetting.objects.filter(key=STREAMING_KEY).values_list("value", flat=True).first() is True


def eval_settings() -> tuple[list[str], dict[str, str]]:
    """모델 평가의 (채점할 항목, 항목별 any/all). 저장한 적 없으면 기본값."""
    saved = dict(DevSetting.objects.filter(key__in=[EVAL_COLUMNS_KEY, EVAL_RULES_KEY]).values_list("key", "value"))
    return saved.get(EVAL_COLUMNS_KEY, EVAL_COLUMNS), saved.get(EVAL_RULES_KEY, EVAL_RULES)


def save(key: str, value, user=None) -> None:
    DevSetting.objects.update_or_create(key=key, defaults={"value": value, "updated_by": user})
