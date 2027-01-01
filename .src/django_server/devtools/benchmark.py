"""모델 벤치마크 — 문항(BenchmarkCase)으로 모델을 평가해 BenchmarkRun에 저장합니다.

실행은 백그라운드 스레드 하나가 대기열(status=queued)을 순서대로 처리합니다
(로컬 모델은 CPU를 다 쓰므로 동시에 돌리면 속도 측정이 틀어짐). gunicorn 워커가 1개인 구성을 전제로 합니다.
"""

import hashlib
import logging
import statistics
import threading
from array import array
from collections import defaultdict
from collections.abc import Iterator
from operator import mul

from django.db import close_old_connections, transaction
from django.utils import timezone

from books.models import Book, BookList
from chat.models import ChatMessage

from . import client
from .models import Area, BenchmarkCase, BenchmarkNode, BenchmarkResult, BenchmarkRun, BenchmarkVector, Role

logger = logging.getLogger(__name__)

EMBED_BATCH = 4
MIXED_MAX = 50      # 정답 사이에 섞여 나온 책을 기록하는 최대 수
TURNS_MAX = 3       # 전체 흐름 문항 하나의 최대 대화 수 (질문 + 되묻기 답 2번)

# 비교표 열: (metrics 키, 표시 이름, 형식). 첫 번째가 순위 기준
METRICS = {
    Area.FLOW: [("accuracy", "통과율", "pct"), ("analyze_ok", "질문 분석", "pct"), ("route_ok", "경로 선택", "pct"),
                ("search_ok", "도서 검색", "pct"), ("answer_ok", "답변", "pct"), ("ms", "1건 중앙값", "ms"),
                ("analyze_ms", "분석 시간", "ms"), ("search_ms", "검색 시간", "ms"), ("compose_ms", "작성 시간", "ms"),
                ("errors", "오류", "int")],
    Role.EMBEDDING: [("p5", "P@5", "pct"), ("hit1", "Top-1", "pct"), ("r10", "R@10", "pct"), ("mrr", "MRR", "num"),
                     ("cover", "정답 밀집도", "pct"), ("cover_rules", "밀집도(규칙 적용)", "pct"),
                     ("query_ms", "질문 1건", "ms"), ("query_p90_ms", "질문 p90", "ms"), ("book_ms", "도서 1권", "ms"),
                     ("dim", "차원", "int")],
    Role.ANALYZER: [("accuracy", "정답률", "pct"), ("ms", "1건 중앙값", "ms"), ("p90_ms", "p90", "ms"), ("errors", "오류", "int")],
    Role.CLASSIFIER: [("accuracy", "정답률", "pct"), ("ms", "1건 중앙값", "ms"), ("p90_ms", "p90", "ms"), ("errors", "오류", "int")],
    Role.ANSWER: [("accuracy", "통과율", "pct"), ("ms", "1건 중앙값", "ms"), ("p90_ms", "p90", "ms"), ("errors", "오류", "int")],
}

# 모델 벤치마크 탭의 분야 (모델 평가 eval* 는 별도 화면이라 빠짐)
AREAS = [a for a in Area if a in METRICS]
# 벤치마크 화면에 보이는 분야. 질문 분석·임베딩은 모델 평가 화면에서 하고, 여기에는 지난 기록만 남김
SCREEN_AREAS = [a for a in AREAS if a not in (Area.ANALYZER, Area.EMBEDDING)]
EVAL_RUNS = (Area.EVAL_ANALYZER, Area.EVAL_EMBEDDING)

# 전체 흐름에서 모델을 고를 수 있는 역할
FLOW_ROLES = (Role.ANALYZER, Role.ANSWER, Role.EMBEDDING)
# FastAPI chains/trace.py 의 노드
NODES = {"resolve": "되묻기 답 확인", "analyze": "질문 분석", "route": "경로 선택", "search": "도서 검색", "toc": "목차 조회",
         "server": "서버 응답", "compose": "답변 작성"}
