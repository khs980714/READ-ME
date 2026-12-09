/* ============================================================
   READ:ME — 검색 동의어 편집 위젯 (도서 수정 화면 · 데이터 관리 화면 공용)
   - 마크업: <div data-synonym-editor
                  data-save-url data-delete-url(…/0/delete/) data-csrf
                  data-groups="json_script id"
                  [data-suggest-url]   AI 추천 버튼 (도서 폼의 #title·#subtitle·#description 값을 보냄)
                  [data-filter]        목록 검색창 표시
                  [data-count="요소 id"]> </div>
   - 도서 폼 안에 있어도 제출에 섞이지 않도록 입력에 name을 두지 않고, Enter는 막고 AJAX로 저장
   - 표기는 항상 textContent / value로만 넣음 (HTML 해석 없음)
   ============================================================ */
(function () {
  "use strict";

  const SOURCE_LABEL = { seed: "초기값", ai: "AI", manual: "직접" };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function button(text, cls) {
    const b = el("button", cls, text);
    b.type = "button";
    return b;
  }

  function init(root) {
    const cfg = root.dataset;
    let groups = JSON.parse(document.getElementById(cfg.groups)?.textContent || "[]");
    if (!Array.isArray(groups)) groups = [];
    const countEl = cfg.count ? document.getElementById(cfg.count) : null;

    async function post(url, body) {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": cfg.csrf },
        body: JSON.stringify(body || {}),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) throw new Error(data.error || "요청에 실패했습니다.");
      return data;
    }

    // ── 레이아웃 ──
    const status = el("span", "syn-status");
    function say(msg, isError) {
      status.textContent = msg || "";
      status.classList.toggle("is-error", !!isError);
    }

    const addRow = el("div", "syn-add");
    const addInput = el("input", "syn-input");
    addInput.type = "text";
    addInput.placeholder = "예: Python, 파이썬 (쉼표로 구분)";
    addInput.setAttribute("aria-label", "새 동의어");
    const addBtn = button("추가", "btn-sm-syn btn-sm-syn--primary");
    addRow.append(addInput, addBtn);

    let filterInput = null;
    if ("filter" in cfg) {
      filterInput = el("input", "syn-input syn-filter");
      filterInput.type = "search";
      filterInput.placeholder = "표기로 찾기";
      filterInput.setAttribute("aria-label", "동의어 찾기");
    }

    let suggestBtn = null;
    const suggestBox = el("div", "syn-suggest");
    suggestBox.hidden = true;
    if (cfg.suggestUrl) suggestBtn = button("AI 추천 받기", "btn-sm-syn");

    const tools = el("div", "syn-tools");
    tools.append(addRow);
    if (suggestBtn) tools.append(suggestBtn);
    if (filterInput) tools.append(filterInput);
    tools.append(status);

    const list = el("div", "syn-list");
    const empty = el("p", "syn-empty", "등록된 동의어가 없습니다.");
    root.append(tools, suggestBox, list, empty);

    // ── 목록 ──
    function updateCount() {
      const n = list.children.length;
      if (countEl) countEl.textContent = String(n);
      empty.hidden = n > 0;
    }

    function applyFilter() {
      const q = (filterInput?.value || "").trim().toLowerCase();
      list.querySelectorAll(".syn-row").forEach((row) => {
        row.hidden = !!q && !row.querySelector(".syn-input").value.toLowerCase().includes(q);
      });
    }

    function rowFor(group) {
      const row = el("div", "syn-row");
      row.dataset.id = group.id;
      const input = el("input", "syn-input");
      input.type = "text";
      input.value = group.terms.join(", ");
      input.setAttribute("aria-label", "동의어 표기");
      const badge = el("span", "syn-source syn-source--" + group.source, SOURCE_LABEL[group.source] || group.source);
      const save = button("저장", "btn-sm-syn");
      const del = button("삭제", "btn-sm-syn btn-sm-syn--danger");

      async function doSave() {
        try {
          const data = await post(cfg.saveUrl, { id: group.id, terms: input.value });
          upsert(data.group, data.merged);
          say(data.merged.length ? "저장했어요. 겹치는 동의어를 하나로 합쳤어요." : "저장했어요.");
        } catch (e) { say(e.message, true); }
      }
      save.addEventListener("click", doSave);
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); doSave(); } });
      del.addEventListener("click", async () => {
        if (!confirm(`"${input.value}" 동의어를 삭제할까요?\n도서 목록 검색과 챗봇 모두에서 빠집니다.`)) return;
        try {
          await post(cfg.deleteUrl.replace("/0/", `/${group.id}/`));
          row.remove();
          updateCount();
          say("삭제했어요.");
        } catch (e) { say(e.message, true); }
      });
      row.append(input, badge, save, del);
      return row;
    }

    function upsert(group, merged) {
      (merged || []).forEach((id) => list.querySelector(`.syn-row[data-id="${id}"]`)?.remove());
      const old = list.querySelector(`.syn-row[data-id="${group.id}"]`);
      const fresh = rowFor(group);
      if (old) old.replaceWith(fresh); else list.prepend(fresh);
      updateCount();
      applyFilter();
    }

    groups.forEach((g) => list.append(rowFor(g)));
    updateCount();

    // ── 추가 ──
    async function addTerms(terms, done) {
      try {
        const data = await post(cfg.saveUrl, { terms });
        upsert(data.group, data.merged);
        const typed = terms.split(",").filter((t) => t.trim()).length;
        say(data.merged.length || data.group.terms.length > typed ? "기존 동의어와 겹쳐 하나로 합쳤어요." : "추가했어요.");
        if (done) done();
      } catch (e) { say(e.message, true); }
    }
    addBtn.addEventListener("click", () => addTerms(addInput.value, () => { addInput.value = ""; }));
    addInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); addBtn.click(); }
    });
    filterInput?.addEventListener("input", applyFilter);
    filterInput?.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });

    // ── AI 추천 (도서 폼 값 기준, 저장은 사용자가 골라서) ──
    suggestBtn?.addEventListener("click", async () => {
      const val = (id) => document.getElementById(id)?.value || "";
      suggestBtn.disabled = true;
      say("AI가 이 책의 기술 용어를 찾는 중…");
      try {
        const data = await post(cfg.suggestUrl, { title: val("title"), subtitle: val("subtitle"), description: val("description") });
        suggestBox.textContent = "";
        if (!data.groups.length) {
          suggestBox.hidden = true;
          say("새로 추가할 동의어가 없어요.");
          return;
        }
        suggestBox.append(el("p", "syn-suggest-title", "AI 추천 — 추가할 것만 고르세요"));
        data.groups.forEach((terms) => {
          const chip = el("div", "syn-chip");
          chip.append(el("span", null, terms.join(", ")));
          const b = button("추가", "btn-sm-syn btn-sm-syn--primary");
          b.addEventListener("click", () => addTerms(terms.join(", "), () => chip.remove()));
          chip.append(b);
          suggestBox.append(chip);
        });
        suggestBox.hidden = false;
        say("");
      } catch (e) {
        say(e.message, true);
      } finally {
        suggestBtn.disabled = false;
      }
    });
  }

  document.querySelectorAll("[data-synonym-editor]").forEach(init);
})();
