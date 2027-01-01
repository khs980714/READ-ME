/* 모델 평가 — 도서 선택 (#books/<질문 id>, #books/new). 카드 모양은 도서 목록(templates/books/list.html)과 같은 클래스 */
(function () {
  "use strict";

  const { el, svg, store, ui, request, fail, save, booksOf } = Eval;
  let pick = null;        // {id, sel: Set, first: 처음 고른 것, draw}
  let back = null;        // 들어오기 전 화면

  const dirty = () => Boolean(pick) && (pick.sel.size !== pick.first.size || [...pick.sel].some((k) => !pick.first.has(k)));
  function leaveTo() {
    pick.first = new Set(pick.sel);        // 나갈 때 다시 묻지 않게
    if (back) history.back(); else location.hash = "#answers";
  }
  const target = (id) => (id === "new" ? (ui.draft = ui.draft || { input: "", answers: {}, books: [] }) : Eval.caseOf(id));

  function cover(b) {
    return b.thumbnail ? el("img", { src: b.thumbnail, alt: "", loading: "lazy" }) : el("div", { class: "book-thumb-placeholder" }, svg("0 0 24 24", 48, "M4 19.5A2.5 2.5 0 016.5 17H20M6.5 2H20v20H6.5A2.5 2.5 0 014 19.5v-15A2.5 2.5 0 016.5 2z", 1.5));
  }
  const check = () => el("span", { class: "ev-tick", "aria-hidden": "true" }, svg("0 0 16 16", 16, "M3 8.5l3.2 3.2L13 4.8", 2.4));
  function card(b, list, toggle) {
    const badges = [el("span", { class: "book-code" }, b.code_label), b.difficulty ? el("span", { class: "badge badge--" + b.difficulty }, b.difficulty) : null];
    const cats = b.categories.map((c) => el("span", { class: "badge badge--category" }, c));
    return el("button", { type: "button", class: (list ? "book-list-item" : "book-card") + " ev-book", "aria-label": b.title + ", " + b.code_label, onclick: () => toggle(b.id) },
      check(), list ? el("span", { class: "book-list-thumb" }, cover(b)) : el("span", { class: "book-thumb" }, cover(b)),
      el("span", { class: list ? "book-list-info" : "book-info" }, el("span", { class: "book-meta-top" }, badges, list ? cats : null), !list && cats.length ? el("span", { class: "book-meta-top" }, cats) : null,
        el("span", { class: "book-title" }, b.title), el("span", { class: "book-author" }, list ? [b.author, b.publisher].filter(Boolean).join(" / ") : b.author), list ? null : el("span", { class: "book-publisher" }, b.publisher)));
  }

  function show(id, box, from) {
    const c = target(id);
    if (from) back = from.hash;
    if (!c) { box.append(el("p", { class: "ev-empty" }, "질문을 찾을 수 없습니다."), el("p", { class: "ev-more" }, el("a", { class: "ev-btn", href: "#answers" }, "목록으로"))); return; }
    const chosen = booksOf(c);
    // 검색 대상 도서 + 정답에 있지만 지금 목록에 없는 도서 (비활성, 지워진 도서)
    const books = [...chosen.filter((b) => !store.searchable.has(b.key)).map((b) => b.book || { id: b.key, codes: b.codes, code_label: b.codes.join(", "), title: b.codes.join(", "), author: "", publisher: "", difficulty: "", categories: [], thumbnail: "" }),
      ...[...store.books.values()].filter((b) => store.searchable.has(b.id))];
    const first = new Set(chosen.map((b) => b.key));
    pick = { id: id, sel: new Set(first), first: first };
    const sel = pick.sel;
    let found = null, only = false, seq = 0, timer = null;

    const search = el("input", { type: "search", class: "search-input", placeholder: "도서명, 저자, 도서 코드 검색", "aria-label": "도서 검색", autocomplete: "off", oninput: () => { clearTimeout(timer); timer = setTimeout(find, 200); } });
    const category = el("select", { class: "filter-select", "aria-label": "카테고리", onchange: draw }, el("option", { value: "" }, "카테고리 전체"), Eval.FIELDS.domains.options.map((o) => el("option", { value: o.id }, o.label)));
    const count = el("strong"), total = el("strong", { role: "status" });
    const all = el("button", { type: "button", class: "ev-btn ev-btn--line" });
    const onlyBox = el("input", { type: "checkbox", onchange: (e) => { only = e.target.checked; draw(); } });
    const listBox = el("div"), none = el("p", { class: "ev-empty", hidden: true }, "검색 결과 없음");
    const viewBtn = (name, label) => el("button", { type: "button", class: "view-btn", "data-view": name, onclick: () => { ui.bookView = name; build(); } }, label);
    const toggles = [viewBtn("image", "이미지"), viewBtn("list", "리스트")];
    let cards = new Map(), visible = [];

    async function find() {
      const q = search.value.trim(), mine = ++seq;
      if (!q) { found = null; draw(); return; }
      let ids;
      try { ids = (await request("eval/books/?q=" + encodeURIComponent(q))).ids; } catch (e) { fail(e); return; }
      if (mine !== seq) return;       // 그 사이 더 입력함
      const low = q.toLowerCase();
      found = new Set([...ids, ...books.filter((b) => !store.searchable.has(b.id) && [b.title, b.author, ...b.codes].join(" ").toLowerCase().includes(low)).map((b) => b.id)]);
      draw();
    }
    function toggle(key) { if (sel.has(key)) sel.delete(key); else sel.add(key); draw(); }
    function build() {
      cards = new Map(books.map((b) => [b.id, card(b, ui.bookView === "list", toggle)]));
      listBox.className = ui.bookView === "list" ? "book-list-view" : "book-grid";
      listBox.replaceChildren(...cards.values());
      toggles.forEach((t) => { const on = t.dataset.view === ui.bookView; t.classList.toggle("active", on); t.setAttribute("aria-pressed", String(on)); });
      draw();
    }
    function draw() {
      visible = books.filter((b) => (!found || found.has(b.id)) && (!category.value || b.categories.includes(category.value)) && (!only || sel.has(b.id)));
      const on = new Set(visible.map((b) => b.id));
      cards.forEach((node, key) => { node.hidden = !on.has(key); node.setAttribute("aria-pressed", String(sel.has(key))); });
      count.textContent = visible.length;
      total.textContent = sel.size + "종 선택";
      none.hidden = visible.length > 0;
      all.disabled = !visible.length;
      all.textContent = visible.length && visible.every((b) => sel.has(b.id)) ? "전체 해제" : "전체 선택";
    }
    all.addEventListener("click", () => {
      const full = visible.every((b) => sel.has(b.id));
      visible.forEach((b) => { if (full) sel.delete(b.id); else sel.add(b.id); });
      draw();
    });
    function apply() {
      // 그대로 둔 도서는 저장된 도서 코드를 유지하고, 새로 고른 도서는 첫 번째 도서 코드를 넣음
      const kept = c.books.filter(([pk, code]) => sel.has(pk == null ? code : pk));
      const has = new Set(kept.map(([pk, code]) => (pk == null ? code : pk)));
      const next = [...kept, ...books.filter((b) => sel.has(b.id) && !has.has(b.id)).map((b) => [b.id, b.codes[0]])];
      const before = c.books, changed = dirty();
      leaveTo();
      if (!changed) return;
      if (id === "new") { c.books = next; return; }
      save(c, { books: next }).then((ok) => { if (ok) Eval.status("도서 수정됨", () => save(c, { books: before }).then(Eval.redraw)); });
    }

    box.append(
      el("div", { class: "ev-books-title" }, el("h1", { class: "ev-h1" }, "도서 목록"), el("p", {}, c.input || "새 질문")),
      el("div", { class: "ev-books-filter" }, el("div", { class: "search-box" }, searchIcon(), search), category,
        el("button", { type: "button", class: "ev-btn", onclick: () => { search.value = ""; category.value = ""; onlyBox.checked = only = false; find(); } }, "초기화")),
      el("div", { class: "ev-books-head" }, el("div", { class: "ev-row" }, el("span", { class: "book-count" }, "총 ", count, "종"), all, el("label", { class: "ev-check" }, onlyBox, "선택한 도서만")),
        el("div", { class: "view-toggle", role: "group", "aria-label": "보기 방식" }, el("span", { class: "view-label" }, "보기 방식"), toggles)),
      listBox, none,
      el("div", { class: "ev-books-foot" }, total, el("div", { class: "ev-row" },
        el("button", { type: "button", class: "ev-btn", onclick: () => { if (!dirty() || confirm("바꾼 내용을 저장하지 않고 나갈까요?")) leaveTo(); } }, "취소"),
        el("button", { type: "button", class: "ev-btn ev-btn--main", onclick: apply }, "선택 완료"))));
    build();
    search.focus({ preventScroll: true });
  }
  const searchIcon = () => { const s = svg("0 0 24 24", 16, "M21 21l-4.35-4.35M19 11a8 8 0 11-16 0 8 8 0 0116 0z", 2); s.setAttribute("class", "search-icon"); return s; };

  Eval.views.books = { show: show, dirty: dirty, leave() { pick = null; } };
})();