# FastAPI formats/registry.py 의 응답 양식
FORMATS = {"book_cards": "도서 추천", "book_table": "도서 목록", "book_groups": "갈래별 도서", "level_ladder": "난이도별 추천", "roadmap": "로드맵",
           "cert_kit": "자격증", "book_detail": "도서 상세", "comparison": "도서 비교", "toc_match": "목차 검색",
           "toc_full": "전체 목차", "clarify": "되묻기", "notice": "안내"}


# ── 문항 ──────────────────────────────────────────────────────

class InvalidCase(ValueError):
    pass


def _words(raw) -> list[str]:
    items = raw if isinstance(raw, list) else str(raw or "").replace("\n", ",").split(",")
    return list(dict.fromkeys(s for x in items if (s := str(x).strip())))


def _book_codes(raw) -> list[str]:
    codes = [c.upper() for c in _words(raw)]
    known = set(Book.objects.filter(book_code__in=codes).values_list("book_code", flat=True))
    if missing := [c for c in codes if c not in known]:
        raise InvalidCase("없는 도서 코드입니다: " + ", ".join(missing[:5]))
    return codes


def clean_expected(role: str, raw, turn: int = 1) -> dict:
    """화면 입력(문자열·목록, 전체 흐름은 dict) → expected 저장 형식. 잘못되면 InvalidCase.

    전체 흐름은 되묻기에 보낼 답(reply)과 그 응답의 기대값(after)을 이어 적을 수 있음.
    """
    if role == Area.FLOW:
        raw = raw if isinstance(raw, dict) else {}
        if raw.get("format") not in FORMATS:
            raise InvalidCase("나와야 할 응답 양식을 선택하세요.")
        out = {"format": raw["format"]}
        if raw.get("intent"):
            if raw["intent"] not in ChatMessage.QuestionType.values:
                raise InvalidCase("질문 유형을 선택하세요.")
            out["intent"] = raw["intent"]
        if codes := _book_codes(raw.get("book_codes")):
            out["book_codes"] = codes
        if words := _words(raw.get("contains")):
            out["contains"] = words[:20]
        if words := _words(raw.get("excludes")):
            out["excludes"] = words[:20]
        if reply := str(raw.get("reply") or "").strip():
            if turn >= TURNS_MAX:
                raise InvalidCase(f"이어지는 답은 {TURNS_MAX - 1}번까지 넣을 수 있습니다.")
            if out["format"] != "clarify":
                raise InvalidCase("이어지는 답은 응답 양식이 되묻기일 때만 넣을 수 있습니다.")
            out["reply"] = reply[:500]
            out["after"] = clean_expected(role, raw.get("after"), turn + 1)
        return out
    if role == Role.EMBEDDING:
        raw = raw if isinstance(raw, dict) else {"book_codes": raw}
        codes = _book_codes(raw.get("book_codes"))
        if not codes:
            raise InvalidCase("정답 도서를 하나 이상 선택하세요.")
        out = {"book_codes": codes}
        if words := _words(raw.get("keywords")):
            out["keywords"] = words[:6]
        if raw.get("holdout"):
            out["holdout"] = True
        return out
    if role == Role.ANALYZER:
        if raw not in ChatMessage.QuestionType.values:
            raise InvalidCase("질문 유형을 선택하세요.")
        return {"intent": raw}
    if role == Role.CLASSIFIER:
        if raw not in BookList.Difficulty.values:
            raise InvalidCase("난이도를 선택하세요.")
        return {"difficulty": raw}
    if role == Role.ANSWER:
        words = _words(raw)
        if not words:
            raise InvalidCase("응답에 들어 있어야 할 말을 하나 이상 입력하세요.")
        return {"contains": words[:20]}
    raise InvalidCase("알 수 없는 모델 종류입니다.")


# ── 임베딩 평가 ───────────────────────────────────────────────

def _normalize(vector: list[float]) -> array:
    norm = sum(map(mul, vector, vector)) ** 0.5 or 1.0
    return array("f", (x / norm for x in vector))


