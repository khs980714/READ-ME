/* 모델 평가 — 질문 분석 결과 (#analysis) · 응답 비교 (#analysis/<질문 id>). 점수는 서버가 계산함 (devtools/eval_results.py) */
(function () {
  "use strict";

  const { el, FIELDS, store, ui, fail, status, altsText, labelOf, save } = Eval;
  const PAGE = 10;
  let order = [];         // 목록에 보이던 질문 순서 (이전·다음 질문)
  let refresh = null;

  const tone = (pct) => (pct == null ? "is-none" : pct >= 90 ? "" : pct >= 60 ? "is-mid" : "is-low");
  const columns = () => store.settings.columns;
  /** 정답 하나의 이름. 단일이면 여러 값 중 하나만 맞으면 되므로 "또는" */
  const itemText = (f, alts) => altsText(f, alts, store.settings.rules[f] === "any" ? " 또는 " : " / ");
  const isOld = (run) => store.catalog && run.prompt_version && run.prompt_version !== store.catalog.prompt_version;
  const head = (first, last) => el("thead", {}, el("tr", {}, el("th", { scope: "col", class: "ev-col-first" }, first), columns().map((f) => el("th", { scope: "col" }, FIELDS[f].label)), el("th", { scope: "col", class: "ev-col-sum" }, last)));
  const tags = (children) => el("div", { class: "ev-tags" }, children);

  // ── 목록 ──────────────────────────────────────────────────
  function modelRow(m) {
    const meta = [DevTools.providerName(m.provider), m.cases < m.targets ? m.cases + "/" + m.targets + "문항" : "", isOld(m) ? "이전 프롬프트" : ""].filter(Boolean).join(" · ");
    return el("tr", {}, el("th", { scope: "row" }, el("strong", { class: "ev-model" }, m.model), el("div", { class: "ev-meta" }, meta)),
      columns().map((f) => { const s = m.fields[f]; return el("td", { class: "ev-score " + (s && s.pct != null ? tone(s.pct) : "") }, s && s.total ? [el("strong", {}, s.pct + "%"), el("div", {}, s.hit + "/" + s.total)] : el("span", { class: "ev-meta" }, "정답 없음")); }),
      el("td", {}, el("strong", { class: "ev-big" }, m.total.pct == null ? "–" : m.total.pct + "%")));
  }
  function caseRow(r) {
    const c = Eval.caseOf(r.id);
    return el("tr", {}, el("th", { scope: "row" }, el("a", { class: "ev-open", href: "#analysis/" + r.id }, c.input)),
      columns().map((f) => el("td", {}, tags((r.items[f] || []).map((i) => el("span", { class: "ev-tag " + (!r.n ? "" : i.hit === r.n ? "is-hit" : i.hit ? "is-part" : "is-miss") }, itemText(f, i.alts), r.n ? el("strong", {}, " " + i.hit + "/" + r.n) : null))))),
      el("td", {}, r.pct == null ? el("span", { class: "ev-meta" }, r.n ? "정답 없음" : "미평가") : el("strong", { class: "ev-pct " + tone(r.pct) }, r.pct + "%")));
  }

  function list(box) {
    const table = el("div"), rows = el("div", { class: "ev-stack" });
    const only = el("input", { type: "checkbox", checked: ui.onlyMiss, onchange: (e) => { ui.onlyMiss = e.target.checked; drawRows(); } });
    const view = el("select", { class: "ev-select", "aria-label": "볼 모델", onchange: (e) => { ui.model = e.target.value; load(); } });
    const top = el("div", { class: "ev-stack ev-stack--wide" });
    top.append(el("section", { class: "ev-stack" }, el("h2", { class: "ev-h2" }, "모델 비교"), table),
      el("section", { class: "ev-stack" }, el("div", { class: "ev-head" }, el("h2", { class: "ev-h2" }, "질문별 결과"), el("div", { class: "ev-row" }, el("label", { class: "ev-check" }, only, "누락 있는 질문만"), view)), rows));
    let data = null;

    function drawRows() {
      const all = data.cases.filter((r) => Eval.caseOf(r.id) && (!ui.onlyMiss || (r.pct != null && r.pct < 100)));
      const shown = ui.more.analysis ? all : all.slice(0, PAGE);
      order = all.map((r) => r.id);
      rows.replaceChildren(all.length ? el("div", { class: "ev-table-wrap" }, el("table", { class: "ev-table" }, head("질문", "나온 비율"), el("tbody", {}, shown.map(caseRow)))) : el("p", { class: "ev-empty" }, "질문 없음"),
        ...(all.length > shown.length ? [el("div", { class: "ev-more" }, el("button", { type: "button", class: "ev-btn", onclick: () => { ui.more.analysis = true; drawRows(); } }, all.length - shown.length + "개 더 보기"))] : []));
    }
    const fetch = Eval.live(box, (d) => {
      data = d;
      if (!top.isConnected) box.replaceChildren(top);
      const groups = [...new Set(d.models.map((m) => m.provider))];
      view.replaceChildren(el("option", { value: "all" }, "모든 모델"), ...groups.map((p) => el("optgroup", { label: DevTools.providerName(p) }, d.models.filter((m) => m.provider === p).map((m) => el("option", { value: String(m.id) }, m.model)))));
      if (!d.models.some((m) => String(m.id) === ui.model)) ui.model = "all";
      view.value = ui.model;
      table.replaceChildren(d.models.length ? el("div", { class: "ev-table-wrap" }, el("table", { class: "ev-table" }, head("모델", "전체"), el("tbody", {}, d.models.map(modelRow)))) : el("p", { class: "ev-empty" }, "평가한 모델 없음"));
      drawRows();
      Eval.setIdle(d.waiting ? "미평가 질문 " + d.waiting + "개" : "");
    });
    const load = () => fetch("eval/analysis/" + (ui.model === "all" ? "" : "?run=" + ui.model));
    refresh = load;
    return Eval.settle().then(load);
  }

  // ── 응답 비교 ─────────────────────────────────────────────
  function detail(id, box) {
    const c = Eval.caseOf(id);
    if (!c) { box.append(el("p", { class: "ev-empty" }, "질문을 찾을 수 없습니다.")); return; }
    let picked = null, data = null;
    const path = "eval/analysis/" + id + "/";
    const name = (run) => data.runs.find((r) => r.id === run).model;

    async function change(field, next) {
      const before = (c.answers[field] || []).slice();
      if (!(await save(c, { answers: { [field]: next } }))) return;
      await load();
      status("정답 수정됨", async () => { await save(c, { answers: { [field]: before } }); await load(); });
    }
    function extraRow(x) {
      const answers = c.answers[x.field] || [], text = labelOf(x.field, x.value);
      const joinable = !FIELDS[x.field].options && answers.length;
      return el("li", {}, el("div", { class: "ev-extra-name" }, el("strong", {}, text), el("div", { class: "ev-meta" }, FIELDS[x.field].label + " " + x.count + "번")),
        el("div", { class: "ev-row" }, joinable ? el("select", { class: "ev-select", "aria-label": text + "와 같은 말인 정답 고르기", onchange: (e) => { if (e.target.value) change(x.field, answers.map((a, i) => (i === Number(e.target.value) ? [...a, x.value] : a))); } },
          el("option", { value: "" }, "같은 말로 묶기"), answers.map((a, i) => el("option", { value: String(i) }, altsText(x.field, a)))) : null,
        el("button", { type: "button", class: "ev-btn ev-btn--line", "aria-label": text + " 정답에 추가", onclick: (e) => { e.target.disabled = true; change(x.field, [...answers, [x.value]]); } }, "정답에 추가")));
    }
    function row(r, last) {
      const on = picked === r;
      return el("tr", { class: (on ? "is-picked" : "") + (last ? " is-last" : "") },
        el("th", { scope: "row" }, el("button", { type: "button", "aria-pressed": String(on), onclick: () => { picked = r; draw(data, true); } }, el("strong", {}, name(r.run)), " ", el("span", { class: "ev-meta" }, r.nth + "번째"))),
        columns().map((f) => { const g = r.cells[f] || { hit: [], miss: [], extra: [] }; return el("td", {}, tags([
          g.hit.map((v) => el("span", { class: "ev-tag is-hit" }, labelOf(f, v))),
          g.miss.map((a) => el("span", { class: "ev-tag is-miss" }, el("strong", {}, "빠짐 "), itemText(f, a))),
          g.extra.map((v) => el("span", { class: "ev-tag is-extra" }, el("strong", {}, "정답 밖 "), labelOf(f, v)))])); }),
        el("td", { class: "ev-got " + (r.total && r.hit < r.total ? "is-low" : r.total ? "is-full" : "") }, r.total ? r.hit + "/" + r.total : "–", r.format_error ? el("div", { class: "ev-meta" }, "형식 오류") : null));
    }
    function draw(d, focus) {
      const key = picked && picked.run + " " + picked.nth;
      data = d;
      picked = d.rows.find((r) => r.run + " " + r.nth === key) || (ui.model !== "all" && d.rows.find((r) => String(r.run) === ui.model)) || d.rows[0] || null;
      const need = Object.values(d.answer).reduce((n, a) => n + a.length, 0);
      const go = (step) => { const next = Eval.beside(order, id, step); return el("button", { type: "button", class: "ev-btn", disabled: next == null, onclick: () => { location.hash = "#analysis/" + next; } }, step < 0 ? "이전 질문" : "다음 질문"); };
      const scroll = box.querySelector(".ev-table-wrap");
      const left = scroll ? scroll.scrollLeft : 0;
      box.replaceChildren(
        el("div", { class: "ev-title" }, el("div", {}, el("a", { class: "ev-back", href: "#analysis" }, "목록으로"), el("h2", {}, c.input)), el("div", { class: "ev-row" }, go(-1), go(1))),
        el("div", { class: "ev-table-wrap" }, el("table", { class: "ev-table ev-compare" }, head("응답", "나온 값"), el("tbody", {},
          el("tr", { class: "is-answer" }, el("th", { scope: "row" }, "정답"), columns().map((f) => el("td", {}, tags((d.answer[f] || []).map((a) => el("span", { class: "ev-tag" }, itemText(f, a)))))), el("td", {}, need + "개")),
          d.rows.map((r, i) => row(r, d.rows[i + 1] && d.rows[i + 1].run !== r.run))))),
        ...(d.rows.length ? [el("div", { class: "ev-two" },
          el("section", { class: "ev-extras" }, el("h3", {}, "정답 외 값"), d.extras.length ? el("ul", {}, d.extras.map(extraRow)) : el("p", {}, "없음")),
          el("section", { class: "ev-raw" }, el("h3", {}, name(picked.run) + ", " + picked.nth + "번째 응답"), el("pre", { tabindex: "0" }, picked.raw ? JSON.stringify(picked.raw, null, 2).replace(/\[\s+([^[\]{}]*?)\s+\]/g, (_, x) => "[" + x.replace(/\n\s+/g, " ") + "]") : "형식 오류")))]
          : [el("p", { class: "ev-empty" }, "미평가")]));
      box.querySelector(".ev-table-wrap").scrollLeft = left;
      if (focus) { const b = box.querySelector(".is-picked button"); if (b) b.focus({ preventScroll: true }); }
    }
    const fetch = Eval.live(box, draw);
    const load = () => fetch(path);
    refresh = load;
    if (!order.length) order = store.cases.map((x) => x.id);       // 주소로 바로 들어옴
    return Eval.settle().then(load).catch(fail);
  }

  Eval.views.analysis = {
    show(id, box) { box.className = "ev-stack"; return id ? detail(id, box) : list(box); },
    leave() { refresh = null; Eval.setIdle(""); },
    refresh() { if (refresh) refresh(); },
  };
})();
