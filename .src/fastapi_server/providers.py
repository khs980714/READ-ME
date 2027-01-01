"""모델 공급자 목록 — 모두 OpenAI 호환 API로 호출합니다.

공급자를 추가하려면 PROVIDERS에 한 줄 넣고, 키는 .env(config.py)에만 둡니다 (화면·DB에 키를 저장하지 않음).
어떤 역할에 어떤 모델을 쓰는지는 model_config.py (개발자 페이지 > 관리에서 변경).
"""

import re
from dataclasses import dataclass

import httpx
import openai

from config import settings


@dataclass(frozen=True)
class Provider:
    label: str
    base_url: str
    api_key: str
    kinds: tuple[str, ...]          # 제공하는 모델 종류: "llm" · "embedding"
    embed_timeout: float = 20.0
    key_name: str = ""              # 설정이 없을 때 안내할 환경 변수 이름

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.api_key)


PROVIDERS: dict[str, Provider] = {
    "local": Provider("Local", settings.LOCAL_MODEL_URL.rstrip("/") + "/v1" if settings.LOCAL_MODEL_URL else "",
                      "local", ("embedding",), embed_timeout=80.0,   # CPU라 긴 소개글은 10초 이상, 작업이 겹치면 차례를 기다림
                      key_name="LOCAL_MODEL_URL"),
    "nvidia": Provider("NVIDIA NIM", settings.NVIDIA_NIM_BASE_URL, settings.NVIDIA_API_KEY,
                       ("llm", "embedding"), key_name="NVIDIA_API_KEY"),
    "groq": Provider("Groq", settings.GROQ_BASE_URL, settings.GROQ_API_KEY, ("llm",), key_name="GROQ_API_KEY"),
}

# 벡터 공간이 같은 모델 묶음 — 이 안에서는 도서 벡터를 다시 만들지 않고 바꿀 수 있음.
# Nemotron 3.5 Embed 1B는 Nemotron 3 Embed 1B의 텍스트 부분을 고정한 채 이미지 기능만 더한 모델
# (모델 카드 명시, 도서 표본으로도 확인: workspace/embedding/nim-self-host.md)
_SPACES: dict[tuple[str, str], str] = {
    ("nvidia", "nvidia/nemotron-3.5-embed-1b"): "nemotron-3-embed-1b",
    ("local", "nvidia/Nemotron-3-Embed-1B-BF16"): "nemotron-3-embed-1b",
}

_EMBED_RE = re.compile(r"embed|bge-|KURE|e5-|gte-", re.IGNORECASE)
# 채팅에 쓸 수 없는 모델 (음성·안전 분류·보상·재정렬 등)
_NOT_CHAT_RE = re.compile(r"whisper|tts|guard|safety|reward|rerank|parse|clip|orpheus|detector|translate", re.IGNORECASE)


def embedding_space(provider: str, model: str) -> str:
    return _SPACES.get((provider, model), f"{provider}:{model}")


def redact(text: str) -> str:
    """오류 문구에 섞인 API 키 제거 (화면·Discord로 나가기 전)."""
    for p in PROVIDERS.values():
        if len(p.api_key) > 8:
            text = text.replace(p.api_key, "***")
    return text


def describe_error(exc: BaseException) -> tuple[str, str]:
    """예외 → (에러 코드, 설명). 서버 상태 화면과 Discord 알림에 그대로 표시."""
    if isinstance(exc, openai.BadRequestError) and exc.code == "json_validate_failed":
        code = "FORMAT"     # Groq: 모델이 JSON 형식을 지키지 못하면 400으로 알려 줌 (요청이 잘못된 것이 아님)
    elif isinstance(exc, openai.APIStatusError):
        code = f"HTTP {exc.status_code}"
    elif isinstance(exc, (openai.APITimeoutError, httpx.TimeoutException, TimeoutError)):
        return "TIMEOUT", "제한 시간 안에 응답이 없습니다"
    elif isinstance(exc, (openai.APIConnectionError, httpx.ConnectError)):
        code = "CONNECTION"
    else:
        code = type(exc).__name__
    return code, redact(str(exc) or code)[:500]


async def list_models(provider_id: str) -> dict:
    """공급자의 /models 조회 → {"id", "label", "ready", "error", "llm": [...], "embedding": [{"id", "space"}]}."""
    p = PROVIDERS[provider_id]
    out = {"id": provider_id, "label": p.label, "kinds": list(p.kinds), "ready": p.ready,
           "error": "", "llm": [], "embedding": []}
    if not p.ready:
        out["error"] = f".env에 {p.key_name}가 없습니다."
        return out
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            resp = await client.get(f"{p.base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {p.api_key}"})
        if resp.status_code != 200:
            out.update(ready=False, error=f"모델 목록 조회 실패 (HTTP {resp.status_code})")
            return out
        ids = sorted({m["id"] for m in resp.json().get("data", []) if isinstance(m.get("id"), str)}, key=str.lower)
    except Exception as exc:
        code, message = describe_error(exc)
        out.update(ready=False, error=f"연결 실패 ({code}): {message}"[:200])
        return out
    if "embedding" in p.kinds:
        out["embedding"] = [{"id": i, "space": embedding_space(provider_id, i)} for i in ids if _EMBED_RE.search(i)]
    if "llm" in p.kinds:
        out["llm"] = [i for i in ids if not _EMBED_RE.search(i) and not _NOT_CHAT_RE.search(i)]
    return out