def _p90(xs: list[float]) -> float:
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * 0.9))]


def book_vectors(run: BenchmarkRun, books: list[BookList], embed=None) -> tuple[dict[int, array], float | None]:
    """도서 벡터 (캐시에 없거나 제목·소개가 바뀐 책만 새로 만듦) + 새로 만든 책의 1권당 시간(ms).

    embed: client.embed 대신 쓸 함수 (평가는 기다렸다가 다시 보내는 것을 넘김).
    """
    embed = embed or client.embed
    texts = {b.pk: f"{b.title}\n{b.description}".strip() for b in books}     # routers/embed.py와 같은 형식
    hashes = {pk: hashlib.sha256(t.encode()).hexdigest() for pk, t in texts.items()}
    key = {"provider": run.provider, "model": run.model}
    vectors = {}
    for v in BenchmarkVector.objects.filter(**key, book_list_id__in=texts):
        if v.text_hash == hashes[v.book_list_id]:
            vectors[v.book_list_id] = array("f", bytes(v.vector))
    todo = [pk for pk in texts if pk not in vectors]
    run.progress += len(vectors)
    elapsed = 0
    for i in range(0, len(todo), EMBED_BATCH):
        batch = todo[i:i + EMBED_BATCH]
        found, ms = embed(run.provider, run.model, [texts[pk] for pk in batch], "passage")
        elapsed += ms
        for pk, raw in zip(batch, found):
            vectors[pk] = _normalize(raw)
            BenchmarkVector.objects.update_or_create(**key, book_list_id=pk, defaults={
                "text_hash": hashes[pk], "vector": vectors[pk].tobytes()})
        run.progress += len(batch)
        _save(run, "progress")
    return vectors, (elapsed / len(todo) if todo else None)


def score_ranking(ranked: list[int], relevant: set[int]) -> dict:
    """한 질문의 순위 점수. 정답이 5권(10권)보다 적으면 그 수로 나눔 → 모두 찾으면 100%."""
    first = next((n for n, i in enumerate(ranked, 1) if i in relevant), None)
    return {
        "hit1": float(bool(ranked) and ranked[0] in relevant),
        "p5": sum(i in relevant for i in ranked[:5]) / min(5, len(relevant)),
        "r10": sum(i in relevant for i in ranked[:10]) / min(10, len(relevant)),
        "mrr": 1 / first if first else 0.0,
    }


def coverage(ranked: list[int], relevant: set[int]) -> dict:
    """정답이 모두 나오는 순위까지 봤을 때 그중 정답의 비율 (정답 30종이 34위까지 → 30/34). 임계값은 쓰지 않음."""
    until = max((n for n, i in enumerate(ranked, 1) if i in relevant), default=0)
    found = sum(i in relevant for i in ranked)
    return {"found": found, "until": until, "ratio": round(found / until, 4) if until else 0.0}


def _ranking_output(ranked: list[int], relevant: set[int], sims: dict[int, float], titles: dict[int, str]) -> dict:
    """질문 하나의 순위 결과 (화면 표시용)."""
    c = coverage(ranked, relevant)
    row = lambda n, i: {"title": titles[i], "rank": n, "score": round(sims[i], 3)}      # noqa: E731
    mixed = [row(n, i) for n, i in enumerate(ranked[:c["until"]], 1) if i not in relevant]
    return {**c, "threshold": round(sims[ranked[c["until"] - 1]], 3), "p5": round(score_ranking(ranked, relevant)["p5"], 3),
            "top": [{**row(n, i), "ok": i in relevant} for n, i in enumerate(ranked[:5], 1)],
            "mixed": mixed[:MIXED_MAX], "mixed_total": len(mixed)}


class Cancelled(Exception):
    """실행 중에 화면에서 기록을 지우거나 중지함 → 남은 문항을 돌리지 않고 멈춤."""


