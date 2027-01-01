/* 개발자 페이지 — 운영 · 벤치마크(결과 · 실행 · 문항 · 기록) (templates/devtools/index.html, API: devtools/views.py) */
(function () {
  "use strict";

  const { el, when, providerName } = DevTools;      // devtools_common.js

  const root = document.getElementById("devtools");
  const config = JSON.parse(document.getElementById("devtools-config").textContent);
  const $ = (id) => document.getElementById(id);
  const roleOf = (id) => config.roles.find((r) => r.id === id);
  const areaOf = (id) => config.areas.find((a) => a.id === id);     // 벤치마크 분야 = 역할 + 전체 흐름

  let catalog = null;          // 공급자별 모델 목록 (처음 필요할 때 한 번)
  let benchRole = "flow";
  let editing = null;          // 수정 중인 문항
  let pollTimer = null;
  let asked = null;            // 방금 실행한 질문 하나의 기록 id

  // ── 공통 ──────────────────────────────────────────────────
  const api = DevTools.makeApi(root);
  const pageNotice = DevTools.makeNotice($("dvNotice")), caseNotice = DevTools.makeNotice($("caseNotice"));
  const notice = (text, bad) => ($("caseDialog").open ? caseNotice : pageNotice)(text, bad);      // 창이 열려 있으면 창 안에

  /** 버튼을 잠그고 작업 실행. 실패하면 위쪽 안내에 표시 */
  async function busy(button, label, fn) {
    const text = button.textContent;
    button.disabled = true;
    button.textContent = label;
    notice("");
    try { await fn(); } catch (e) { notice(e.message, true); }
    button.disabled = false;
    button.textContent = text;
  }

  async function loadCatalog(force) {
    if (!catalog || force) catalog = await api("catalog/");
    return catalog;
  }

  /** 공급자가 제공하는 해당 종류의 모델 [{id, space?}] */
  function modelsOf(provider, kind) {
    return kind === "embedding" ? provider.embedding : provider.llm.map((id) => ({ id: id }));
  }

  // ── 운영 ──────────────────────────────────────────────────
  let health = {};             // 역할 → 마지막 점검 결과
  const healthCells = {};      // 역할 → 점검 결과를 그릴 자리

  async function showManage() {
    const models = loadCatalog(true).then(() => "", (e) => { catalog = null; return e.message; }).then(drawModels);
    await Promise.all([models, showStatus()]);
  }

  /** 모델 목록을 못 가져와도(FastAPI 이상 등) 점검 결과는 보이게 줄을 그림 */
  function drawModels(error) {
    $("modelRows").replaceChildren(...config.roles.map(modelRow));
    $("providerNotes").replaceChildren(...(catalog ? catalog.providers.filter((p) => p.error).map((p) => p.label + " — " + p.error) : [error]).map((t) => el("li", {}, t)));
    $("streamingToggle").disabled = !catalog;
    if (catalog) $("streamingToggle").checked = catalog.streaming;
  }

  function drawHealth(role) {
    const cell = healthCells[role.id], h = health[role.id];
    if (!cell || !h) return;
    const current = catalog && catalog.current[role.id];
    // 모델을 바꾼 뒤 아직 점검하지 않았으면 예전 모델의 결과이므로 보여 주지 않음
    const known = h.ok != null && (!current || (h.provider === current.provider && h.model === current.model));
    cell.state.replaceChildren(badge(known ? h.ok : null), known ? el("span", { class: "dv-status-sub" }, [h.ok && h.latency_ms + "ms", when(h.checked_at)].filter(Boolean).join(" · ")) : "");
    cell.error.hidden = !(known && !h.ok);
    cell.error.replaceChildren(el("code", {}, h.error_code || "ERROR"), " ", h.error_message || "");
    if (cell.name) cell.name.textContent = h.model ? providerName(h.provider) + " · " + h.model : "";
  }
  function setHealth(models) {
    health = Object.fromEntries(models.map((m) => [m.role, m]));
    config.roles.forEach(drawHealth);
  }

  function modelRow(role) {
    const cell = healthCells[role.id] = { state: el("span", { class: "dv-model-state" }), error: el("div", { class: "dv-error", hidden: true }) };
    const line = (...controls) => {
      drawHealth(role);
      return el("div", { class: "dv-model-row" }, el("span", { class: "dv-model-role" }, role.label), cell.state, controls, cell.error);
    };
    if (!catalog) return line(cell.name = el("span", { class: "dv-model-none dv-status-sub" }));

    const current = catalog.current[role.id];
    const providers = catalog.providers.filter((p) => p.kinds.includes(role.kind));
    const providerSelect = el("select", { "aria-label": role.label + " 공급자" },
      providers.map((p) => el("option", { value: p.id, disabled: !p.ready && p.id !== current.provider }, p.label + (p.ready ? "" : " (사용 불가)"))));
    const modelSelect = el("select", { "aria-label": role.label + " 모델" });
    const save = el("button", { type: "button", class: "dv-btn" }, "저장");

    function fillModels() {
      const provider = providers.find((p) => p.id === providerSelect.value);
      const models = modelsOf(provider, role.kind);
      const options = models.map((m) => {
        const blocked = role.kind === "embedding" && m.space !== current.space;
        return el("option", { value: m.id, disabled: blocked }, m.id + (blocked ? " (벡터 호환 안 됨)" : ""));
      });
      if (provider.id === current.provider && !models.some((m) => m.id === current.model)) {
        options.unshift(el("option", { value: current.model }, current.model + " (목록에 없음)"));
      }
      modelSelect.replaceChildren(...options);
      const usable = options.find((o) => !o.disabled);
      modelSelect.value = provider.id === current.provider ? current.model : (usable ? usable.value : "");
      sync();
    }
    function sync() {
      const same = providerSelect.value === current.provider && modelSelect.value === current.model;
      save.disabled = same || !modelSelect.value;
    }
    providerSelect.value = current.provider;
    providerSelect.addEventListener("change", fillModels);
    modelSelect.addEventListener("change", sync);
    save.addEventListener("click", async () => {
      await busy(save, providerSelect.value === "local" ? "모델 켜는 중…" : "확인 중…", async () => {
        const r = await api("settings/", "POST", { role: role.id, provider: providerSelect.value, model: modelSelect.value });
        current.provider = r.provider;
        current.model = r.model;
        health[role.id] = { ok: true, provider: r.provider, model: r.model, latency_ms: r.latency_ms, checked_at: new Date().toISOString() };
        drawHealth(role);
        notice(role.label + " 모델을 " + r.model + "(으)로 바꿨습니다. 응답 시간 " + r.latency_ms + "ms");
      });
      sync();
    });
    fillModels();
    return line(providerSelect, modelSelect, save);
  }

  $("streamingToggle").addEventListener("change", async (e) => {
    const box = e.target;
    box.disabled = true;
    try {
      await api("settings/", "POST", { streaming: box.checked });
      notice(box.checked ? "스트리밍 응답을 켰습니다." : "스트리밍 응답을 껐습니다.");
    } catch (err) {
      box.checked = !box.checked;
      notice(err.message, true);
    }
    box.disabled = false;
  });

  function badge(ok) {
    return ok == null ? el("span", { class: "dv-badge" }, "점검 전") : el("span", { class: "dv-badge " + (ok ? "is-ok" : "is-bad") }, ok ? "정상" : "이상");
  }

  function statusItem(name, item, sub) {
    const main = el("span", { class: "dv-status-main" }, badge(item.ok), el("span", { class: "dv-status-name" }, name), el("span", { class: "dv-status-sub" }, sub));
    if (item.ok !== false) return el("div", { class: "dv-status" }, main);

    // 문제가 있으면 눌러서 에러 코드 확인
    const box = el("div", { class: "dv-error", hidden: true }, el("code", {}, item.error_code || "ERROR"), " ", item.error_message || "");
    const button = el("button", { type: "button", class: "dv-status", "aria-expanded": "false" }, main);
    button.append(box);
    button.addEventListener("click", () => {
      box.hidden = !box.hidden;
      button.setAttribute("aria-expanded", String(!box.hidden));
    });
    return button;
  }

  async function showStatus() {
    const data = await api("status/");
    $("serviceList").replaceChildren(...data.services.map((s) => statusItem(s.name, s,
      s.ok ? [s.detail, s.latency_ms + "ms"].filter(Boolean).join(" · ") : s.error_code)));
    setHealth(data.models);
  }
  $("statusRefresh").addEventListener("click", (e) => busy(e.target, "확인 중…", showStatus));
  $("statusCheck").addEventListener("click", (e) => busy(e.target, "점검 중…", async () => setHealth((await api("status/check/", "POST")).models)));

  // ── 벤치마크 ──────────────────────────────────────────────
  // 비교표 제목에 마우스를 올리면 보이는 설명
  const METRIC_HELP = {
    p5: "상위 5권 중 정답 비율",
    hit1: "1위 도서가 정답인 질문 비율",
    r10: "정답 도서가 상위 10권 안에 든 비율",
    mrr: "첫 정답 순위 점수 (1위 = 1, 2위 = 0.5)",
    query_ms: "질문 1건 임베딩 시간 (중앙값)",
    query_p90_ms: "질문 10건 중 9건이 이 시간 안에 끝남",
    book_ms: "도서 1권 임베딩 시간",
    dim: "벡터 하나의 숫자 개수",
    ms: "문항 1건 처리 시간 (중앙값)",
    p90_ms: "문항 10건 중 9건이 이 시간 안에 끝남",
    errors: "모델이 응답하지 못한 문항 수",
    analyze_ok: "질문 유형을 맞힌 비율",
    route_ok: "맞는 응답 양식으로 보낸 비율",
    search_ok: "양식을 유지하고 정답 도서를 찾은 비율",
    answer_ok: "마지막 노드의 답변이 기대와 맞은 비율",
    analyze_ms: "질문 분석 노드 시간 (중앙값)",
    search_ms: "도서 검색 노드 시간 (중앙값)",
    compose_ms: "답변 작성 노드 시간 (중앙값)",
    cases: "테스트에 쓴 문항 수",
  };
  const ACCURACY_HELP = {
    flow: "거친 노드가 모두 맞은 질문 비율",
    analyzer: "질문 유형을 맞힌 문항 비율",
    classifier: "난이도를 맞힌 문항 비율",
    answer: "정한 말이 답변에 모두 들어 있는 문항 비율",
  };
  const LOWER_IS_BETTER = new Set(["query_ms", "query_p90_ms", "book_ms", "ms", "p90_ms", "errors", "analyze_ms", "search_ms", "compose_ms"]);

  function format(value, type) {
    if (value == null) return "–";
    if (type === "pct") return (value * 100).toFixed(1).replace(/\.0$/, "") + "%";
    if (type === "ms") return value >= 1000 ? (value / 1000).toFixed(1) + "초" : value + "ms";
    if (type === "num") return value.toFixed(3);
    return String(value);
  }

  // 툴팁은 표의 스크롤 영역에 잘리지 않게 화면 기준(fixed)으로 띄움. 마우스가 있는 데스크톱에서만
  const desktop = window.matchMedia("(hover: hover) and (min-width: 721px)");
  function showTip(e) {
    if (!desktop.matches) return;
    const tip = $("dvTip"), box = e.currentTarget.getBoundingClientRect();
    tip.textContent = e.currentTarget.dataset.tip;
    tip.hidden = false;
    const left = box.left + box.width / 2 - tip.offsetWidth / 2;
    tip.style.left = Math.max(8, Math.min(left, document.documentElement.clientWidth - tip.offsetWidth - 8)) + "px";
    tip.style.top = (box.top - tip.offsetHeight - 6) + "px";
  }
  function hideTip() { $("dvTip").hidden = true; }
  window.addEventListener("scroll", hideTip, { capture: true, passive: true });

  function tipHead(label, help) {
    return el("th", { class: "num" }, el("span", { class: "dv-tip-target", "data-tip": help, onmouseenter: showTip, onmouseleave: hideTip }, label));
  }

  function renderResults(results) {
    hideTip();      // 표를 다시 그리면 mouseleave가 오지 않음
    if (!results.length) {
      $("benchTable").replaceChildren(el("p", { class: "dv-empty" }, "아직 결과가 없습니다."));
      return;
    }
    const metrics = areaOf(benchRole).metrics;
    const best = {};
    metrics.filter((m) => m.key !== "dim").forEach((m) => {
      const values = results.map((r) => r.metrics[m.key]).filter((v) => v != null);
      if (values.length > 1) best[m.key] = (LOWER_IS_BETTER.has(m.key) ? Math.min : Math.max)(...values);
    });
    $("benchTable").replaceChildren(el("table", { class: "dv-table" },
      el("thead", {}, el("tr", {}, el("th", {}, "모델"), metrics.map((m) => tipHead(m.label, METRIC_HELP[m.key] || ACCURACY_HELP[benchRole])), tipHead("문항", METRIC_HELP.cases), el("th", {}, "일자"), el("th", {}))),
      el("tbody", {}, results.map((r) => el("tr", {},
        el("td", {}, modelNames(r)),
        metrics.map((m) => el("td", { class: "num" + (m.key in best && r.metrics[m.key] === best[m.key] ? " is-best" : "") }, format(r.metrics[m.key], m.format))),
        el("td", { class: "num" }, String(r.metrics.cases || "–")),
        el("td", { class: "date" }, when(r.finished_at)),
        el("td", {}, el("button", { type: "button", class: "dv-link", onclick: () => showDetails(r) }, "질문별 응답")))))));
  }

  function renderJobs(jobs) {
    $("benchJobs").replaceChildren(...jobs.map((j) => {
      const failed = j.status === "failed";
      const head = el("div", {}, el("strong", {}, j.question || j.model), " — " + j.status_label + (j.total && !failed ? " " + j.progress + "/" + j.total : "") + (failed ? (j.finished_at ? " (" + when(j.finished_at) + ") " : " ") : ""),
        failed ? el("button", { type: "button", class: "dv-link", onclick: async () => {
          try { await api("benchmark/runs/" + j.id + "/", "DELETE"); await refreshBench(); } catch (e) { notice(e.message, true); }
        } }, "기록 지우기") : null);
      const bar = failed ? el("div", { class: "dv-error" }, j.error) : el("progress", { max: String(j.total || 1), value: String(j.progress), "aria-label": j.model + " 진행률" });
      return el("div", { class: "dv-job" }, head, bar);
    }));
  }

  async function refreshBench() {
    clearTimeout(pollTimer);
    const role = benchRole;
    const data = await api("benchmark/?role=" + role);
    if (role !== benchRole) return;
    renderResults(data.results);
    renderJobs(data.jobs);
    if (asked && !data.jobs.some((j) => j.id === asked)) {      // 질문 하나 실행이 끝나면 바로 보여 줌
      const id = asked;
      asked = null;
      showDetails(await api("benchmark/runs/" + id + "/"));
    }
    if (data.jobs.some((j) => j.status !== "failed")) schedulePoll();
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(() => {
      if ($("panel-benchmark").hidden || $("benchJobs").hidden) return;     // 다른 화면으로 가면 멈추고, 돌아오면 다시 불러옴
      refreshBench().catch(schedulePoll);
    }, 3000);
  }

  // ── 질문별 응답 창 ────────────────────────────────────────
  const labelOf = (list, id) => (list.find((x) => x.id === id) || { label: id }).label;
  const formatName = (id) => labelOf(config.formats, id);
  const intentName = (id) => labelOf(config.intents, id);

  function verdict(ok) {
    return ok == null ? null : el("span", { class: "dv-badge " + (ok ? "is-ok" : "is-bad") }, ok ? "정답" : "오답");
  }

  /** 기대 결과 {키: 값} → 화면 글자 */
  function expectedLabel(expected) {
    const show = { intent: intentName, format: formatName, after: (v) => "(" + expectedLabel(v) + ")", holdout: () => "검증용" };
    const name = { format: "양식", intent: "유형", book_codes: "도서", contains: "답변", excludes: "없어야 할 말", reply: "→ 답", after: "그다음" };
    const order = ["format", "intent", "book_codes", "keywords", "contains", "excludes", "reply", "after", "holdout"];
    const entries = Object.entries(expected).sort(([a], [b]) => order.indexOf(a) - order.indexOf(b));
    if (expected.keywords) name.keywords = "키워드";
    return entries.map(([k, v]) => ("format" in expected || k === "keywords" ? name[k] + " " : "") + (show[k] ? show[k](v) : [].concat(v).join(", "))).join(" · ");
  }

  /** 노드가 낸 결과 → [이름, 값] 목록 */
  function nodeFacts(n) {
    const o = n.output;
    const facts = n.node === "analyze" ? [
      ["유형", o.intent && intentName(o.intent)], ["키워드", (o.keywords || []).join(", ")], ["분야", (o.domains || []).join(", ")],
      ["난이도", o.level || (o.level_range || []).join("~")], ["목표", o.goal], ["언급한 책", (o.mentioned_books || []).join(", ")],
      ["단계별 검색어", (o.stage_queries || []).join(" → ")], ["확신도", o.confidence],
    ] : [["양식", o.format && formatName(o.format)], ["안내", (o.notices || []).join(" ")], ["응답", o.summary]];
    if (n.node === "resolve") facts.unshift(["판정", { answer: "답", unknown: "못 정함", new_question: "새 질문" }[o.result]], ["답", (o.values || []).join(", ")],
      ["방법", { rule: "규칙", llm: "LLM", history: "앞 대화" }[o.by]], ["이어진 질문", o.question]);
    if (o.retried) facts.push(["재시도", (o.errors || []).join(" / ") || "1회"]);
    if (o.fallback) facts.push(["대체", "형식 오류로 기본 카드 사용"]);
    return facts.filter(([, v]) => v != null && v !== "");
  }

  function nodeCard(n) {
    const books = n.output.books || [];
    return el("li", { class: "dv-node" + (n.ok === false || n.error ? " is-bad" : "") },
      el("div", { class: "dv-node-head" }, el("strong", {}, (n.output.turn ? n.output.turn + "번째 대화 · " : "") + (config.nodes[n.node] || n.node)), verdict(n.ok), el("span", { class: "dv-model-sub" }, [n.model, format(n.ms, "ms")].filter(Boolean).join(" · "))),
      el("dl", {}, nodeFacts(n).flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, String(v))])),
      books.length ? el("details", {}, el("summary", {}, "도서 " + books.length + "권"),
        el("ol", {}, books.map((b) => el("li", {}, (b.title || "도서 " + b.book_list_id) + (b.score == null ? "" : " (" + b.score.toFixed(3) + ")"))))) : null,
      n.error ? el("div", { class: "dv-error" }, n.error) : null,
      n.next ? el("div", { class: "dv-node-next" }, "→ " + (config.nodes[n.next] || n.next)) : null);
  }

  /** 임베딩 문항의 순위 결과 (임베딩만 / 규칙 적용) */
  function rankingBlock(label, o) {
    return el("div", { class: "dv-ranking" },
      el("div", {}, el("strong", {}, label + " "), "정답 " + o.found + "종이 " + o.until + "위까지 · " + format(o.ratio, "pct") + " (" + o.found + "/" + o.until + ") · 그 순위의 유사도 " + o.threshold),
      el("ol", {}, o.top.map((b) => el("li", {}, (b.ok ? "✅ " : "❌ ") + b.title + " (" + b.score + ")"))),
      o.mixed.length ? el("details", {}, el("summary", {}, "정답 사이에 섞인 책 " + o.mixed_total + "종"),
        el("ul", {}, o.mixed.map((b) => el("li", {}, b.rank + "위 " + b.title + " (" + b.score + ")")))) : null);
  }

  function resultItem(r, open) {
    const head = [verdict(r.ok), " " + r.input];
    const expected = expectedLabel(r.expected);
    const body = [
      expected ? el("div", {}, "기대: " + expected) : null,
      r.output.actual ? el("div", {}, "실제: " + r.output.actual) : null,
      r.output.top ? el("ol", {}, r.output.top.map((b) => el("li", {}, (b.ok ? "✅ " : "❌ ") + b.title + " (" + b.score + ")"))) : null,
      r.output.vector ? [rankingBlock("임베딩만", r.output.vector), rankingBlock("규칙 적용", r.output.rules)] : null,
      r.output.skipped ? el("div", { class: "dv-model-sub" }, "검색 대상이 아니라 뺀 정답 도서 " + r.output.skipped + "종") : null,
      r.output.turns ? el("ol", {}, r.output.turns.map((t) => el("li", {}, t.input + " → " + formatName(t.format)))) : null,
      (r.error && !r.nodes.some((n) => n.error)) || r.output.note ? el("div", { class: "dv-error" }, r.error || r.output.note) : null,
    ];
    if (!r.nodes.length) return el("div", { class: "dv-detail" }, el("div", { class: "dv-detail-q" }, head), body);
    // 전체 흐름: 지나간 길을 먼저 보여 주고, 펼치면 노드별 응답
    return el("details", { class: "dv-detail", open: open }, el("summary", {}, el("span", { class: "dv-detail-q" }, head),
      el("span", { class: "dv-path" }, r.nodes.map((n, i) => [i ? " → " : "", el("span", { class: n.ok === false || n.error ? "is-bad" : "" }, config.nodes[n.node] || n.node)]).flat(), " · " + format(r.ms, "ms"))),
      body, el("ol", { class: "dv-nodes" }, r.nodes.map(nodeCard)));
  }

  function modelNames(run) {
    const roles = config.flow_roles.filter((r) => run.role_models[r]);
    if (!roles.length) return [el("div", { class: "dv-model-name" }, run.model), el("div", { class: "dv-model-sub" }, providerName(run.provider))];
    return roles.map((r) => el("div", {}, el("span", { class: "dv-model-sub" }, roleOf(r).label.replace(/ \(LLM\)/, "") + " "), el("span", { class: "dv-model-name" }, run.role_models[r].model)));
  }

  async function showDetails(run) {
    $("dvDialogTitle").textContent = labelOf(config.areas, run.role) + " · " + when(run.finished_at);
    $("dvDialogBody").replaceChildren(el("p", { class: "dv-empty" }, "불러오는 중…"));
    if (!$("dvDialog").open) $("dvDialog").showModal();
    try {
      const data = await api("benchmark/runs/" + run.id + "/");
      $("dvDialogBody").replaceChildren(el("div", { class: "dv-run-models" }, modelNames(data)), ...data.results.map((r) => resultItem(r, data.results.length === 1)));
    } catch (e) {
      $("dvDialogBody").replaceChildren(el("p", { class: "dv-empty" }, e.message));
    }
  }
  $("dvDialogClose").addEventListener("click", () => $("dvDialog").close());

  function renderPicks() {
    const flow = benchRole === "flow";
    $("benchModels").hidden = flow;
    $("flowModels").hidden = $("flowAsk").hidden = !flow;
    if (flow) { renderFlowPicks(); return; }
    const kind = roleOf(benchRole).kind;
    const groups = catalog.providers.filter((p) => p.kinds.includes(kind)).map((p) => {
      const models = modelsOf(p, kind);
      return [el("p", { class: "dv-pick-group" }, p.label + (p.error ? " — " + p.error : "")),
        models.map((m) => el("label", { class: "dv-pick" }, el("input", { type: "checkbox", "data-provider": p.id, value: m.id, onchange: syncStart }), m.id))];
    });
    $("benchModels").replaceChildren(...groups.flat(2));
    syncStart();
  }
  /** 전체 흐름: 역할마다 모델 하나. 처음 값은 지금 서비스가 쓰는 모델 */
  function renderFlowPicks() {
    $("flowModels").replaceChildren(...config.flow_roles.map((id) => {
      const role = roleOf(id), current = catalog.current[id];
      const select = el("select", { "data-role": id, "aria-label": role.label + " 모델" },
        catalog.providers.filter((p) => p.ready && p.kinds.includes(role.kind)).map((p) => el("optgroup", { label: p.label },
          modelsOf(p, role.kind).filter((m) => role.kind !== "embedding" || m.space === current.space)
            .map((m) => el("option", { value: JSON.stringify({ provider: p.id, model: m.id }) }, m.id)))));
      const value = JSON.stringify({ provider: current.provider, model: current.model });
      if (![...select.options].some((o) => o.value === value)) select.prepend(el("option", { value: value }, current.model));
      select.value = value;
      return el("label", { class: "dv-flow-row" }, el("span", { class: "dv-model-role" }, role.label), select);
    }));
    $("benchStart").disabled = false;
  }
  async function startFlow(question) {
    const models = {};
    $("flowModels").querySelectorAll("select").forEach((s) => { models[s.dataset.role] = JSON.parse(s.value); });
    const r = await api("benchmark/", "POST", { role: "flow", models: models, question: question });
    if (question) asked = r.ids[0];
    await refreshBench();
  }
  $("flowAsk").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = e.target.elements.question;
    busy($("flowAskStart"), "시작 중…", async () => { await startFlow(input.value); input.value = ""; });
  });

  const picked = () => [...$("benchModels").querySelectorAll("input:checked")];
  function syncStart() { $("benchStart").disabled = benchRole !== "flow" && picked().length === 0; }

  $("benchStart").addEventListener("click", async (e) => {
    await busy(e.target, "시작 중…", async () => {
      if (benchRole === "flow") { await startFlow(""); go("results"); return; }
      await api("benchmark/", "POST", { role: benchRole, models: picked().map((i) => ({ provider: i.dataset.provider, model: i.value })) });
      picked().forEach((i) => { i.checked = false; });
      go("results");
    });
    syncStart();
  });

  const OPTIONAL = " (선택)";

  // ── 정답 도서 선택 창 ─────────────────────────────────────
  let books = null;            // [{codes, title, author, difficulty, thumbnail}] (처음 열 때 한 번)
  const picker = { rows: [], onApply: null, optional: false };

  let bookFields = 0;
  /** 누르면 선택 창이 열리는 입력칸. 저장할 값은 숨은 input에 쉼표로 넣음 */
  function bookField(codes, name, optional) {
    const input = el("input", { type: "hidden", name: name });
    const id = "bookField" + (bookFields += 1);
    const field = el("button", { type: "button", class: "dv-book-field", "aria-haspopup": "dialog", "aria-labelledby": id + "Label " + id, id: id });
    function set(next) {
      codes = next;
      input.value = codes.join(", ");
      field.textContent = codes.length ? codes.join(", ") : "도서 선택";
      field.classList.toggle("is-empty", !codes.length);
    }
    set(codes);
    field.addEventListener("click", async () => {
      try { await openPicker(codes, set, optional); } catch (e) { notice(e.message, true); }
    });
    return el("div", { class: "dv-field" }, el("span", { id: id + "Label" }, "나와야 할 도서" + (optional ? OPTIONAL : "")), field, input);
  }

  async function openPicker(selected, onApply, optional) {
    if (!books) books = (await api("benchmark/books/")).books;
    const known = new Set(books.flatMap((b) => b.codes));
    // 지금은 목록에 없는 코드(비활성 도서 등)도 보여 줘서 모르는 새 빠지지 않게 함
    const missing = selected.filter((c) => !known.has(c)).map((c) => ({ codes: [c], title: "목록에 없는 도서", author: "", difficulty: "", thumbnail: "" }));
    const rows = missing.concat(books).map((b) => {
      const kept = b.codes.filter((c) => selected.includes(c));       // 같은 책의 여러 코드 중 이미 저장된 것은 그대로 둠
      const box = el("input", { type: "checkbox", checked: kept.length > 0, onchange: countPicked });
      const info = [b.codes.length > 1 ? b.codes[0] + " 외 " + (b.codes.length - 1) + "권" : b.codes[0], b.author, b.difficulty].filter(Boolean).join(" · ");
      const node = el("label", { class: "dv-book" }, box,
        b.thumbnail ? el("img", { src: b.thumbnail, alt: "", loading: "lazy" }) : el("span", { class: "dv-book-noimg" }),
        el("span", { class: "dv-book-text" }, el("span", { class: "dv-book-title" }, b.title), el("span", { class: "dv-model-sub" }, info)));
      return { box: box, node: node, codes: kept.length ? kept : [b.codes[0]], search: squash([b.title, b.author].concat(b.codes).join(" ")) };
    });
    rows.sort((a, b) => b.box.checked - a.box.checked);     // 고른 책을 맨 위에
    picker.rows = rows;
    picker.onApply = onApply;
    picker.optional = optional;
    $("bookList").replaceChildren(...rows.map((r) => r.node), el("p", { class: "dv-empty", id: "bookNone" }, "검색 결과가 없습니다."));
    $("bookSearch").value = "";
    filterBooks();
    countPicked();
    $("bookPicker").showModal();
    $("bookList").scrollTop = 0;
  }
  const squash = (s) => s.toLowerCase().replace(/\s+/g, "");
  function filterBooks() {
    const q = squash($("bookSearch").value);
    let shown = 0;
    picker.rows.forEach((r) => { r.node.hidden = !r.search.includes(q); if (!r.node.hidden) shown += 1; });
    $("bookNone").hidden = shown > 0;
  }
  function countPicked() {
    const n = picker.rows.filter((r) => r.box.checked).length;
    $("bookCount").textContent = n + "권 선택";
    $("bookApply").disabled = n === 0 && !picker.optional;
  }
  $("bookSearch").addEventListener("input", filterBooks);
  $("bookCancel").addEventListener("click", () => $("bookPicker").close());
  $("bookPicker").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });     // 바깥 배경
  $("bookApply").addEventListener("click", () => {
    picker.onApply(picker.rows.filter((r) => r.box.checked).flatMap((r) => r.codes));
    $("bookPicker").close();
  });

  // ── 문항 ──────────────────────────────────────────────────
  function selectField(name, options, value, blank) {
    const s = el("select", { name: name, required: blank === undefined }, el("option", { value: "" }, blank || "선택하세요"), options.map((o) => el("option", { value: o.id }, o.label)));
    s.value = value || "";
    return s;
  }
  const wordsField = (label, name, value) => el("label", {}, label + OPTIONAL, el("input", { name: name, value: (value || []).join(", ") }));

  const TURNS_MAX = 3;
  /** 응답 하나의 기대값. 되묻기면 이어서 보낼 답과 그 응답의 기대값을 안에 이어 적음 */
  function turnFields(value, turn) {
    const box = el("div", { class: "dv-turn" });
    const format = selectField("format", config.formats, value.format);
    const next = el("div", { class: "dv-turn-next" });
    box.append(
      el("label", {}, "나와야 할 응답 양식", format),
      el("label", {}, "나와야 할 질문 유형" + OPTIONAL, selectField("intent", config.intents, value.intent, "채점 안 함")),
      bookField(value.book_codes || [], "book_codes", true),
      wordsField("응답에 모두 들어 있어야 할 말", "contains", value.contains),
      wordsField("응답에 없어야 할 말", "excludes", value.excludes),
      next);
    function sync() {
      const show = format.value === "clarify" && turn < TURNS_MAX;
      if (!show) { next.replaceChildren(); return; }
      if (next.children.length) return;
      const reply = el("input", { name: "reply", value: value.reply || "", placeholder: "파이썬이요" });
      const after = el("div");
      const syncAfter = () => {
        if (!reply.value.trim()) after.replaceChildren();
        else if (!after.children.length) after.append(turnFields(value.after || {}, turn + 1));
      };
      reply.addEventListener("input", syncAfter);
      next.append(el("label", {}, "되묻기에 보낼 답" + OPTIONAL, reply), after);
      syncAfter();
    }
    format.addEventListener("change", sync);
    sync();
    return box;
  }
  function readTurn(box) {
    const own = (name) => [...box.querySelectorAll("[name=" + name + "]")].find((f) => f.closest(".dv-turn") === box);
    const out = {};
    ["format", "intent", "book_codes", "contains", "excludes", "reply"].forEach((k) => { const f = own(k); if (f) out[k] = f.value; });
    const after = box.querySelector(".dv-turn");
    if (out.reply && after) out.after = readTurn(after);
    return out;
  }
  function readExpected(fields) {
    if (benchRole === "flow") return readTurn($("caseExpected").querySelector(".dv-turn"));
    if (benchRole === "embedding") return { book_codes: fields.expected.value, keywords: fields.keywords.value, holdout: fields.holdout.checked };
    return fields.expected.value;
  }

  function expectedField(value) {
    if (benchRole === "flow") return turnFields(value || {}, 1);
    const text = Array.isArray(value) ? value.join(", ") : value || "";
    const select = (options) => selectField("expected", options, text);
    if (benchRole === "embedding") {
      const v = value || {};
      return [bookField(v.book_codes || [], "expected"), wordsField("규칙에 쓸 키워드", "keywords", v.keywords),
        el("label", { class: "dv-check" }, el("input", { type: "checkbox", name: "holdout", checked: Boolean(v.holdout) }), "검증용 (규칙을 고치는 동안 결과를 보지 않음)")];
    }
    if (benchRole === "answer") return el("label", {}, "응답에 모두 들어 있어야 할 말", el("input", { name: "expected", value: text, placeholder: "정보처리기사, 기출", required: true }));
    if (benchRole === "analyzer") return el("label", {}, "나와야 할 질문 유형", select(config.intents));
    return el("label", {}, "나와야 할 난이도", select(config.difficulties.map((d) => ({ id: d, label: d }))));
  }

  function editCase(c) {
    editing = c;
    $("caseForm").elements.input.value = c ? c.input : "";
    $("caseForm").elements.input.placeholder = benchRole === "classifier" ? "도서 제목\n도서 소개" : "";
    $("caseExpected").replaceChildren(...[expectedField(c && c.expected)].flat());
    $("caseTitle").textContent = c ? "문항 수정" : "문항 추가";
    $("caseNotice").hidden = true;
    $("caseDialog").showModal();
  }

  function expectedText(c) {
    if (benchRole === "flow" || benchRole === "embedding") return expectedLabel(c.expected);
    if (benchRole === "analyzer") return intentName(c.expected);
    return Array.isArray(c.expected) ? c.expected.join(", ") : c.expected;
  }

  async function loadCases() {
    const role = benchRole;
    const cases = (await api("benchmark/cases/?role=" + role)).cases;
    if (role !== benchRole) return;
    const active = cases.filter((c) => c.is_active).length;
    $("caseCount").textContent = "사용 " + active + " / 전체 " + cases.length;
    if (!cases.length) { $("caseTable").replaceChildren(); return; }
    const act = (path, method, body) => async () => {
      try { await api(path, method, body); await loadCases(); } catch (e) { notice(e.message, true); }
    };
    $("caseTable").replaceChildren(el("table", { class: "dv-table" },
      el("thead", {}, el("tr", {}, ["사용", "입력", "기대 결과", ""].map((h) => el("th", {}, h)))),
      el("tbody", {}, cases.map((c) => el("tr", { class: c.is_active ? "" : "is-off" },
        el("td", {}, el("input", { type: "checkbox", checked: c.is_active, "aria-label": "이 문항 사용", onchange: act("benchmark/cases/" + c.id + "/", "PATCH", { is_active: !c.is_active }) })),
        el("td", { class: "dv-input-cell" }, c.input),
        el("td", {}, expectedText(c)),
        el("td", { class: "date" }, el("button", { type: "button", class: "dv-link", onclick: () => editCase(c) }, "수정"),
          el("button", { type: "button", class: "dv-link", onclick: act("benchmark/cases/" + c.id + "/", "DELETE") }, "삭제")))))));
  }

  $("caseAdd").addEventListener("click", () => editCase(null));
  $("caseCancel").addEventListener("click", () => $("caseDialog").close());
  $("caseForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const form = e.target;
    const body = { role: benchRole, input: form.elements.input.value, expected: readExpected(form.elements) };
    busy($("caseSubmit"), "저장 중…", async () => {
      await api(editing ? "benchmark/cases/" + editing.id + "/" : "benchmark/cases/", editing ? "PATCH" : "POST", body);
      $("caseDialog").close();
      await loadCases();
    });
  });

  let benchView = "results", picksFor = null;
  const go = (view) => { location.hash = "benchmark/" + view + "/" + benchRole; };

  async function showBenchmark(view, area) {
    benchView = BENCH_VIEWS[view] ? view : "results";
    if (config.bench_areas.includes(area)) benchRole = area;
    const link = (v, a) => "#benchmark/" + v + "/" + a;
    $("benchRoles").hidden = benchView === "history";       // 기록은 분야를 표 위에서 고름
    $("benchRoles").replaceChildren(...config.bench_areas.map((id) => el("a", { class: "dv-chip", href: link(benchView, id), "aria-current": id === benchRole ? "true" : null }, areaOf(id).label)));
    $("benchViews").querySelectorAll("a").forEach((a) => {
      a.href = link(a.dataset.view, benchRole);
      if (a.dataset.view === benchView) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
    });
    Object.keys(BENCH_VIEWS).forEach((v) => { $("view-" + v).hidden = v !== benchView; });
    $("benchJobs").hidden = !["results", "run"].includes(benchView);
    await BENCH_VIEWS[benchView]();
  }

  async function showRun() {
    const draw = async () => {
      if (picksFor === benchRole) return;        // 고른 모델을 그대로 둠
      try { await loadCatalog(); renderPicks(); picksFor = benchRole; } catch (e) { $("benchModels").replaceChildren(el("p", { class: "dv-empty" }, e.message)); }
    };
    await Promise.all([refreshBench(), draw()]);
  }

  // ── 벤치마크 기록 ─────────────────────────────────────────
  let historyPage = 1;
  $("historyArea").append(el("option", { value: "" }, "전체 분야"), ...config.areas.map((a) => el("option", { value: a.id }, a.label)));

  function historyRow(r) {
    const metrics = areaOf(r.role).metrics.filter((m) => r.metrics[m.key] != null);
    return el("tr", {},
      el("td", {}, labelOf(config.areas, r.role)),
      el("td", {}, modelNames(r), r.question ? el("div", { class: "dv-model-sub" }, "질문: " + r.question) : null),
      el("td", { class: "date" }, when(r.finished_at)),
      el("td", {}, el("div", { class: "dv-metrics" }, metrics.map((m) => el("span", { class: "dv-tip-target", "data-tip": METRIC_HELP[m.key] || ACCURACY_HELP[r.role], onmouseenter: showTip, onmouseleave: hideTip },
        m.label + " ", el("b", {}, format(r.metrics[m.key], m.format)))), el("span", {}, "문항 ", el("b", {}, String(r.metrics.cases || "–"))))),
      el("td", { class: "date" }, el("button", { type: "button", class: "dv-link", onclick: () => showDetails(r) }, "질문별 응답")));
  }

  let historyCall = 0;
  async function showHistory() {
    const call = ++historyCall;
    const query = new URLSearchParams({ role: $("historyArea").value, q: $("historyModel").value.trim(), page: historyPage });
    const data = await api("benchmark/history/?" + query);
    if (call !== historyCall) return;       // 늦게 온 이전 검색 결과는 버림
    hideTip();
    $("historyTable").replaceChildren(data.runs.length ? el("table", { class: "dv-table" },
      el("thead", {}, el("tr", {}, ["분야", "모델", "일자", "평가지표", ""].map((h) => el("th", {}, h)))),
      el("tbody", {}, data.runs.map(historyRow))) : el("p", { class: "dv-empty" }, "기록이 없습니다."));
    const page = (n) => () => { historyPage = n; run(showHistory); };
    $("historyPages").replaceChildren(...(historyPage > 1 || data.has_next ? [
      el("button", { type: "button", class: "dv-btn dv-btn--ghost", disabled: historyPage === 1, onclick: page(historyPage - 1) }, "이전"),
      el("span", { class: "dv-count" }, historyPage + "쪽"),
      el("button", { type: "button", class: "dv-btn dv-btn--ghost", disabled: !data.has_next, onclick: page(historyPage + 1) }, "다음")] : []));
  }
  let historyTimer = null;
  function filterHistory() { historyPage = 1; run(showHistory); }
  $("historyArea").addEventListener("change", filterHistory);
  $("historyModel").addEventListener("input", () => { clearTimeout(historyTimer); historyTimer = setTimeout(filterHistory, 250); });

  // ── 화면 (주소의 #manage, #benchmark/<화면>/<분야>) ────────
  const BENCH_VIEWS = { results: refreshBench, run: showRun, cases: loadCases, history: showHistory };
  const OLD = { status: "manage", history: "benchmark/history" };       // 예전 탭 주소
  function run(fn) { notice(""); fn().catch((e) => notice(e.message, true)); }
  function route() {
    const hash = location.hash.slice(1);
    const [name, view, area] = (OLD[hash] || hash).split("/");
    const tab = name === "benchmark" ? name : "manage";
    root.querySelectorAll(".dv-nav a").forEach((a) => {
      if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
    $("panel-manage").hidden = tab !== "manage";
    $("panel-benchmark").hidden = tab !== "benchmark";
    run(tab === "manage" ? showManage : () => showBenchmark(view, area));
  }
  window.addEventListener("hashchange", route);
  route();
})();
