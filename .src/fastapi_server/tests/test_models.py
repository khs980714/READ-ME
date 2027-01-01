"""모델 공급자·역할별 설정·스트리밍 테스트 (외부 호출 없음).

    docker exec -w /app read-me-fastapi_server-1 python -m unittest tests.test_models
"""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx  # noqa: E402
import openai  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessageChunk  # noqa: E402

import llm  # noqa: E402
import main  # noqa: E402
import model_config  # noqa: E402
import providers  # noqa: E402
from chains.llm_json import invoke_json, partial_text  # noqa: E402
from chains.respond import ChatResult  # noqa: E402
from model_config import ModelRef  # noqa: E402

HEADERS = {"X-Internal-Token": main.settings.INTERNAL_API_TOKEN}


class ModelConfigTest(unittest.TestCase):
    def setUp(self):
        model_config._cache = {}
        model_config.clear_cache()
        self.addCleanup(model_config.clear_cache)

    def test_saved_setting_then_default(self):
        rows = {"model.answer": {"provider": "groq", "model": "g"}, "model.embedding": {"provider": "없는곳", "model": "x"}}
        with mock.patch("db.fetch_dev_settings", return_value=rows) as fetch:
            self.assertEqual(model_config.get_model("answer"), ModelRef("groq", "g"))
            self.assertEqual(model_config.get_model("embedding"), model_config.default_model("embedding"))
        fetch.assert_called_once()      # TTL 캐시

    def test_db_failure_uses_env_default(self):
        with mock.patch("db.fetch_dev_settings", side_effect=RuntimeError("no table")):
            self.assertEqual(model_config.get_model("answer"), model_config.default_model("answer"))

    def test_override_is_scoped(self):
        with mock.patch("db.fetch_dev_settings", return_value={}):
            with model_config.override("answer", ModelRef("groq", "bench")):
                self.assertEqual(model_config.get_model("answer").model, "bench")
                self.assertNotEqual(model_config.get_model("analyzer").model, "bench")
            self.assertNotEqual(model_config.get_model("answer").model, "bench")


class ProviderTest(unittest.TestCase):
    def test_same_space_for_nim_and_local_nemotron(self):
        self.assertEqual(providers.embedding_space("nvidia", "nvidia/nemotron-3.5-embed-1b"),
                         providers.embedding_space("local", "nvidia/Nemotron-3-Embed-1B-BF16"))
        self.assertNotEqual(providers.embedding_space("local", "BAAI/bge-m3"),
                            providers.embedding_space("local", "nlpai-lab/KURE-v1"))

    def test_describe_error(self):
        req = httpx.Request("POST", "http://x")
        self.assertEqual(providers.describe_error(openai.APITimeoutError(req))[0], "TIMEOUT")
        err = openai.NotFoundError("없음", response=httpx.Response(404, request=req), body=None)
        self.assertEqual(providers.describe_error(err)[0], "HTTP 404")

    def test_groq_json_failure_is_format_error(self):
        """Groq는 모델이 JSON을 못 만들면 400을 줌 → 쓸 수 없는 모델(다른 400)과 구분."""
        resp = httpx.Response(400, request=httpx.Request("POST", "http://x"))
        for code, want in (("json_validate_failed", "FORMAT"), ("model_decommissioned", "HTTP 400")):
            self.assertEqual(providers.describe_error(openai.BadRequestError("x", response=resp, body={"code": code}))[0], want)

    def test_api_key_is_redacted(self):
        fake = providers.Provider("x", "http://x", "secret-key-123", ("llm",))
        with mock.patch.dict(providers.PROVIDERS, {"x": fake}):
            self.assertEqual(providers.redact("bad secret-key-123"), "bad ***")


class LocalSyncTest(unittest.TestCase):
    """로컬 서버에는 임베딩으로 Local을 골랐을 때만 모델 이름을, 아니면 None(내리기)을 보냄."""

    def _sync(self, ref, status=200):
        resp = httpx.Response(status, json={"status": "switching"}, request=httpx.Request("PUT", "http://x"))
        with mock.patch("routers.models.get_model", return_value=ref), \
             mock.patch("routers.models.httpx.AsyncClient.put", new=mock.AsyncMock(return_value=resp)) as put:
            r = TestClient(main.app).put("/models/local", json={"force": True}, headers=HEADERS)
        return r, put.call_args.kwargs["json"]

    def test_sends_current_selection(self):
        self.assertEqual(self._sync(ModelRef("local", "m"))[1], {"model": "m", "force": True})
        self.assertEqual(self._sync(ModelRef("nvidia", "m"))[1], {"model": None, "force": True})

    def test_local_server_error(self):
        self.assertEqual(self._sync(ModelRef("local", "m"), status=404)[0].status_code, 502)