def _save(run: BenchmarkRun, field: str) -> None:
    rows = BenchmarkRun.objects.filter(pk=run.pk)
    if field != "status":
        rows = rows.filter(status=BenchmarkRun.Status.RUNNING)
    if not rows.update(**{field: getattr(run, field)}):
        raise Cancelled


def _result(case: BenchmarkCase | None, **fields) -> BenchmarkResult:
    """아직 저장하지 않은 질문별 응답 (execute가 한꺼번에 저장)."""
    if case:
        fields = {"case": case, "input": case.input, "expected": case.expected, **fields}
    return BenchmarkResult(**fields)


def searchable_books():
    """검색 대상 도서: 소개가 있고 활성 소장본이 있는 책."""
    return BookList.objects.exclude(description="").filter(books__is_active=True).distinct()


def _run_embedding(run: BenchmarkRun, cases: list[BenchmarkCase]) -> list[BenchmarkResult]:
    books = list(searchable_books())
    titles = {b.pk: b.title for b in books}
    run.total = len(books) + len(cases)
    _save(run, "total")
    client.embed(run.provider, run.model, ["준비"], "query")     # 모델 로딩 시간을 측정에서 뺌
    vectors, book_ms = book_vectors(run, books)

    codes = {c for case in cases for c in case.expected.get("book_codes", [])}
    code_to_id = dict(Book.objects.filter(book_code__in=codes).values_list("book_code", "book_list_id"))
    scores, times, results = [], [], []
    for case in cases:
        wanted = {code_to_id.get(c, c) for c in case.expected.get("book_codes", [])}
        relevant = {i for i in wanted if i in vectors}
        skipped = len(wanted) - len(relevant)       # 지워졌거나, 소개가 없거나, 비활성이라 검색 대상이 아닌 정답
        run.progress += 1
        if not relevant:    # 정답 도서가 지워졌거나 소개가 없음 → 채점에서 제외
            results.append(_result(case, output={"note": "정답 도서를 찾을 수 없어 제외", "skipped": skipped}))
            continue
        found, ms = client.embed(run.provider, run.model, [case.input], "query")
        q = _normalize(found[0])
        sims = {pk: sum(map(mul, q, v)) for pk, v in vectors.items()}
        ranked = sorted(sims, key=sims.get, reverse=True)
        ruled = client.rank(case.input, case.expected.get("keywords", []), [(i, sims[i]) for i in ranked])
        by_vector, by_rules = (_ranking_output(r, relevant, sims, titles) for r in (ranked, ruled))
        s = {**score_ranking(ranked, relevant), "cover": by_vector["ratio"], "cover_rules": by_rules["ratio"]}
        scores.append(s)
        times.append(ms)
        results.append(_result(case, ok=s["hit1"] == 1, ms=ms, output={"vector": by_vector, "rules": by_rules, "skipped": skipped}))
        _save(run, "progress")
    if not scores:
        raise client.ModelApiError("NO_CASES", "채점할 수 있는 문항이 없습니다.")
    run.metrics = {k: round(statistics.mean(s[k] for s in scores), 4) for k in scores[0]}
    run.metrics.update(query_ms=round(statistics.median(times)), query_p90_ms=round(_p90(times)),
                       book_ms=round(book_ms) if book_ms else _previous_metric(run, "book_ms"),
                       dim=len(q), cases=len(scores))
    return results


def _previous_metric(run: BenchmarkRun, key: str):
    """도서 벡터를 캐시로 채워 이번에 재지 못한 값은 직전 결과에서 가져옴."""
    prev = BenchmarkRun.objects.filter(role=run.role, provider=run.provider, model=run.model,
                                       status=BenchmarkRun.Status.DONE).order_by("-finished_at").first()
    return prev.metrics.get(key) if prev else None


# ── LLM 평가 ──────────────────────────────────────────────────

def _squash(text: str) -> str:
    """띄어쓰기·대소문자 차이를 무시하고 비교하기 위한 형태."""
    return "".join(text.lower().split())


