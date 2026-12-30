"""실행 중 설정 읽기·쓰기 (dev_settings)."""

from .models import DevSetting

STREAMING_KEY = "chat.streaming"


def model_key(role: str) -> str:
    return f"model.{role}"


def streaming_enabled() -> bool:
    return DevSetting.objects.filter(key=STREAMING_KEY).values_list("value", flat=True).first() is True


def save(key: str, value, user=None) -> None:
    DevSetting.objects.update_or_create(key=key, defaults={"value": value, "updated_by": user})
