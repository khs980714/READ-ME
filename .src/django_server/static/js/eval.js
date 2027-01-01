/* 모델 평가 — 공통 상태 · 저장 · 화면 전환 · 모델 선택 · 실행 (templates/devtools/eval.html, API: devtools/eval_views.py)
 *
 * 화면은 주소의 #으로 바뀜: #answers #books/<id> #analysis #analysis/<id> #embedding #embedding/<id>
 * 각 화면은 Eval.views[이름] = { show(id, view), leave?() }로 등록함 (eval_answers.js, eval_books.js, eval_analysis.js, eval_embedding.js). show가 Promise를 주면 다 그린 뒤 스크롤을 맞춤.
 */
window.Eval = (function () {
  "use strict";

  const { el } = DevTools;
  const $ = (id) => document.getElementById(id);
  const root = $("eval");
  const config = JSON.parse($("eval-config").textContent);
  const FIELDS = Object.fromEntries(config.fields.map((f) => [f.id, f]));
  const request = DevTools.makeApi(root);
  const views = {};
  const store = { cases: [], books: new Map(), settings: { columns: [], rules: {} }, jobs: [], catalog: null };

  // 새로고침해도 이어지는 화면 상태 (이 탭에서만)
  const UI_KEY = "readme.eval.ui";
  const ui = Object.assign({ scrolls: {}, filter: null, more: {}, statsOpen: true, draft: null, bookView: "image", onlyMiss: false, model: "all", by: "vector" }, load(sessionStorage, UI_KEY));
  function load(storage, key) { try { return JSON.parse(storage.getItem(key)) || {}; } catch (e) { return {}; } }
  function keep(storage, key, value) { try { storage.setItem(key, JSON.stringify(value)); } catch (e) { /* 저장 공간을 쓸 수 없음 */ } }

  // ── 알림 ──────────────────────────────────────────────────
  const LOGIN = { label: "로그인", href: root.dataset.login };
  /** 오류. actions = {label, run} 또는 {label, href} */
  function notice(text, ...actions) {
    const box = $("evNotice");
    box.hidden = !text;
    box.replaceChildren(...(text ? [el("span", {}, text),
      ...actions.map((a) => a.href ? el("a", { href: a.href, target: "_blank", rel: "noopener" }, a.label) : el("button", { type: "button", onclick: a.run }, a.label)),
      el("button", { type: "button", onclick: () => notice("") }, "닫기")] : []));
  }
  let idleText = "";
  /** 탭 오른쪽 상태 칸. undo가 있으면 되돌리기 버튼을 함께 보여 줌 */
  function status(text, undo) {
    $("evStatus").replaceChildren(...[el("span", {}, text || idleText), undo && el("button", { type: "button", class: "ev-link", onclick: async () => {
      status("");
      try { await undo(); } catch (e) { fail(e); }
    } }, "되돌리기")].filter(Boolean));
  }
  function setIdle(text) {
    const showing = $("evStatus").textContent;
    const idle = showing === idleText;
    idleText = text;
    if (idle) status("");
  }
  const messageOf = (e) => (e.status === 403 ? "관리자 로그인이 풀렸습니다. 다시 로그인하세요." : e.message);
  function fail(e) { notice(messageOf(e), ...(e.status === 403 ? [LOGIN] : [])); }

  // ── 값 ────────────────────────────────────────────────────
  const caseOf = (id) => store.cases.find((c) => String(c.id) === String(id));
  const labelOf = (field, value) => ((FIELDS[field].options || []).find((o) => o.id === value) || { label: value }).label;
  const altsText = (field, alts, joint) => alts.map((v) => labelOf(field, v)).join(joint || " / ");
  /** "Colab / 코랩, 머신러닝" → [["Colab", "코랩"], ["머신러닝"]]. 앞뒤에 공백이 있는 /만 같은 말 */
  const splitValues = (text) => text.split(",").map((part) => part.trim().split(/\s+\/\s+/).map((w) => w.trim()).filter(Boolean)).filter((a) => a.length);
  /** 정답 도서를 종 단위로 묶음 [{key, codes, book}]. 도서가 지워졌으면 book이 없고 key가 도서 코드 */
  function booksOf(c) {
    const out = new Map();
    c.books.forEach(([id, code]) => {
      const key = id == null ? code : id;
      if (!out.has(key)) out.set(key, { key: key, codes: [], book: store.books.get(key) });
      out.get(key).codes.push(code);
    });
    return [...out.values()];
  }

  // ── 질문 저장: 한 질문의 요청은 차례대로 하나씩, 기다리는 동안 바뀐 값은 합쳐서 보냄 ──
  const savers = new Map();     // case id → {saved, pending, busy, done: [콜백]}
  const savedListeners = [];
  const copy = (c) => JSON.parse(JSON.stringify(c));
  function saverOf(c) {
    if (!savers.has(c.id)) savers.set(c.id, { saved: copy(c), pending: null, busy: false, waiters: [] });
    return savers.get(c.id);
  }
  const mergePatch = (a, b) => ({ ...a, ...b, ...((a && a.answers) || (b && b.answers) ? { answers: { ...((a || {}).answers), ...((b || {}).answers) } } : {}) });

  /** 화면 값을 먼저 바꾸고 저장. patch: {input?, answers?: {항목: 정답}, books?: [[id, 코드]]} */
  function save(c, patch) {
    const s = saverOf(c);
    if (patch.input != null) c.input = patch.input;
    if (patch.books) c.books = patch.books;
    if (patch.answers) c.answers = { ...c.answers, ...patch.answers };
    s.pending = mergePatch(s.pending, patch);
    return new Promise((resolve) => { s.waiters.push(resolve); pump(c, s); });
  }
  async function pump(c, s) {
    if (s.busy || !s.pending) return;
    s.busy = true;
    const patch = s.pending, waiters = s.waiters;
    s.pending = null;
    s.waiters = [];
    let ok = true;
    try {
      const body = { ...patch };
      if (body.books) { body.book_codes = body.books.map((b) => b[1]); delete body.books; }
      const data = await request("eval/cases/" + c.id + "/", "PATCH", body);
      s.saved = data;
      notice("");
    } catch (e) {
      ok = false;
      if (e.status === 403 || !e.status) {        // 로그인이 풀렸거나 연결이 끊김: 입력을 지우지 않고 다시 보낼 수 있게 둠
        s.pending = mergePatch(patch, s.pending);
        s.busy = false;
        notice(messageOf(e) + " 저장하지 못한 내용은 화면에 남아 있습니다.", ...(e.status === 403 ? [LOGIN] : []),
          { label: "다시 저장", run: () => store.cases.forEach((x) => savers.has(x.id) && pump(x, savers.get(x.id))) });
        waiters.forEach((f) => f(false));
        return;
      }
      fail(e);
    }
    // 서버 값으로 맞춤 (저장 실패면 되돌림). 그 사이 다시 바뀐 값은 그대로 둠
    const later = s.pending || {};
    if (!("input" in later)) c.input = s.saved.input;
    if (!("books" in later)) c.books = s.saved.books.slice();
    c.answers = { ...s.saved.answers, ...(later.answers || {}) };
    s.busy = false;
    savedListeners.forEach((f) => f(c, patch, ok));
    waiters.forEach((f) => f(ok));
    pump(c, s);
  }
  const unsaved = () => [...savers.values()].some((s) => s.busy || s.pending);
  window.addEventListener("beforeunload", (e) => { if (unsaved() || Object.values(views).some((v) => v.dirty && v.dirty())) e.preventDefault(); });

  // ── 화면 전환 ─────────────────────────────────────────────
  history.scrollRestoration = "manual";
  let current = null;       // {name, id, hash}
  function parse() {
    const [name, id] = location.hash.slice(1).split("/");
    return views[name] ? { name: name, id: id, hash: "#" + name + (id ? "/" + id : "") } : { name: "answers", hash: "#answers" };
  }
  function route() {
    const next = parse();
    if (current) {
      if (current.hash === next.hash) return;
      const view = views[current.name];
      if (view.dirty && view.dirty() && !confirm("바꾼 내용을 저장하지 않고 나갈까요?")) {
        history.pushState(null, "", current.hash);        // 뒤로 가기를 취소
        return;
      }
      ui.scrolls[current.hash] = window.scrollY;
      if (view.leave) view.leave();
      status("");
    }
    const from = current;
    current = next;
    show(from);
  }
  function show(from) {
    const { name, id, hash } = current;
    const books = name === "books";
    closePicker();
    document.body.classList.toggle("is-books", books);
    $("evMain").hidden = books;
    $("evTabs").querySelectorAll("a").forEach((a) => a.dataset.tab === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
    const box = el("div");
    $("evView").replaceChildren(box);
    const drawn = views[name].show(id, box, from);
    const place = () => window.scrollTo({ top: id ? 0 : ui.scrolls[hash] || 0, behavior: "instant" });
    place();
    const y = window.scrollY;
    if (drawn && !id) drawn.then(() => { if (box.isConnected && window.scrollY === y) place(); });      // 그 사이 직접 움직였으면 그대로 둠
  }
  /** 지금 화면을 다시 그림 (스크롤 유지) */
  function redraw() {
    const y = window.scrollY;
    show(null);
    window.scrollTo({ top: y, behavior: "instant" });
  }
  window.addEventListener("hashchange", route);
  window.addEventListener("pagehide", () => {
    if (current) ui.scrolls[current.hash] = window.scrollY;
    keep(sessionStorage, UI_KEY, ui);
  });

  // ── 모델 선택 ─────────────────────────────────────────────
  const KINDS = [{ id: "analyzers", kind: "llm", label: "질문 분석 모델" }, { id: "embeddings", kind: "embedding", label: "임베딩 모델" }];
  const PICK_KEY = "readme.eval.models";
  const picked = Object.assign({ analyzers: [], embeddings: [], reps: 1 }, load(localStorage, PICK_KEY));      // 모델은 [공급자, 모델]
  const same = (a) => (b) => a[0] === b[0] && a[1] === b[1];
  const modelsOf = (p, kind) => (kind === "embedding" ? p.embedding.map((m) => m.id) : p.llm);
  const providersOf = (kind) => (store.catalog ? store.catalog.providers.filter((p) => p.kinds.includes(kind)) : []);
  /** 지금 쓸 수 있는 모델만. 공급자가 잠시 안 되는 것이면 기억은 남겨 둠 */
  const chosen = (k) => picked[k.id].filter(([p, m]) => providersOf(k.kind).some((x) => x.ready && x.id === p && modelsOf(x, k.kind).includes(m)));
  function keepPicked() { keep(localStorage, PICK_KEY, picked); drawControls(); }

  const chevron = () => svg("0 0 12 12", 12, "M2.5 4.5L6 8l3.5-3.5", 1.8);
  function svg(box, size, path, width) {
    const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg"), p = document.createElementNS(ns, "path");
    Object.entries({ viewBox: box, width: size, height: size, fill: "none", stroke: "currentColor", "stroke-width": width, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })
      .forEach(([k, v]) => s.setAttribute(k, v));
    p.setAttribute("d", path);
    s.append(p);
    return s;
  }

  const active = () => store.jobs.filter((j) => j.status === "queued" || j.status === "running");
  function drawControls() {
    KINDS.forEach((k) => { $("evCount-" + k.id).textContent = chosen(k).length; });
    const busy = active().length > 0;
    $("evRun").disabled = busy || !store.cases.length || !KINDS.some((k) => chosen(k).length);
    $("evRun").textContent = busy ? "평가하는 중" : "평가 실행";
  }

  let picker = null;      // {box, button}
  function closePicker(focus) {
    if (!picker) return;
    const { box, button } = picker;
    picker = null;
    box.remove();
    button.setAttribute("aria-expanded", "false");
    if (focus) button.focus();
  }
  function openPicker(k, button) {
    const again = picker && picker.button === button;
    closePicker();
    if (again) return;
    let provider = "";
    const search = el("input", { type: "search", class: "ev-input", placeholder: "모델 검색", "aria-label": "모델 검색", autocomplete: "off", oninput: draw });
    const side = el("div", { class: "ev-pick-side", role: "group", "aria-label": "공급자" });
    const list = el("div", { class: "ev-pick-list" });
    const count = el("strong", { role: "status" });
    const has = (p, m) => picked[k.id].some(same([p, m]));
    const put = (pairs, on) => {
      picked[k.id] = picked[k.id].filter((x) => !pairs.some(same(x))).concat(on ? pairs : []);
      keepPicked();
      draw();
    };
    function draw() {
      const all = providersOf(k.kind);
      const words = search.value.trim().toLowerCase().replace(/\s+/g, "");
      const nav = (id, name, ps) => {
        const pairs = ps.filter((p) => p.ready).flatMap((p) => modelsOf(p, k.kind).map((m) => [p.id, m]));
        return el("button", { type: "button", "aria-pressed": String(provider === id), onclick: () => { provider = id; draw(); side.querySelector("[aria-pressed=true]").focus(); } },
          el("span", {}, name), el("span", { class: "ev-num" }, pairs.filter(([p, m]) => has(p, m)).length + "/" + pairs.length));
      };
      side.replaceChildren(nav("", "전체", all), ...all.map((p) => nav(p.id, p.label, [p])));
      const top = list.scrollTop;
      const groups = all.filter((p) => !provider || p.id === provider).map((p) => {
        const ms = modelsOf(p, k.kind).filter((m) => (p.label + m).toLowerCase().replace(/\s+/g, "").includes(words));
        if (p.ready && !ms.length) return null;
        const pairs = ms.map((m) => [p.id, m]);
        const full = pairs.every(([a, m]) => has(a, m));
        return el("div", { role: "group", "aria-label": p.label },
          el("div", { class: "ev-pick-head" }, el("strong", {}, p.label), p.ready ? el("button", { type: "button", class: "ev-link", "data-key": "all " + p.id, onclick: () => put(pairs, !full) }, full ? "전체 해제" : "전체 선택") : null),
          p.ready ? null : el("p", { class: "ev-pick-off" }, p.error || "사용할 수 없습니다."),
          ms.map((m) => el("label", { class: "ev-pick-item" }, el("input", { type: "checkbox", "data-key": p.id + " " + m, disabled: !p.ready, checked: p.ready && has(p.id, m), onchange: (e) => put([[p.id, m]], e.target.checked) }), el("span", {}, m))));
      }).filter(Boolean);
      const focus = list.contains(document.activeElement) && document.activeElement.dataset.key;
      list.replaceChildren(...(groups.length ? groups : [el("p", { class: "ev-empty" }, store.catalog ? "검색 결과 없음" : store.catalogError || "불러오는 중…")]));
      list.scrollTop = top;
      if (focus) { const next = [...list.querySelectorAll("[data-key]")].find((n) => n.dataset.key === focus); if (next) next.focus({ preventScroll: true }); }
      count.textContent = chosen(k).length + "개 선택";
    }
    const box = el("div", { class: "ev-pick", role: "dialog", "aria-label": k.label },
      el("div", { class: "ev-pick-top" }, el("strong", {}, k.label), search),
      el("div", { class: "ev-pick-body" }, side, list),
      el("div", { class: "ev-pick-foot" }, count, el("div", { class: "ev-row" },
        el("button", { type: "button", class: "ev-btn", onclick: () => { picked[k.id] = []; keepPicked(); draw(); } }, "선택 해제"),
        el("button", { type: "button", class: "ev-btn ev-btn--main", onclick: () => closePicker(true) }, "완료"))));
    picker = { box: box, button: button, draw: draw };
    button.setAttribute("aria-expanded", "true");
    $("evModels").append(box);
    draw();
    search.focus();
  }
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && picker && !e.isComposing) { e.preventDefault(); closePicker(true); } });
  document.addEventListener("pointerdown", (e) => { if (picker && !picker.box.contains(e.target) && !picker.button.contains(e.target)) closePicker(!e.target.closest("button, a, input, select, textarea")); });

  $("evModels").append(...KINDS.map((k) => {
    const button = el("button", { type: "button", class: "ev-btn", "aria-haspopup": "dialog", "aria-expanded": "false", onclick: () => openPicker(k, button) },
      k.label, el("span", { class: "ev-count", id: "evCount-" + k.id }, "0"), chevron());
    return button;
  }));
  $("evReps").value = String(picked.reps);
  if (!$("evReps").value) $("evReps").value = "1";
  $("evReps").addEventListener("change", () => { picked.reps = Number($("evReps").value); keepPicked(); });

  // ── 실행 ──────────────────────────────────────────────────
  const finished = [];        // 평가가 하나 끝날 때마다 부를 함수
  const watched = new Set();  // 이 화면에서 도는 것을 본 평가 (실패 이유를 보여 줄 대상)
  let timer = null;
  function duration(sec) { return sec < 90 ? sec + "초" : sec < 5400 ? Math.round(sec / 60) + "분" : (sec / 3600).toFixed(1) + "시간"; }

  async function start(confirmed) {
    const target = ([p, m]) => ({ provider: p, model: m });
    $("evRun").disabled = true;
    notice("");
    try {
      await settle();
      await request("eval/runs/", "POST", { analyzers: chosen(KINDS[0]).map(target), embeddings: chosen(KINDS[1]).map(target), reps: Number($("evReps").value), ...(confirmed ? { confirmed: true } : {}) });
      await poll();
    } catch (e) {
      const ask = e.data && e.data.confirm;
      if (!ask) fail(e);
      else if (confirm("모델을 " + ask.calls.toLocaleString() + "번 호출합니다. 약 " + duration(ask.seconds) + " 걸립니다. 실행할까요?")) return start(true);
    }
    drawControls();
  }
  $("evRun").addEventListener("click", () => start(false));

  async function poll() {
    clearTimeout(timer);
    const before = active();
    try { store.jobs = (await request("eval/?jobs=1")).jobs; } catch (e) { if (e.status === 403) { fail(e); return; } }
    drawJobs();
    const now = new Set(active().map((j) => j.id));
    if (before.some((j) => !now.has(j.id))) finished.forEach((f) => f());
    schedule();
  }
  function schedule() {
    clearTimeout(timer);
    if (active().length && !document.hidden) timer = setTimeout(poll, 3000);
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) clearTimeout(timer); else if (active().length) poll(); });

  /** 결과 화면을 불러와 그림. 전에 받은 것이 있으면 먼저 보여 주고 새 값으로 바꿈. 늦게 온 응답은 버림 */
  const cache = new Map();
  function live(box, draw) {
    let seq = 0;
    const run = async (path) => {
      const mine = ++seq;
      if (cache.has(path)) draw(cache.get(path));
      else if (!box.childElementCount) box.replaceChildren(el("p", { class: "ev-empty" }, "불러오는 중…"));
      let data;
      try { data = await request(path); } catch (e) { if (mine === seq && box.isConnected) { if (!cache.has(path)) box.replaceChildren(el("p", { class: "ev-empty" }, e.status === 404 ? e.message : "불러오지 못했습니다.")); fail(e); } return; }
      cache.set(path, data);
      if (mine === seq && box.isConnected) draw(data);
    };
    return run;
  }
  function refreshView() { const view = current && views[current.name]; if (view && view.refresh) view.refresh(); }
  finished.push(refreshView);
  /** 저장이 끝나기를 기다림 (점수는 서버가 저장된 정답으로 계산하므로) */
  const settle = () => Promise.all([...savers.values()].filter((s) => s.busy || s.pending).map((s) => new Promise((r) => s.waiters.push(r))));
  /** 목록 화면에서 본 순서의 이전·다음 질문 (없으면 null) */
  function beside(order, id, step) {
    const at = order.indexOf(Number(id));
    return at < 0 || order.length < 2 ? null : order[(at + step + order.length) % order.length];
  }

  const jobName = (j) => DevTools.providerName(j.provider) + " " + j.model;
  async function act(jobs, path) {
    notice("");
    try { for (const j of jobs) await request("eval/runs/" + j.id + "/" + path + "/", "POST"); } catch (e) { fail(e); }
    await poll();
  }
  function drawJobs() {
    const now = active();
    now.forEach((j) => watched.add(j.id));
    const lines = [];
    const button = (label, jobs, path) => el("button", { type: "button", class: "ev-link", onclick: (e) => { e.target.disabled = true; act(jobs, path); } }, label);
    if (now.length) {
      const run = now.find((j) => j.status === "running") || now[0];
      lines.push(el("div", {}, el("span", {}, jobName(run) + " " + run.progress + "/" + (run.total || "?") + (now.length > 1 ? " 외 " + (now.length - 1) + "개 대기" : "")), button("중지", now.slice().reverse(), "stop")));
    } else {
      const stopped = store.jobs.filter((j) => j.can_resume);
      const dead = store.jobs.filter((j) => !j.can_resume && j.status === "failed" && watched.has(j.id));
      dead.forEach((j) => lines.push(el("div", { class: "is-error" }, el("span", {}, jobName(j) + ": " + (j.error || "실패")))));
      if (stopped.length) {
        const first = stopped[0];
        lines.push(el("div", {}, el("span", { title: stopped.map((j) => jobName(j) + ": " + j.error).join("\n") },
          jobName(first) + " " + first.progress + "/" + (first.total || "?") + (stopped.length > 1 ? " 외 " + (stopped.length - 1) + "개" : "") + " 멈춤"), button("이어서 실행", stopped, "resume")));
      }
    }
    $("evJobs").replaceChildren(...lines);
    drawControls();
  }

  // ── 시작 ──────────────────────────────────────────────────
  async function loadCatalog() {
    try {
      store.catalog = await request("catalog/");
      KINDS.forEach((k) => { picked[k.id] = picked[k.id].filter(([p, m]) => { const x = providersOf(k.kind).find((y) => y.id === p); return x && (!x.ready || modelsOf(x, k.kind).includes(m)); }); });
      keepPicked();
    } catch (e) { store.catalogError = e.message; }
    if (picker) picker.draw();
    refreshView();      // "이전 프롬프트" 표시는 목록의 프롬프트 버전이 있어야 함
  }
  async function boot() {
    loadCatalog();
    try {
      const [data, books] = await Promise.all([request("eval/"), request("eval/books/")]);
      books.books.concat(data.hidden_books).forEach((b) => store.books.set(b.id, b));
      store.searchable = new Set(books.books.map((b) => b.id));
      store.cases = data.cases;
      store.settings = data.settings;
      store.jobs = data.jobs;
    } catch (e) {
      $("evView").replaceChildren(el("p", { class: "ev-empty" }, "불러오지 못했습니다."));
      fail(e);
      return;
    }
    drawCount();
    drawJobs();
    schedule();
    route();
  }
  function drawCount() { $("evCount").textContent = store.cases.length; drawControls(); }
  document.addEventListener("DOMContentLoaded", boot);

  return { el, $, svg, config, FIELDS, store, ui, views, request, notice, status, setIdle, fail, caseOf, labelOf, altsText, splitValues, booksOf, save, savers,
    onSaved: (f) => savedListeners.push(f), live, settle, beside, redraw, drawCount, currentView: () => current };
})();