def judge(role: str, expected: dict, output: dict) -> tuple[bool, str]:
    """(통과 여부, 화면에 보일 실제 결과)."""
    if role == Role.ANALYZER:
        return output.get("intent") == expected.get("intent"), str(output.get("intent", ""))
    if role == Role.CLASSIFIER:
        return output.get("difficulty") == expected.get("difficulty"), str(output.get("difficulty", ""))
    summary = str(output.get("summary", ""))
    text = _squash(summary)
    missing = [w for w in expected.get("contains", []) if _squash(w) not in text]
    actual = summary[:300]
    if output.get("fallback"):
        return False, f"[모델이 형식을 지키지 못해 기본 카드로 대체됨] {actual}"
    return not missing, (f"[빠진 말: {', '.join(missing)}] " if missing else "") + actual


def _run_llm(run: BenchmarkRun, cases: list[BenchmarkCase]) -> list[BenchmarkResult]:
    run.total = len(cases)
    _save(run, "total")
    passed, times, results, last_error = 0, [], [], None
    for case in cases:
        try:
            output, ms = client.run(run.role, run.provider, run.model, case.input)
            ok, actual = judge(run.role, case.expected, output)
            passed += ok
            times.append(ms)
            results.append(_result(case, ok=ok, ms=ms, output={"actual": actual}))
        except client.ModelApiError as exc:
            last_error = exc
            results.append(_result(case, ok=False, error=str(exc)[:600]))
        run.progress += 1
        _save(run, "progress")
    if not times:
        raise last_error
    run.metrics = {"accuracy": round(passed / len(cases), 4), "ms": round(statistics.median(times)),
                   "p90_ms": round(_p90(times)), "errors": len(cases) - len(times), "cases": len(cases)}
    return results


# ── 전체 흐름 평가 ────────────────────────────────────────────

def judge_flow(expected: dict, data: dict, code_to_id: dict[str, int], titles: str = "") -> dict[str, bool]:
    """노드별 채점 {노드: 통과 여부}. 기대값이 없거나 앞 노드가 틀려 따질 수 없는 노드는 빠짐.

    titles: 응답에 나온 도서 제목을 이은 글자 (excludes 확인용).
    """
    nodes = {n["node"]: n for n in data["nodes"]}
    if not nodes:
        return {}
    last = data["nodes"][-1]
    out = {name: False for name, n in nodes.items() if n["error"]}
    # 되묻기에 "모르겠어요"라고 답하면 다시 분석하지 않아 analyze가 없음 → 응답의 유형으로 답 확인 노드를 채점
    head = "analyze" if "analyze" in nodes else data["nodes"][0]["node"]
    if head not in out and expected.get("intent"):
        out[head] = (nodes[head]["output"].get("intent") if head == "analyze" else data["intent"]) == expected["intent"]
    if data["error"] or out.get(head) is False:
        return out

    # 양식은 경로 선택이 정하고, 검색 결과에 따라 도서 검색이 바꿀 수 있음 → 처음 어긋난 노드의 책임
    if want := expected.get("format"):
        out["route"] = data["format"] == want or nodes["route"]["output"].get("format") == want
        if out["route"] and "search" in nodes:
            out["search"] = data["format"] == want or nodes["search"]["output"].get("format") == want
        if data["format"] != want and all(out.values()):
            out["search" if "search" in nodes else last["node"]] = False      # 예: 도서를 못 찾아 안내로 끝남
    if codes := expected.get("book_codes"):
        target = nodes.get("search", last)
        found = {b["book_list_id"] for b in target["output"].get("books", [])}
        out[target["node"]] = out.get(target["node"], True) and all(code_to_id.get(c) in found for c in codes)
    if last["node"] == "compose" or expected.get("contains"):
        said = judge(Role.ANSWER, expected, {"summary": data["summary"], "fallback": last["output"].get("fallback")})[0]
        out[last["node"]] = out.get(last["node"], True) and said
    if words := expected.get("excludes"):
        text = _squash(data["summary"] + titles)
        out[last["node"]] = out.get(last["node"], True) and not any(_squash(w) in text for w in words)
    return out