class FlowTest(unittest.TestCase):
    """노드 기록: 거친 순서·다음 노드·노드별 결과, 중간에 실패해도 그때까지의 기록."""

    def _flow(self, analysis, **patches):
        from schemas.analysis import QueryAnalysis
        analyze = mock.AsyncMock(side_effect=analysis) if isinstance(analysis, Exception) else mock.AsyncMock(return_value=QueryAnalysis(**analysis))
        models = {"analyzer": {"provider": "groq", "model": "A"}, "answer": {"provider": "groq", "model": "B"}}
        with mock.patch("chains.query_analyzer.analyze_with_llm", new=analyze), mock.patch("db.fetch_dev_settings", return_value={}), \
             mock.patch("chains.respond.gather_candidates", new=mock.AsyncMock(**patches)):
            return TestClient(main.app).post("/models/flow", json={"input": "날씨", "models": models}, headers=HEADERS).json()

    def test_path_and_models(self):
        data = self._flow({"intent": "out_of_scope"})
        self.assertEqual([(n["node"], n["next"], n["model"]) for n in data["nodes"]],
                         [("analyze", "route", "A"), ("route", "server", ""), ("server", "", "")])
        self.assertEqual((data["format"], data["error"], data["nodes"][0]["output"]["intent"]), ("notice", "", "out_of_scope"))

    def test_no_candidates_ends_at_server(self):
        from chains.search import SearchResult
        data = self._flow({"intent": "specific_search"}, return_value=SearchResult(format="book_cards"))
        self.assertEqual([n["node"] for n in data["nodes"]], ["analyze", "route", "search", "server"])
        self.assertEqual((data["format"], data["nodes"][2]["output"]["format"], data["nodes"][2]["model"]), ("notice", "book_cards", ""))

    def test_failed_node_keeps_history(self):
        data = self._flow({"intent": "specific_search"}, side_effect=RuntimeError("boom"))
        self.assertEqual([n["node"] for n in data["nodes"]], ["analyze", "route", "search"])
        self.assertIn("boom", data["error"])
        self.assertEqual(data["nodes"][-1]["error"], data["error"])

    def test_analyzer_fallback_is_recorded(self):
        from chains.search import SearchResult
        data = self._flow(ValueError("bad json"), return_value=SearchResult(format="book_cards"))
        self.assertIn("bad json", data["nodes"][0]["error"])


class EvalRunTest(unittest.TestCase):
    """POST /models/run·embed 를 모델 평가가 쓰는 방식."""

    def post(self, path, **body):
        return TestClient(main.app).post(f"/models/{path}", headers=HEADERS, json={"provider": "nvidia", "model": "m", **body}).json()

    def test_analyzer_returns_raw_and_normalizes_question(self):
        raw = {"intent": "recommend", "keywords": ["Django"]}
        seen = {}

        async def invoke(role, messages):
            seen.update(prompt=messages[0].content, retries=llm.llm_retries.get())
            return raw
        with mock.patch("chains.query_analyzer.invoke_json", new=invoke):
            out = self.post("run", role="analyzer", input="django 입문", retry=False)["output"]
            self.assertEqual(seen["retries"], 0)
            self.post("run", role="analyzer", input="django 입문")
            self.assertEqual(seen["retries"], 1)        # 다음 요청에는 남지 않음
        self.assertIn("DJANGO 입문", seen["prompt"])
        self.assertEqual((out["raw"], out["analysis"]["intent"], out["intent"], out["keywords"]),
                         (raw, "specific_search", "specific_search", ["Django"]))
        self.assertRegex(out["prompt_version"], r"^analyzer-[\d-]+\+[0-9a-f]{8}$")

    def test_embed_normalizes_only_when_asked(self):
        with mock.patch("routers.models.embed_texts", new=mock.AsyncMock(return_value=[[1.0]])) as embed:
            self.post("embed", texts=["aws 책"], input_type="query", normalize=True)
            self.post("embed", texts=["aws 책"], input_type="query")
        self.assertEqual([c.args[1] for c in embed.call_args_list], [["AWS 책"], ["aws 책"]])


class EmbeddingTest(unittest.TestCase):
    def test_wrong_dimension_is_an_error(self):
        with mock.patch.object(llm, "embed_texts", new=mock.AsyncMock(return_value=[[0.0] * 3])), \
             mock.patch.object(llm, "get_model", return_value=ModelRef("local", "m")):
            with self.assertRaisesRegex(RuntimeError, "차원 불일치"):
                asyncio.run(llm.get_embeddings("q"))


class StreamingTest(unittest.TestCase):
    def test_partial_text(self):
        self.assertEqual(partial_text('{"blocks":[{"type":"te'), "")
        self.assertEqual(partial_text('{"blocks":[{"type":"text","content":"안녕 \\"책\\" 추'), '안녕 "책" 추')
        self.assertEqual(partial_text('{"blocks":[{"type":"text","content":"a\\'), "a")
        self.assertEqual(partial_text('{"type":"text","content":"a\\u12'), "")

    def test_invoke_json_reports_growing_text(self):
        pieces = ['{"blocks":[{"type":"text","content":"안', '녕', '"}]}']

        class FakeLLM:
            def bind(self, **kw):
                return self

            async def astream(self, messages):
                for p in pieces:
                    yield AIMessageChunk(content=p)

        seen = []
        with mock.patch("chains.llm_json.get_llm", return_value=FakeLLM()):
            data = asyncio.run(invoke_json("answer", [], seen.append))
        self.assertEqual(seen, ["안", "안녕"])
        self.assertEqual(data["blocks"][0]["content"], "안녕")

    def _stream(self, fake):
        with mock.patch("routers.chat.respond", new=fake):
            r = TestClient(main.app).post("/chat/respond/stream", json={"message": "q"}, headers=HEADERS)
        return [json.loads(line) for line in r.text.splitlines()]

    def test_stream_endpoint(self):
        async def ok(message, history, exclude, emit=None, pending=None):
            emit({"type": "stage", "stage": "analyze"})
            return ChatResult(envelope={"intent": "specific_search", "format": "book_cards", "blocks": []},
                              summary="", recommendations=[], meta={})
        events = self._stream(ok)
        self.assertEqual([e["type"] for e in events], ["stage", "final"])
        self.assertEqual(events[-1]["data"]["format"], "book_cards")

        async def broken(*a, **kw):
            raise RuntimeError("boom")
        self.assertEqual(self._stream(broken), [{"type": "error", "status": 500}])


if __name__ == "__main__":
    unittest.main()
