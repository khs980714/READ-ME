/* 모델 평가 — 정답표: 통계, 채점할 항목, 질문·정답 편집, 붙여넣기 */
(function () {
  "use strict";

  const { el, svg, FIELDS, store, ui, request, notice, status, fail, labelOf, altsText, splitValues, booksOf, save } = Eval;
  const PAGE = 10;
  const pend = {};            // 아직 넣지 않은 글자 (질문 id + 항목)
  let editing = null;         // 고치는 중인 질문 id
  let rows = new Map();       // 질문 id → tr
  let body, statsBox, filterBox, moreBox, chipsBox;

  const draft = () => (ui.draft = ui.draft || { input: "", answers: {}, books: [] });
  const columns = () => store.settings.columns;
  const matches = (c, f) => (c.answers[f.field] || []).some((alts) => alts.includes(f.value));
  const shownCases = () => (ui.filter ? store.cases.filter((c) => matches(c, ui.filter)) : store.cases);

  // ── 통계 ──────────────────────────────────────────────────
  function drawStats() {
    const cases = store.cases, cols = columns();
    const count = (field, value) => cases.filter((c) => matches(c, { field: field, value: value })).length;
    const groups = ["intent", "domains", "level"].map((f) => ({ f: f, rows: FIELDS[f].options.map((o) => ({ ...o, n: count(f, o.id) })) }));
    const top = Math.max(1, ...groups.flatMap((g) => g.rows.map((r) => r.n)));
    const total = cases.reduce((n, c) => n + cols.reduce((k, f) => k + (c.answers[f] || []).length, 0), 0);
    const used = new Set(cases.flatMap((c) => booksOf(c).map((b) => b.key)));
    const facts = [
      ["분석 정답 있는 질문", cases.filter((c) => cols.some((f) => (c.answers[f] || []).length)).length + "개"],
      ["도서 정답 있는 질문", cases.filter((c) => c.books.length).length + "개"],
      ["질문당 평균 정답", (cases.length ? (total / cases.length).toFixed(1) : 0) + "개"],
      ["정답에 쓰인 도서", used.size + " / " + store.searchable.size + "종"],
    ];
    const pick = (field, value) => { ui.filter = ui.filter && ui.filter.field === field && ui.filter.value === value ? null : { field: field, value: value }; ui.more.answers = false; drawStats(); drawRows(); };
    const focus = statsBox.contains(document.activeElement) && document.activeElement.dataset.key;
    statsBox.replaceChildren(
      el("div", { class: "ev-head" }, el("h2", { class: "ev-h2" }, "테스트 질문 통계"),
        el("button", { type: "button", class: "ev-link", "data-key": "toggle", "aria-expanded": String(ui.statsOpen), onclick: () => { ui.statsOpen = !ui.statsOpen; drawStats(); } }, ui.statsOpen ? "접기" : "펼치기")),
      ...(ui.statsOpen ? [el("div", { class: "ev-stats" },
        el("dl", {}, el("div", { class: "ev-total" }, el("dt", {}, "전체 질문"), el("dd", {}, cases.length)),
          facts.map(([name, value]) => el("div", {}, el("dt", {}, name), el("dd", {}, value)))),
        groups.map((g) => el("div", { class: "ev-bars ev-bars--" + g.f }, el("h3", {}, FIELDS[g.f].label),
          el("div", {}, g.rows.map((r) => el("button", {
            type: "button", "data-key": g.f + r.id, class: r.n ? "" : "is-zero", "aria-label": FIELDS[g.f].label + " " + r.label + " 질문 " + r.n + "개만 보기",
            "aria-pressed": String(Boolean(ui.filter && ui.filter.field === g.f && ui.filter.value === r.id)), onclick: () => pick(g.f, r.id),
          }, el("span", { class: "ev-bar-name" }, r.label), el("span", { class: "ev-bar-track" }, el("span", { style: "width:" + r.n / top * 100 + "%" })), el("strong", {}, r.n)))))))] : []));
    if (focus) { const next = [...statsBox.querySelectorAll("[data-key]")].find((n) => n.dataset.key === focus); if (next) next.focus({ preventScroll: true }); }
  }

  // ── 채점 설정 ─────────────────────────────────────────────
  async function saveSettings(patch) {
    notice("");
    try { store.settings = await request("eval/settings/", "PATCH", patch); } catch (e) { fail(e); drawAll(); return; }
    if (patch.columns) drawAll();
  }
  function drawChips() {
    const focus = chipsBox.contains(document.activeElement) && document.activeElement.dataset.key;
    chipsBox.replaceChildren(el("span", {}, "채점할 항목"), ...Eval.config.fields.map((f) => {
      const on = columns().includes(f.id);
      return el("button", { type: "button", class: "ev-chip", "data-key": f.id, "aria-pressed": String(on), onclick: () => saveSettings({ columns: on ? columns().filter((x) => x !== f.id) : [...columns(), f.id] }) }, f.label);
    }));
    if (focus) chipsBox.querySelector("[data-key=" + focus + "]").focus({ preventScroll: true });
  }

  // ── 표 ────────────────────────────────────────────────────
  function table() {
    body = el("tbody");
    return el("div", { class: "ev-table-wrap" }, el("table", { class: "ev-table ev-sheet" },
      el("thead", {}, el("tr", {}, el("th", { scope: "col", class: "ev-col-q" }, "질문"),
        columns().map((f) => el("th", { scope: "col" }, FIELDS[f].label, el("select", { "aria-label": FIELDS[f].label + " 채점 방식", onchange: (e) => saveSettings({ rules: { [f]: e.target.value } }) },
          [["all", "복수"], ["any", "단일"]].map(([v, label]) => el("option", { value: v, selected: store.settings.rules[f] === v }, label))))),
        el("th", { scope: "col", class: "ev-col-books" }, "나와야 할 도서"),
        el("th", { scope: "col", class: "ev-col-act" }, el("span", { class: "ev-sr" }, "행 관리")))), body));
  }

  function setAnswer(id, field, value) {
    if (id === "new") { draft().answers[field] = value; return; }
    save(Eval.caseOf(id), { answers: { [field]: value } });
    drawStats();
  }
  /** 입력칸의 글자를 정답에 넣음. 바뀌었으면 true */
  function commit(id, field) {
    const key = id + " " + field, added = splitValues(pend[key] || "");
    pend[key] = "";
    if (!added.length) return false;
    const c = id === "new" ? draft() : Eval.caseOf(id);
    if (!c) return false;
    const has = new Set((c.answers[field] || []).flat().map((w) => w.toLowerCase()));
    setAnswer(id, field, [...(c.answers[field] || []), ...added.map((alts) => alts.filter((w) => !has.has(w.toLowerCase()))).filter((a) => a.length)]);
    return true;
  }

  function drawCell(td, id, field, focus) {
    const c = id === "new" ? draft() : Eval.caseOf(id);
    const values = c.answers[field] || [], label = FIELDS[field].label, options = FIELDS[field].options;
    if (id !== "new" && editing !== id) {
      td.replaceChildren(el("button", { type: "button", class: "ev-cell", "aria-label": label + " 고치기: " + (values.map((a) => altsText(field, a)).join(", ") || "비어 있음"), onclick: () => openRow(id, field) },
        values.map((a) => el("span", { class: "ev-tag" }, altsText(field, a)))));
      return;
    }
    const key = id + " " + field;
    const redraw = () => drawCell(td, id, field, true);
    let input;
    if (options) {
      input = el("select", { "aria-label": label + " 정답 추가", class: "ev-add", onchange: (e) => { if (e.target.value) { setAnswer(id, field, [...values, [e.target.value]]); redraw(); } } },
        el("option", { value: "" }, "선택"), options.filter((o) => !values.flat().includes(o.id)).map((o) => el("option", { value: o.id }, o.label)));
    } else {
      input = el("input", {
        "aria-label": label + " 정답 추가", class: "ev-add", autocomplete: "off", value: pend[key] || "", maxlength: "500",
        oninput: (e) => { pend[key] = e.target.value; },
        onkeydown: (e) => { if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return; e.preventDefault(); if (commit(id, field)) redraw(); },
        onblur: () => { if (td.isConnected && commit(id, field)) drawCell(td, id, field); },
      });
    }
    td.replaceChildren(el("div", { class: "ev-tags" }, values.map((a, i) => el("span", { class: "ev-tag ev-tag--edit" }, el("span", {}, altsText(field, a)),
      el("button", { type: "button", "aria-label": altsText(field, a) + " 빼기", onmousedown: (e) => e.preventDefault(),      // 입력칸이 먼저 닫혀 누른 것이 사라지지 않게
        onclick: () => { setAnswer(id, field, values.filter((_, n) => n !== i)); redraw(); } }, svg("0 0 10 10", 10, "M1.5 1.5l7 7M8.5 1.5l-7 7", 1.6)))), input));
    if (focus) input.focus({ preventScroll: true });
  }

  function saveQuestion(id, text) {
    const c = Eval.caseOf(id);
    if (!c || text.trim() === c.input) return;
    if (!text.trim()) { notice("질문을 입력하세요."); return; }
    save(c, { input: text.trim() });
  }

  function drawRow(id, focus) {
    const isNew = id === "new", c = isNew ? draft() : Eval.caseOf(id), open = isNew || editing === id;
    const tr = el("tr", { class: isNew ? "is-new" : open ? "is-open" : "" });
    let question;
    if (open) {
      question = el("textarea", { rows: "2", maxlength: "4000", "aria-label": isNew ? "새 질문" : "질문 고치기", placeholder: isNew ? "새 질문" : "",
        oninput: (e) => { if (isNew) draft().input = e.target.value; }, onpaste: (e) => { if (isNew) paste(e); }, onblur: (e) => { if (!isNew && tr.isConnected) saveQuestion(id, e.target.value); } });
      question.value = c.input;
    } else question = el("button", { type: "button", class: "ev-question", onclick: () => openRow(id, "input") }, c.input);
    const books = booksOf(c), n = books.length;
    const first = n && (books[0].book ? books[0].book.title : books[0].codes[0]);
    let action;
    if (isNew) action = el("button", { type: "button", class: "ev-btn ev-btn--main", onclick: add }, "추가");
    else if (open) action = el("button", { type: "button", class: "ev-btn ev-btn--line", onclick: () => closeRow(true) }, "완료");
    else action = el("button", { type: "button", class: "ev-trash", "aria-label": c.input + " 삭제", onclick: () => remove(c) }, svg("0 0 18 18", 18, "M3 5h12M7 5V3h4v2M4.5 5l.7 10h7.6l.7-10M7.5 8v4.5M10.5 8v4.5", 1.5));
    const cells = columns().map((f) => { const td = el("td", { "data-field": f }); drawCell(td, id, f, focus === f); return td; });
    tr.append(el("th", { scope: "row" }, question), ...cells,
      el("td", { class: "ev-td-books" }, el("button", { type: "button", class: "ev-books", "aria-label": n ? "나와야 할 도서 " + n + "종 고치기" : "나와야 할 도서 선택", onclick: () => { location.hash = "#books/" + id; } },
        el("strong", {}, n ? n + "종" : open ? "도서 선택" : ""), el("span", {}, first || ""))), el("td", {}, action));
    const old = rows.get(id);
    if (old && old.isConnected) old.replaceWith(tr);
    rows.set(id, tr);
    if (focus === "input") { question.focus({ preventScroll: true }); if (question.setSelectionRange) question.setSelectionRange(question.value.length, question.value.length); }
    else if (focus && columns().includes(focus)) { const box = tr.querySelector("[data-field=" + focus + "] .ev-add"); if (box) box.focus({ preventScroll: true }); }
    return tr;
  }
  function closeRow(focus) {
    const id = editing;
    if (id == null) return;
    const tr = rows.get(id);
    columns().forEach((f) => commit(id, f));
    if (tr && tr.isConnected) saveQuestion(id, tr.querySelector("textarea").value);
    editing = null;
    if (!Eval.caseOf(id)) return;
    drawRow(id);
    if (focus) rows.get(id).querySelector(".ev-question").focus({ preventScroll: true });
  }
  function openRow(id, focus) {
    closeRow();
    editing = id;
    drawRow(id, focus);
  }

  function drawRows() {
    const all = shownCases();
    let shown = ui.more.answers ? all : all.slice(0, PAGE);
    const open = editing != null && all.find((c) => c.id === editing);
    if (open && !shown.includes(open)) shown = [...shown, open];
    if (!open) editing = null;
    rows = new Map();
    body.replaceChildren(drawRow("new"), ...shown.map((c) => drawRow(c.id)));
    filterBox.hidden = !ui.filter;
    filterBox.replaceChildren(...(ui.filter ? [el("span", {}, FIELDS[ui.filter.field].label + ": " + labelOf(ui.filter.field, ui.filter.value) + " " + all.length + "개"),
      el("button", { type: "button", class: "ev-link", onclick: () => { ui.filter = null; drawStats(); drawRows(); } }, "전체 보기")] : []));
    moreBox.replaceChildren(...(all.length > shown.length ? [el("button", { type: "button", class: "ev-btn", onclick: () => { ui.more.answers = true; drawRows(); } }, all.length - shown.length + "개 더 보기")] : []));
  }

  // ── 추가 · 삭제 · 붙여넣기 ────────────────────────────────
  function put(cases) {
    store.cases = [...cases, ...store.cases.filter((c) => !cases.some((x) => x.id === c.id))].sort((a, b) => b.id - a.id);
    cases.forEach((c) => Eval.savers.delete(c.id));
    Eval.drawCount();
  }
  function drop(ids) {
    store.cases = store.cases.filter((c) => !ids.includes(c.id));
    Eval.drawCount();
  }
  const isShown = () => body && body.isConnected;
  function refresh() { if (isShown()) { drawStats(); drawRows(); } }

  async function add() {
    Eval.config.fields.forEach((f) => commit("new", f.id));
    const d = draft(), button = rows.get("new").querySelector(".ev-btn--main");
    if (!d.input.trim()) { notice("질문을 입력하세요."); drawRow("new", "input"); return; }
    button.disabled = true;
    notice("");
    let c;
    try { c = await request("eval/cases/", "POST", { input: d.input, answers: d.answers, book_codes: d.books.map((b) => b[1]) }); } catch (e) { fail(e); drawRow("new", "input"); return; }
    ui.draft = null;
    ui.filter = null;
    put([c]);
    if (isShown()) { refresh(); drawRow("new", "input"); }
    status("질문 추가됨");
  }

  async function remove(c) {
    notice("");
    try { await request("eval/cases/" + c.id + "/", "DELETE"); } catch (e) { fail(e); return; }
    const next = rows.get(c.id) && rows.get(c.id).nextElementSibling;
    const nextId = next && [...rows].find(([, tr]) => tr === next);
    drop([c.id]);
    refresh();
    const target = nextId && rows.get(nextId[0]);
    if (target && target.querySelector(".ev-trash")) target.querySelector(".ev-trash").focus({ preventScroll: true });
    status("질문 삭제됨", async () => { put([await request("eval/cases/" + c.id + "/", "PATCH", { is_active: true })]); refresh(); });
  }

  async function paste(e) {
    const text = (e.clipboardData && e.clipboardData.getData("text/plain")) || "";
    if (!text.includes("\t") && (draft().input.trim() || text.split("\n").filter((l) => l.trim()).length < 2)) return;
    e.preventDefault();
    notice("");
    status("추가하는 중");
    let data;
    try { data = await request("eval/cases/bulk/", "POST", { text: text, columns: columns() }); } catch (err) { status(""); fail(err); return; }
    const ids = data.added.map((c) => c.id);
    put(data.added);
    ui.filter = null;
    refresh();
    drawProblems(data.problems);
    status(ids.length + "개 추가" + (data.problems.length ? ", " + data.problems.length + "줄 확인 필요" : ""),
      ids.length ? async () => { for (const id of ids) await request("eval/cases/" + id + "/", "DELETE"); drop(ids); refresh(); } : null);
  }
  function drawProblems(problems) {
    const box = document.getElementById("evProblems");
    if (!box) return;
    box.hidden = !problems.length;
    box.replaceChildren(...(problems.length ? [
      el("div", { class: "ev-head" }, el("strong", {}, problems.length + "줄 확인 필요"), el("button", { type: "button", class: "ev-link", onclick: () => drawProblems([]) }, "닫기")),
      el("ul", {}, problems.map((p) => el("li", {}, el("strong", {}, p.line + "줄"), " " + (p.input ? p.input + ": " : "") + p.reason)))] : []));
  }

  // ── 화면 ──────────────────────────────────────────────────
  let view;
  function drawAll() {
    if (!view || !view.isConnected) return;
    statsBox = el("section", { class: "ev-card", "aria-label": "테스트 질문 통계" });
    chipsBox = chipsBox && view.contains(chipsBox) ? chipsBox : el("div", { class: "ev-chips", role: "group", "aria-label": "채점할 항목" });
    filterBox = el("div", { class: "ev-filter" });
    moreBox = el("div", { class: "ev-more" });
    const sheet = table();
    const focused = document.activeElement && document.activeElement.dataset.key;
    const problems = document.getElementById("evProblems") || el("div", { class: "ev-card ev-problems", id: "evProblems", role: "status", hidden: true });
    view.replaceChildren(statsBox, chipsBox, filterBox, problems, sheet, moreBox);
    drawStats();
    drawChips();
    drawRows();
    if (focused) { const next = [...chipsBox.querySelectorAll("[data-key]")].find((n) => n.dataset.key === focused); if (next) next.focus({ preventScroll: true }); }
  }
  Eval.views.answers = {
    show(id, box) { view = box; box.className = "ev-stack"; drawAll(); },
    leave() { closeRow(); },
  };

  Eval.onSaved((c, patch, ok) => {
    const tr = rows.get(c.id);
    if (!isShown() || !tr || !tr.isConnected) return;
    if (!ok) { drawRow(c.id); drawStats(); return; }
    // 서버가 다듬은 값(중복 제거 등)이 화면과 다를 때만 그 칸을 다시 그림
    Object.keys(patch.answers || {}).forEach((f) => {
      const td = tr.querySelector("[data-field=" + f + "]");
      if (td && td.querySelectorAll(".ev-tag").length !== (c.answers[f] || []).length) drawCell(td, c.id, f, td.contains(document.activeElement));
    });
    drawStats();
  });
})();