def _flow_turns(text: str, models: dict, expected: dict) -> Iterator[tuple[str, dict, dict]]:
    """문항 하나의 대화를 차례로 실행: (보낸 말, 응답, 그 응답의 기대값). 되묻지 않았으면 다음 답은 보내지 않음."""
    pending = None
    while True:
        data = client.flow(text, models, pending)
        yield text, data, expected
        pending = data.get("pending")
        if not expected.get("reply") or not pending:
            return
        text, expected = expected["reply"], expected.get("after", {})


def _codes_in(expected: dict) -> set[str]:
    return set(expected.get("book_codes", [])) | (_codes_in(expected["after"]) if expected.get("after") else set())


def _turn_nodes(data: dict, checks: dict[str, bool], turn: int, seq: int) -> list[BenchmarkNode]:
    """응답 하나의 노드 기록. 두 번째 대화부터는 output에 turn을 넣어 구분."""
    mark = {"turn": turn} if turn > 1 else {}
    return [BenchmarkNode(
        seq=n_seq, node=n["node"], provider=n["provider"], model=n["model"], output={**n["output"], **mark}, next_node=n["next"],
        ok=checks.get(n["node"]), ms=n["ms"], error=n["error"][:600]) for n_seq, n in enumerate(data["nodes"], seq + 1)]


def _run_flow(run: BenchmarkRun, cases: list[BenchmarkCase]) -> list[BenchmarkResult]:
    items = [(None, run.question)] if run.question else [(c, c.input) for c in cases]
    run.total = len(items)
    _save(run, "total")
    codes = {c for case, _ in items if case for c in _codes_in(case.expected)}
    code_to_id = dict(Book.objects.filter(book_code__in=codes).values_list("book_code", "book_list_id"))

    results, turn_ms, node_ms, node_ok, last_error = [], [], defaultdict(list), defaultdict(list), None
    for case, text in items:
        run.progress += 1
        base = {} if case else {"input": text}
        turns, nodes, passed, wants_more = [], [], True, False
        try:
            for said, data, expected in _flow_turns(text, run.role_models, case.expected if case else {}):
                shown = [b["book_list_id"] for b in data["nodes"][-1]["output"].get("books", [])] if data["nodes"] else []
                titles = " ".join(BookList.objects.filter(pk__in=shown).values_list("title", flat=True)) if expected.get("excludes") else ""
                checks = judge_flow(expected, data, code_to_id, titles) if case else {}
                passed = passed and not data["error"] and all(checks.values())
                turns.append({"input": said, "ms": data["latency_ms"], "error": data["error"], **{k: data[k] for k in ("intent", "format", "summary")}})
                nodes += _turn_nodes(data, checks, len(turns), len(nodes))
                wants_more = bool(expected.get("reply"))      # True로 끝나면 되묻지 않아 다음 답을 보내지 못한 것
        except client.ModelApiError as exc:
            last_error = exc
            if not turns:
                results.append(_result(case, ok=False, error=str(exc)[:600], **base))
                continue
            passed, turns[-1]["error"] = False, str(exc)
        last = turns[-1]
        output = {k: last[k] for k in ("intent", "format", "summary")}
        if len(turns) > 1:
            output["turns"] = [{k: t[k] for k in ("input", "format", "summary")} for t in turns]
        result = _result(case, ms=sum(t["ms"] for t in turns), error=last["error"][:600], **base,
                         ok=(passed and not wants_more) if case else (False if last["error"] else None), output=output)
        result.new_nodes = nodes
        results.append(result)
        turn_ms += [t["ms"] for t in turns]
        for n in result.new_nodes:
            node_ms[n.node].append(n.ms)
            if n.ok is not None:
                node_ok["analyze" if n.node == "resolve" else n.node if n.node in ("analyze", "route", "search") else "answer"].append(n.ok)
        _save(run, "progress")
    if not turn_ms:
        raise last_error
    _add_titles(results)

    median = lambda xs: round(statistics.median(xs)) if xs else None      # noqa: E731
    run.metrics = {"ms": median(turn_ms), "cases": len(items), "errors": sum(bool(r.error) for r in results),
                   **{f"{k}_ms": median(node_ms[k]) for k in ("analyze", "search", "compose")}}
    if not run.question:
        run.metrics["accuracy"] = round(sum(r.ok is True for r in results) / len(items), 4)
        run.metrics.update({f"{k}_ok": round(statistics.mean(node_ok[k]), 4) if node_ok[k] else None
                            for k in ("analyze", "route", "search", "answer")})
    return results


