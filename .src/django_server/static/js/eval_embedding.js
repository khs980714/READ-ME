/* 모델 평가 — 임베딩 검색 결과 (#embedding) · 조회 순위 (#embedding/<질문 id>). 점수는 서버가 계산함 (devtools/eval_results.py) */
(function () {
  "use strict";

  const { el, store, ui, fail, status, save, booksOf } = Eval;
  const PAGE = 10, FOLD = 50;
  const SLOT = 16;            // 막대 한 칸의 가장 넓은 폭(px)
  let order = [];             // 목록에 보이던 질문 순서 (이전·다음 질문)
  let refresh = null;

  const tone = (pct) => (pct >= 90 ? "" : pct >= 60 ? "is-mid" : "is-low");
  const sim = (x) => x.toFixed(3);
  const query = () => (ui.by === "rules" ? "?by=rules" : "");

  /** 순위 막대. "1101" → 이어진 같은 색을 묶은 그라데이션 하나 (칸마다 요소를 만들지 않음). 칸이 많으면 간격 없음 */
  function strip(r, wide) {
    const n = r.strip.length, gap = n <= 60;
    const parts = [];
    for (let i = 0; i < n;) {
      let j = i + 1;
      while (!gap && j < n && r.strip[j] === r.strip[i]) j++;
      const color = r.strip[i] === "1" ? "var(--primary)" : "#c9780c";
      const end = j / n * 100 + "%";
      parts.push(color + " " + i / n * 100 + "% " + (gap && j < n ? "calc(" + end + " - 2px)" : end));
      if (gap && j < n) parts.push("transparent calc(" + end + " - 2px) " + end);
      i = j;
    }
    return el("div", { class: "ev-strip", role: "img", "aria-label": "조회한 " + r.until + "종 가운데 정답 도서 " + r.found + "종, 섞인 도서 " + (r.until - r.found) + "종",
      style: (wide ? "" : "max-width:" + n * SLOT + "px;") + "background:linear-gradient(90deg," + parts.join(",") + ")" });
  }
  const mixText = (mixed) => mixed.map(([name, n]) => name + " " + n).join(", ");

  /** 임베딩만 | 규칙 적용 */
  function switcher(change) {
    const box = el("div", { class: "ev-switch", role: "group", "aria-label": "순위 방식" });
    [["vector", "임베딩만"], ["rules", "규칙 적용"]].forEach(([v, label]) => box.append(el("button", { type: "button", "aria-pressed": String(ui.by === v), onclick: () => {
      ui.by = v;
      box.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.textContent === label)));
      change();
    } }, label)));
    return box;
  }

  // ── 목록 ──────────────────────────────────────────────────
  function list(box) {
    const table = el("div"), rows = el("div", { class: "ev-stack" });
    const top = el("div", { class: "ev-stack ev-stack--wide" },
      el("section", { class: "ev-stack" }, el("h2", { class: "ev-h2" }, "모델 비교"), table),
      el("section", { class: "ev-stack" }, el("div", { class: "ev-head" }, el("h2", { class: "ev-h2" }, "질문별 결과"),
        el("div", { class: "ev-row ev-legend" }, el("span", { class: "is-answer" }, "정답 도서"), el("span", { class: "is-mixed" }, "섞인 도서"), switcher(() => load()))), rows));
    let data = null;

    function modelRow(m) {
      const meta = [DevTools.providerName(m.provider), m.cases < m.targets ? m.cases + "/" + m.targets + "문항" : ""].filter(Boolean).join(" · ");
      return el("tr", {}, el("th", { scope: "row" }, el("strong", { class: "ev-model" }, m.model), el("div", { class: "ev-meta" }, meta)),
        el("td", {}, m.pct == null ? el("span", { class: "ev-meta" }, "미평가") : el("strong", { class: "ev-big" }, m.pct + "%")),
        el("td", { class: "ev-score" }, el("strong", {}, m.cases ? m.clean + "/" + m.cases : "–")),
        el("td", { class: "ev-score" }, el("strong", {}, m.threshold == null ? "–" : sim(m.threshold))),
        el("td", {}, mixText(m.mixed) || "없음"));
    }
    function cell(r) {
      if (!r) return el("td", { class: "ev-rank-cell" }, el("span", { class: "ev-meta" }, "미평가"));
      return el("td", { class: "ev-rank-cell" }, el("div", { class: "ev-ratio" }, el("strong", { class: tone(r.pct) }, r.pct + "%"), el("span", {}, r.found + "/" + r.until), r.threshold == null ? null : el("span", { class: "ev-meta" }, "임계값 " + sim(r.threshold))), strip(r));
    }
    function drawRows() {
      const all = data.cases.filter((r) => Eval.caseOf(r.id)), shown = ui.more.embedding ? all : all.slice(0, PAGE);
      order = all.map((r) => r.id);
      rows.replaceChildren(all.length ? el("div", { class: "ev-table-wrap" }, el("table", { class: "ev-table ev-ranks", style: "min-width:" + (300 + data.models.length * 230) + "px" },
        el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "질문"), data.models.length ? data.models.map((m) => el("th", { scope: "col" }, m.model)) : el("th", { scope: "col" }, "비율"))),
        el("tbody", {}, shown.map((r) => el("tr", {}, el("th", { scope: "row" }, el("a", { class: "ev-open", href: "#embedding/" + r.id }, Eval.caseOf(r.id).input), el("div", { class: "ev-meta" }, "정답 도서 " + r.need + "종")),
          data.models.length ? data.models.map((m) => cell(r.runs[m.id])) : cell(null)))))) : el("p", { class: "ev-empty" }, "질문 없음"),
        ...(all.length > shown.length ? [el("div", { class: "ev-more" }, el("button", { type: "button", class: "ev-btn", onclick: () => { ui.more.embedding = true; drawRows(); } }, all.length - shown.length + "개 더 보기"))] : []));
    }
    const fetch = Eval.live(box, (d) => {
      data = d;
      if (!top.isConnected) box.replaceChildren(top);
      table.replaceChildren(d.models.length ? el("div", { class: "ev-table-wrap" }, el("table", { class: "ev-table ev-embed" },
        el("thead", {}, el("tr", {}, ["모델", "평균 비율", "100% 질문", "최저 임계값", "섞인 분야"].map((h) => el("th", { scope: "col" }, h)))), el("tbody", {}, d.models.map(modelRow)))) : el("p", { class: "ev-empty" }, "평가한 모델 없음"));
      drawRows();
      Eval.setIdle(d.waiting ? "미평가 질문 " + d.waiting + "개" : "");
    });
    const load = () => fetch("eval/embedding/" + query());
    refresh = load;
    return Eval.settle().then(load);
  }

  // ── 조회 순위 ─────────────────────────────────────────────
  function detail(id, box) {
    const c = Eval.caseOf(id);
    if (!c) { box.append(el("p", { class: "ev-empty" }, "질문을 찾을 수 없습니다.")); return; }
    const open = new Set();         // 50위 넘게 펼친 모델
    let data = null;

    async function addBook(b) {
      const before = c.books, known = store.books.get(b.id);
      if (!known || booksOf(c).some((x) => x.key === b.id)) return;
      if (!(await save(c, { books: [...before, [b.id, known.codes[0]]] }))) return;
      await load();
      status("도서 추가됨", async () => { await save(c, { books: before }); await load(); });
    }
    function bookRow(b, n, until) {
      const after = n >= until, mixed = !b.ok && !after;
      return el("li", { class: after ? "is-after" : b.ok ? "is-ok" : "is-mixed" }, el("span", { class: "ev-rank" }, n + 1), el("span", { class: "ev-dot", "aria-hidden": "true" }),
        el("span", { class: "ev-rank-title" }, el("span", {}, b.title), mixed ? el("span", { class: "ev-rank-sub" }, el("span", {}, b.category), el("button", { type: "button", "aria-label": b.title + " 정답에 추가", onclick: (e) => { e.target.disabled = true; addBook(b); } }, "정답에 추가")) : null),
        el("span", {}, sim(b.sim)));
    }
    function column(m) {
      const rows = m.books.map((b, n) => bookRow(b, n, m.until));
      const end = el("li", { class: "ev-rank-end" }, el("span", {}, m.threshold == null ? "" : "임계값 " + sim(m.threshold)), el("span", {}, m.found + "/" + m.until));
      let items = [...rows.slice(0, m.until), end, ...rows.slice(m.until)];
      if (m.until > FOLD && !open.has(m.id)) items = [...rows.slice(0, FOLD), el("li", { class: "ev-rank-more" }, el("button", { type: "button", class: "ev-link", onclick: () => { open.add(m.id); draw(data); } }, "전체 보기 (" + (rows.length - FOLD) + "종 더)"))];
      const n = m.until - m.found;
      return el("article", { class: "ev-rank-col" }, el("div", { class: "ev-rank-head" }, el("h3", {}, m.model), el("span", { class: "ev-meta" }, DevTools.providerName(m.provider)),
        el("div", { class: "ev-ratio" }, el("strong", {}, m.pct + "%"), el("span", {}, m.found + "/" + m.until), m.threshold == null ? null : el("span", {}, "임계값 ", el("strong", {}, sim(m.threshold)))),
        strip(m, true), el("p", {}, n ? "섞인 도서 " + n + "종: " + mixText(m.mixed) : "섞인 도서 없음")), el("ol", {}, items));
    }
    function draw(d) {
      data = d;
      const scroll = box.querySelector(".ev-rank-cols"), left = scroll ? scroll.scrollLeft : 0;
      const go = (step) => { const next = Eval.beside(order, id, step); return el("button", { type: "button", class: "ev-btn", disabled: next == null, onclick: () => { location.hash = "#embedding/" + next; } }, step < 0 ? "이전 질문" : "다음 질문"); };
      const focus = box.contains(document.activeElement) && document.activeElement.closest(".ev-switch");
      box.replaceChildren(
        el("div", { class: "ev-title" }, el("div", {}, el("a", { class: "ev-back", href: "#embedding" }, "목록으로"), el("h2", {}, c.input),
          el("span", { class: "ev-need" }, "정답 도서 " + d.need + "종" + (d.skipped ? " · 검색 제외 " + d.skipped + "종" : ""))),
          el("div", { class: "ev-row" }, switcher(() => load()), el("a", { class: "ev-btn ev-btn--line", href: "#books/" + id }, "도서 선택"), go(-1), go(1))),
        d.models.length ? el("div", { class: "ev-rank-cols" }, d.models.map(column)) : el("p", { class: "ev-empty" }, "미평가"));
      const cols = box.querySelector(".ev-rank-cols");
      if (cols) cols.scrollLeft = left;
      if (focus) box.querySelector(".ev-switch [aria-pressed=true]").focus({ preventScroll: true });
    }
    const fetch = Eval.live(box, draw);
    const load = () => fetch("eval/embedding/" + id + "/" + query());
    refresh = load;
    if (!order.length) order = store.cases.filter((x) => x.books.length).map((x) => x.id);      // 주소로 바로 들어옴
    return Eval.settle().then(load).catch(fail);
  }

  Eval.views.embedding = {
    show(id, box) { box.className = "ev-stack"; return id ? detail(id, box) : list(box); },
    leave() { refresh = null; Eval.setIdle(""); },
    refresh() { if (refresh) refresh(); },
  };
})();
