"""질문 하나가 거친 노드 기록 — 어떤 노드가, 어떤 모델로, 무엇을 냈고, 다음에 어디로 갔는지.

    analyze(질문 분석) → route(경로 선택) ┬→ server(서버 응답)
                                          ├→ toc(목차 조회)
                                          └→ search(도서 검색) ┬→ server(서버 응답)
                                                               └→ compose(답변 작성)

직전 응답이 되묻기였으면 맨 앞에 resolve(되묻기 답 확인)가 있고, 답이 "모르겠어요"면 analyze를 건너뜁니다.

개발자 페이지의 "전체 흐름" 벤치마크가 씁니다 (routers/models.py POST /models/flow).
노드를 추가하면 Django devtools/benchmark.py 의 NODES 에도 이름을 넣어야 합니다.
"""

import time
from contextlib import contextmanager

from model_config import get_model
from providers import describe_error


class Trace:
    def __init__(self):
        self.nodes: list[dict] = []

    @contextmanager
    def node(self, name: str, role: str = ""):
        """노드 하나를 실행하는 동안을 감쌈. 앞 노드의 next를 채우고, 실패하면 error를 남긴 뒤 예외를 그대로 올림."""
        if self.nodes:
            self.nodes[-1]["next"] = name
        item = {"node": name, "provider": "", "model": "", "output": {}, "next": "", "error": "", "ms": 0}
        if role:
            item["provider"], item["model"] = get_model(role)
        self.nodes.append(item)
        t0 = time.perf_counter()
        try:
            yield item
        except Exception as exc:
            item["error"] = error_text(exc)
            raise
        finally:
            item["ms"] = round((time.perf_counter() - t0) * 1000)


def error_text(exc: BaseException) -> str:
    code, message = describe_error(exc)
    return f"{code}: {message}"[:500]