def _add_titles(results: list[BenchmarkResult]) -> None:
    """노드 응답의 book_list_id에 제목을 붙임 (도서가 나중에 바뀌어도 당시 기록을 읽을 수 있게)."""
    books = [b for r in results for n in getattr(r, "new_nodes", []) for b in n.output.get("books", [])]
    titles = dict(BookList.objects.filter(pk__in={b["book_list_id"] for b in books}).values_list("pk", "title"))
    for b in books:
        b["title"] = titles.get(b["book_list_id"], "")


# ── 대기열 ────────────────────────────────────────────────────

_worker_lock = threading.Lock()
_worker: threading.Thread | None = None


def execute(run: BenchmarkRun) -> None:
    if run.role in EVAL_RUNS:
        from . import eval_runner       # eval_runner가 이 모듈을 쓰므로 여기서 불러옴
        return eval_runner.execute(run)
    run.status = BenchmarkRun.Status.RUNNING
    results = []
    try:
        _save(run, "status")
        cases = list(BenchmarkCase.objects.filter(role=run.role, is_active=True))
        if not cases and not run.question:
            raise client.ModelApiError("NO_CASES", "사용 중인 문항이 없습니다. 문항을 먼저 추가하세요.")
        runner = {Area.FLOW: _run_flow, Area.EMBEDDING: _run_embedding}.get(run.role, _run_llm)
        results = runner(run, cases)
        run.status = BenchmarkRun.Status.DONE
    except Cancelled:
        return
    except client.ModelApiError as exc:
        run.status, run.error = BenchmarkRun.Status.FAILED, f"{exc.code}: {exc.message}"[:600]
    except Exception as exc:
        logger.exception("벤치마크 실패 (run=%s)", run.pk)
        run.status, run.error = BenchmarkRun.Status.FAILED, f"{type(exc).__name__}: {exc}"[:600]
    run.finished_at = timezone.now()
    with transaction.atomic():
        saved = BenchmarkRun.objects.filter(pk=run.pk).update(      # 실행 중에 화면에서 지운 기록이면 되살리지 않음
            status=run.status, error=run.error, metrics=run.metrics,
            progress=run.progress, total=run.total, finished_at=run.finished_at)
        if saved:
            _save_results(run, results)


def _save_results(run: BenchmarkRun, results: list[BenchmarkResult]) -> None:
    for seq, r in enumerate(results, 1):
        r.run, r.seq = run, seq
        if r.case_id and not BenchmarkCase.objects.filter(pk=r.case_id).exists():     # 실행 중에 지운 문항
            r.case = None
    BenchmarkResult.objects.bulk_create(results)
    nodes = []
    for r in results:
        for n in getattr(r, "new_nodes", []):
            n.result = r
            nodes.append(n)
    BenchmarkNode.objects.bulk_create(nodes)


def _drain() -> None:
    global _worker
    close_old_connections()
    used_local = False
    try:
        while True:
            with _worker_lock:      # 새 요청이 들어오는 순간과 겹쳐 대기열이 남지 않게 함께 잠금
                run = BenchmarkRun.objects.filter(status=BenchmarkRun.Status.QUEUED).order_by("created_at", "id").first()
                if run is None:
                    _worker = None
                    break
            execute(run)
            used_local = used_local or run.provider == "local" or any(m["provider"] == "local" for m in run.role_models.values())
        if used_local:
            client.sync_local(force=True)       # 테스트하느라 바뀐 로컬 모델을 원래 선택으로
    except Exception:
        logger.exception("벤치마크 작업 스레드 종료")
        with _worker_lock:
            _worker = None
    finally:
        close_old_connections()


def fail_interrupted() -> None:
    """작업 스레드가 없는데 끝나지 않은 기록 = 서버가 재시작되며 끊긴 것."""
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            BenchmarkRun.objects.filter(status__in=[BenchmarkRun.Status.QUEUED, BenchmarkRun.Status.RUNNING]).update(
                status=BenchmarkRun.Status.FAILED, error="서버가 재시작되어 중단되었습니다.", finished_at=timezone.now())


def _wake() -> None:
    """작업 스레드가 없으면 띄움. _worker_lock을 잡은 채로 부를 것."""
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_drain, daemon=True)
        _worker.start()


def _enqueue(rows: list[dict]) -> list[int]:
    """대기열에 넣고 작업 스레드를 깨움. 이미 대기·실행 중인 것과 같으면 건너뜀. 넣은 기록의 id 반환."""
    fail_interrupted()
    active = [BenchmarkRun.Status.QUEUED, BenchmarkRun.Status.RUNNING]
    added = []
    with _worker_lock:
        for row in rows:
            key = {k: row[k] for k in ("role", "provider", "model", "question")}
            if not BenchmarkRun.objects.filter(**key, status__in=active).exists():
                added.append(BenchmarkRun.objects.create(**row).pk)
        if added:
            _wake()
    return added


def resume(run_id: int) -> bool:
    """멈춘 평가를 다시 대기열에 넣음. 받은 응답은 그대로 두고 없는 것만 채움 (eval_runner)."""
    fail_interrupted()
    active = [BenchmarkRun.Status.QUEUED, BenchmarkRun.Status.RUNNING]
    with _worker_lock:
        run = BenchmarkRun.objects.filter(pk=run_id, role__in=EVAL_RUNS, status=BenchmarkRun.Status.FAILED).first()
        if run is None or BenchmarkRun.objects.filter(role=run.role, provider=run.provider, model=run.model, status__in=active).exists():
            return False
        BenchmarkRun.objects.filter(pk=run.pk).update(status=BenchmarkRun.Status.QUEUED, error="", finished_at=None)
        _wake()
    return True


def enqueue(role: str, targets: list[tuple[str, str]], metrics: dict | None = None) -> list[int]:
    """모델마다 1건씩. metrics: 실행 전에 적어 둘 값 (모델 평가의 응답 횟수)."""
    return _enqueue([{"role": role, "provider": p, "model": m, "question": "", "metrics": dict(metrics or {})}
                     for p, m in dict.fromkeys(targets)])


def enqueue_flow(models: dict[str, dict], question: str = "") -> list[int]:
    """역할별 모델 조합으로 전체 흐름 1건. question이 있으면 문항 대신 그 질문 하나만 실행."""
    name = " · ".join(f"{label} {models[role]['model']}" for role, label in
                      ((Role.ANALYZER, "분석"), (Role.ANSWER, "답변"), (Role.EMBEDDING, "임베딩")))
    return _enqueue([{"role": Area.FLOW, "provider": "", "model": name, "role_models": models, "question": question}])


# ── 비교표 ────────────────────────────────────────────────────

def comparison(role: str) -> list[BenchmarkRun]:
    """모델별 최근 완료 결과 1건씩, 좋은 순서로."""
    runs = (BenchmarkRun.objects.filter(role=role, status=BenchmarkRun.Status.DONE, question="")
            .order_by("provider", "model", "-finished_at").distinct("provider", "model"))
    keys = [k for k, _, _ in METRICS[role]][:{Area.EMBEDDING: 3, Area.FLOW: 5}.get(role, 1)]
    speed = "query_ms" if role == Role.EMBEDDING else "ms"
    return sorted(runs, key=lambda r: ([-(r.metrics.get(k) or 0) for k in keys], r.metrics.get(speed) or 0))
