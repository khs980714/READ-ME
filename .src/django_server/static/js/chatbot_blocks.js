/* ============================================================
   READ:ME — AI 챗봇 응답 블록 렌더러 (workspace/1207_chatbot.md §7)
   - 서버가 보낸 봉투 {schema_version, intent, format, blocks[]}의 블록 type별로 컴포넌트를 그림
   - 보안: LLM이 쓴 문자열(reason, content 등)은 항상 textContent로만 넣고 innerHTML을 쓰지 않음.
           URL은 서버가 채운 book 객체의 값만 쓰며, 상대 경로·http(s)만 허용
   - 사용: ReadmeBlocks.render(envelope, container, { onSend(text) })
   ============================================================ */
(function () {
  "use strict";

  const SCHEMA = "rf-1";
  const CARD_VISIBLE = 3;      // 추천 카드 최대 노출 수 (초과분은 "더보기" 모달)
  const TABLE_VISIBLE = 10;

  // ── DOM 헬퍼 ──────────────────────────────────────────────
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null && text !== "") node.textContent = String(text);
    return node;
  }

  function safeUrl(url) {
    if (typeof url !== "string" || !url) return "";
    if (url.startsWith("/") && !url.startsWith("//")) return url;
    try {
      const u = new URL(url);
      return u.protocol === "https:" || u.protocol === "http:" ? u.href : "";
    } catch (e) {
      return "";
    }
  }

  function link(href, cls, text) {
    const url = safeUrl(href);
    const a = el(url ? "a" : "span", cls, text);
    if (url) a.href = url;
    return a;
  }

  function thumb(book, cls) {
    const box = el("div", cls);
    const src = safeUrl(book && book.thumbnail);
    if (src) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = "";
      img.loading = "lazy";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("error", () => img.remove());
      box.appendChild(img);
    }
    return box;
  }

  function diffBadge(level) {
    return level ? el("span", "cb-diff cb-diff--" + level, level) : null;
  }

  function copiesText(book) {
    const parts = [];
    if (book.code_label) parts.push(book.code_label);
    if (book.copies) parts.push(book.copies + "권 비치");
    return parts.join(" · ");
  }

  /** 문자열을 terms 기준으로 나눠 일치 부분만 <mark> (textContent 조립, HTML 해석 없음) */
  function highlighted(text, terms) {
    const frag = document.createDocumentFragment();
    const words = (terms || []).filter((t) => t && t.length >= 2);
    if (!words.length) { frag.appendChild(document.createTextNode(text)); return frag; }
    const esc = words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const re = new RegExp("(" + esc.join("|") + ")", "gi");
    text.split(re).forEach((part, i) => {
      if (!part) return;
      frag.appendChild(i % 2 ? el("mark", null, part) : document.createTextNode(part));
    });
    return frag;
  }

  // ── 도서 카드 ─────────────────────────────────────────────
  function infoRow(book) {
    const row = el("p", "cb-book-info");
    const d = diffBadge(book.difficulty);
    if (d) row.appendChild(d);
    const copies = copiesText(book);
    if (copies) row.appendChild(el("span", "cb-book-code", copies));
    return row;
  }

  function bookCard(ref) {
    const book = ref.book || {};
    const card = el("article", "cb-book");
    card.appendChild(thumb(book, "cb-thumb"));
    const body = el("div", "cb-book-body");
    const head = el("div", "cb-book-head");
    head.appendChild(link(book.detail_url, "cb-book-title", book.title || "도서"));
    if (ref.highlight) head.appendChild(el("span", "cb-pill", ref.highlight));
    body.appendChild(head);
    const meta = [book.author, book.publisher].filter(Boolean).join(" · ");
    if (meta) body.appendChild(el("p", "cb-book-meta", meta));
    body.appendChild(infoRow(book));
    if (ref.reason) body.appendChild(el("p", "cb-book-reason", ref.reason));
    card.appendChild(body);
    return card;
  }

  function miniCard(ref) {
    const book = ref.book || {};
    const row = el("div", "cb-book cb-book--mini");
    row.appendChild(thumb(book, "cb-thumb cb-thumb--sm"));
    const body = el("div", "cb-book-body");
    body.appendChild(link(book.detail_url, "cb-book-title", book.title || "도서"));
    body.appendChild(infoRow(book));
    if (ref.reason) body.appendChild(el("p", "cb-book-reason", ref.reason));
    row.appendChild(body);
    return row;
  }

  function panel(cls) { return el("div", "cb-panel" + (cls ? " " + cls : "")); }

  function openModal(title, items) {
    const overlay = el("div", "cb-modal");
    const dialog = el("div", "cb-modal-dialog");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    const head = el("div", "cb-modal-head");
    head.appendChild(el("h3", null, title));
    const close = el("button", "cb-modal-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "닫기");
    head.appendChild(close);
    const list = el("div", "cb-modal-list cb-list");
    items.forEach((ref) => list.appendChild(bookCard(ref)));
    dialog.append(head, list);
    overlay.appendChild(dialog);
    function onKey(e) { if (e.key === "Escape") done(); }
    function done() { overlay.remove(); document.removeEventListener("keydown", onKey); }
    overlay.addEventListener("click", (e) => { if (e.target === overlay) done(); });
    close.addEventListener("click", done);
    document.addEventListener("keydown", onKey);
    document.body.appendChild(overlay);
    close.focus();
  }

  // ── 블록 렌더러 ───────────────────────────────────────────
  function renderText(b) { return el("p", "cb-text", b.content || ""); }

  function renderNotice(b) {
    return el("div", "cb-note cb-note--" + (b.level === "warn" ? "warn" : "info"), b.content || "");
  }

  function chips(list, onSend, cls) {
    const wrap = el("div", "cb-chips" + (cls ? " " + cls : ""));
    (list || []).forEach((text) => {
      const btn = el("button", "cb-chip", text);
      btn.type = "button";
      btn.addEventListener("click", () => onSend && onSend(text));
      wrap.appendChild(btn);
    });
    return wrap;
  }

  function renderFollowups(b, ctx) { return chips(b.suggestions, ctx.onSend, "cb-chips--followups"); }

  function renderClarify(b, ctx) {
    const box = el("div", "cb-clarify");
    box.appendChild(el("p", "cb-clarify-q", b.question || ""));
    box.appendChild(chips(b.options, ctx.onSend));
    if (b.allow_free_text) box.appendChild(el("p", "cb-clarify-hint", "직접 입력해도 돼요."));
    return box;
  }

  function renderBookCards(b) {
    const box = panel("cb-cards-block");
    const items = b.items || [];
    if (b.title) box.appendChild(el("p", "cb-panel-title", b.title));
    const list = el("div", "cb-list");
    items.slice(0, CARD_VISIBLE).forEach((ref) => list.appendChild(bookCard(ref)));
    box.appendChild(list);
    if (items.length > CARD_VISIBLE) {
      const more = el("button", "cb-link-btn", "더보기 · 전체 " + items.length + "권");
      more.type = "button";
      more.addEventListener("click", () => openModal(b.title || "추천 도서", items));
      box.appendChild(more);
    }
    return box;
  }

  const TABLE_COLUMNS = [
    { label: "코드", get: (bk) => bk.code_label || "" },
    { label: "도서명", get: (bk) => bk.title || "", link: true },
    { label: "난이도", get: (bk) => bk.difficulty || "", order: ["입문", "초급", "중급", "고급"] },
    { label: "카테고리", get: (bk) => (bk.categories || []).join(", ") },
    { label: "권수", get: (bk) => bk.copies || 0, numeric: true },
  ];

  function renderBookTable(b) {
    const box = panel("cb-table-block");
    const rows = (b.rows || []).filter((r) => r.book);
    const wrap = el("div", "cb-table-wrap");
    const table = el("table", "cb-table");
    const thead = el("thead");
    const hr = el("tr");
    const tbody = el("tbody");
    let sortCol = -1, asc = true, expanded = false;

    function draw() {
      tbody.textContent = "";
      let list = rows.slice();
      if (sortCol >= 0) {
        const c = TABLE_COLUMNS[sortCol];
        const key = (r) => {
          const v = c.get(r.book);
          return c.order ? (c.order.indexOf(v) + 1 || 99) : v;
        };
        list.sort((x, y) => {
          const a = key(x), z = key(y);
          const r = typeof a === "number" ? a - z : String(a).localeCompare(String(z), "ko");
          return asc ? r : -r;
        });
      }
      (expanded ? list : list.slice(0, TABLE_VISIBLE)).forEach((r) => {
        const tr = el("tr");
        TABLE_COLUMNS.forEach((c) => {
          const td = el("td");
          if (c.link) td.appendChild(link(r.book.detail_url, "cb-table-link", c.get(r.book)));
          else td.textContent = c.get(r.book);
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
    }

    TABLE_COLUMNS.forEach((c, i) => {
      const th = el("th");
      const btn = el("button", "cb-th-btn", c.label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        asc = sortCol === i ? !asc : true;
        sortCol = i;
        hr.querySelectorAll("th").forEach((x) => x.removeAttribute("aria-sort"));
        th.setAttribute("aria-sort", asc ? "ascending" : "descending");
        draw();
      });
      th.appendChild(btn);
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    table.append(thead, tbody);
    wrap.appendChild(table);
    box.appendChild(wrap);
    draw();

    const foot = el("div", "cb-table-foot");
    if (rows.length > TABLE_VISIBLE) {
      const more = el("button", "cb-link-btn", "모두 펼치기 · " + rows.length + "종");
      more.type = "button";
      more.addEventListener("click", () => { expanded = true; more.remove(); draw(); });
      foot.appendChild(more);
    }
    if (b.more_url) foot.appendChild(link(b.more_url, "cb-link-btn", "도서 목록에서 보기 →"));
    if (foot.childNodes.length) box.appendChild(foot);
    return box;
  }

  function stepper(title, steps) {
    const box = panel("cb-stepper");
    if (title) box.appendChild(el("p", "cb-panel-title", title));
    const ol = el("ol", "cb-steps");
    steps.forEach((st, i) => {
      const li = el("li", "cb-step");
      li.appendChild(el("span", "cb-step-dot", String(i + 1)));
      const body = el("div", "cb-step-body");
      const head = el("div", "cb-step-head");
      if (st.badge) head.appendChild(st.badge);
      if (st.title) head.appendChild(el("span", "cb-step-title", st.title));
      body.appendChild(head);
      if (st.sub) body.appendChild(el("p", "cb-step-sub", st.sub));
      const list = el("div", "cb-list cb-list--plain");
      (st.items || []).forEach((ref) => list.appendChild(miniCard(ref)));
      body.appendChild(list);
      li.appendChild(body);
      ol.appendChild(li);
    });
    box.appendChild(ol);
    return box;
  }

  function renderLadder(b) {
    return stepper(b.topic, (b.steps || []).map((s) => ({ badge: diffBadge(s.level), sub: s.tip, items: s.items })));
  }

  function renderRoadmap(b) {
    return stepper(b.target, (b.stages || []).map((s) => ({ title: s.title, sub: s.goal, items: s.items })));
  }

  function renderCertKit(b) {
    const box = panel("cb-cert");
    box.appendChild(el("p", "cb-panel-title", b.exam || "자격증"));
    const sections = b.sections || [];
    const tabs = el("div", "cb-tabs");
    tabs.setAttribute("role", "tablist");
    const tabPanel = el("div", "cb-list cb-list--plain");
    function show(i) {
      tabs.querySelectorAll(".cb-tab").forEach((t, j) => t.setAttribute("aria-selected", String(i === j)));
      tabPanel.textContent = "";
      (sections[i].items || []).forEach((ref) => tabPanel.appendChild(miniCard(ref)));
    }
    sections.forEach((s, i) => {
      const t = el("button", "cb-tab", s.name);
      t.type = "button";
      t.setAttribute("role", "tab");
      t.addEventListener("click", () => show(i));
      tabs.appendChild(t);
    });
    if (sections.length > 1) box.appendChild(tabs);
    box.appendChild(tabPanel);
    if (sections.length) show(0);

    (b.sets || []).forEach((set) => {
      const s = el("div", "cb-set");
      s.appendChild(el("p", "cb-set-label", set.label));
      const ul = el("ul", "cb-set-list");
      (set.books || []).forEach((bk) => {
        const li = el("li");
        li.appendChild(link(bk.detail_url, null, bk.title));
        if (bk.code_label) li.appendChild(el("span", "cb-set-code", " · " + bk.code_label));
        ul.appendChild(li);
      });
      s.appendChild(ul);
      if (set.note) s.appendChild(el("p", "cb-set-note", set.note));
      box.appendChild(s);
    });
    (b.notes || []).forEach((n) => box.appendChild(el("p", "cb-note cb-note--warn", n)));
    return box;
  }

  function renderBookDetail(b) {
    const book = b.book || {};
    const box = panel("cb-detail");
    const head = el("div", "cb-detail-head");
    head.appendChild(thumb(book, "cb-detail-thumb"));
    const info = el("div", "cb-detail-info");
    info.appendChild(el("p", "cb-detail-title", book.title || ""));
    info.appendChild(el("p", "cb-book-meta", [book.author, book.publisher].filter(Boolean).join(" · ")));
    info.appendChild(infoRow(book));
    if (book.categories && book.categories.length) info.appendChild(el("p", "cb-book-meta", book.categories.join(" · ")));
    info.appendChild(link(book.detail_url, "cb-link-btn", "상세 페이지 →"));
    head.appendChild(info);
    box.appendChild(head);

    if (b.summary) box.appendChild(el("p", "cb-detail-summary", b.summary));
    if (b.target_reader && b.target_reader.length) {
      const ul = el("ul", "cb-detail-readers");
      b.target_reader.forEach((t) => ul.appendChild(el("li", null, t)));
      box.appendChild(el("p", "cb-detail-label", "이런 분께 맞아요"));
      box.appendChild(ul);
    }
    if (b.key_topics && b.key_topics.length) {
      const tagsBox = el("div", "cb-topics");
      b.key_topics.forEach((t) => tagsBox.appendChild(el("span", "cb-topic", "#" + t)));
      box.appendChild(tagsBox);
    }
    if (b.toc_highlights && b.toc_highlights.length) {
      const det = el("details", "cb-toc");
      det.appendChild(el("summary", null, "목차 미리보기"));
      const ul = el("ul");
      b.toc_highlights.forEach((t) => ul.appendChild(el("li", null, t)));
      det.appendChild(ul);
      box.appendChild(det);
    }
    return box;
  }

  function renderTocMatch(b) {
    const box = panel("cb-tocmatch");
    const terms = (b.query_topic || "").split(/\s+/);
    if (b.query_topic) box.appendChild(el("p", "cb-panel-title", "목차에서 찾은 \"" + b.query_topic + "\""));
    (b.matches || []).forEach((m) => {
      const item = el("div", "cb-tocmatch-item");
      item.appendChild(miniCard({ book: m.book }));
      const ul = el("ul", "cb-tocmatch-chapters");
      (m.chapters || []).forEach((c) => {
        const li = el("li");
        li.appendChild(highlighted(c, terms));
        ul.appendChild(li);
      });
      item.appendChild(ul);
      if (m.why) item.appendChild(el("p", "cb-book-reason cb-tocmatch-why", m.why));
      box.appendChild(item);
    });
    return box;
  }

  // 전체 목차: 장 단위 접기/펼치기 (모두 접힌 채 시작, 주제 강조 시 해당 장만 펼침)
  function renderTocFull(b) {
    const box = panel("cb-tocfull");
    if (b.book) box.appendChild(miniCard({ book: b.book }));
    const chapters = b.chapters || [];
    const terms = b.highlight || [];
    const re = terms.length
      ? new RegExp(terms.filter((t) => t && t.length >= 2).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "i")
      : null;
    const has = (t) => !!(re && t && re.test(t));
    const tools = el("div", "cb-tocfull-tools");
    const toggle = el("button", "cb-link-btn", "모두 펼치기");
    toggle.type = "button";
    tools.appendChild(toggle);
    const list = el("div", "cb-tocfull-list");
    chapters.forEach((ch) => {
      const sections = ch.sections || [];
      if (ch.kind === "part") {  // 부(PART) 제목: 장 묶음 머리글
        const h = el("p", "cb-tocfull-part");
        h.appendChild(highlighted(ch.title, terms));
        list.appendChild(h);
        return;
      }
      if (!ch.title) {  // 1장 앞의 서문·머리말 같은 줄
        const ul = el("ul", "cb-tocfull-items cb-tocfull-loose");
        sections.forEach((sec) => {
          if (sec.title) ul.appendChild(el("li", null, sec.title));
          (sec.items || []).forEach((it) => {
            const li = el("li");
            li.appendChild(highlighted(it, terms));
            ul.appendChild(li);
          });
        });
        list.appendChild(ul);
        return;
      }
      const hasBody = sections.some((s) => s.title || (s.items || []).length);
      if (!hasBody) {
        const flat = el("p", "cb-tocfull-chapter cb-tocfull-chapter--flat");
        flat.appendChild(highlighted(ch.title, terms));
        list.appendChild(flat);
        return;
      }
      const det = el("details", "cb-tocfull-item");
      const hit = has(ch.title) || sections.some((s) => has(s.title) || (s.items || []).some(has));
      det.open = !!(re && hit);
      const sum = el("summary", "cb-tocfull-chapter");
      sum.appendChild(highlighted(ch.title || "목차", terms));
      const n = sections.filter((s) => s.title).length;
      if (n) sum.appendChild(el("span", "cb-tocfull-count", n + "개 절"));
      det.appendChild(sum);
      sections.forEach((sec) => {
        const wrap = el("div", "cb-tocfull-section");
        if (sec.title) {
          const p = el("p", "cb-tocfull-sec-title");
          p.appendChild(highlighted(sec.title, terms));
          wrap.appendChild(p);
        }
        if ((sec.items || []).length) {
          const ul = el("ul", "cb-tocfull-items");
          sec.items.forEach((it) => {
            const li = el("li");
            li.appendChild(highlighted(it, terms));
            ul.appendChild(li);
          });
          wrap.appendChild(ul);
        }
        det.appendChild(wrap);
      });
      list.appendChild(det);
    });
    const all = () => list.querySelectorAll("details");
    function syncLabel() {
      const allOpen = Array.from(all()).every((d) => d.open);
      toggle.textContent = allOpen ? "모두 접기" : "모두 펼치기";
    }
    toggle.addEventListener("click", () => {
      const open = !Array.from(all()).every((d) => d.open);
      all().forEach((d) => { d.open = open; });
      syncLabel();
    });
    list.addEventListener("toggle", syncLabel, true);
    if (all().length > 1) box.appendChild(tools);
    box.appendChild(list);
    syncLabel();
    return box;
  }

  function renderComparison(b) {
    const box = panel("cb-compare");
    const books = b.books || [];
    const wrap = el("div", "cb-table-wrap");
    const table = el("table", "cb-table cb-compare-table");
    const thead = el("thead");
    const hr = el("tr");
    hr.appendChild(el("th"));
    books.forEach((bk) => {
      const th = el("th");
      th.appendChild(miniCard({ book: bk }));
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    const tbody = el("tbody");
    (b.criteria || []).forEach((c, i) => {
      const tr = el("tr");
      tr.appendChild(el("th", "cb-compare-criteria", c));
      const row = (b.cells || [])[i] || [];
      books.forEach((_, j) => tr.appendChild(el("td", null, row[j] || "")));
      tbody.appendChild(tr);
    });
    table.append(thead, tbody);
    wrap.appendChild(table);
    box.appendChild(wrap);
    if (b.verdict) box.appendChild(el("p", "cb-verdict", b.verdict));
    return box;
  }

  const RENDERERS = {
    text: renderText,
    notice: renderNotice,
    followups: renderFollowups,
    clarify: renderClarify,
    book_cards: renderBookCards,
    book_table: renderBookTable,
    level_ladder: renderLadder,
    roadmap: renderRoadmap,
    cert_kit: renderCertKit,
    book_detail: renderBookDetail,
    toc_match: renderTocMatch,
    toc_full: renderTocFull,
    comparison: renderComparison,
  };

  function render(envelope, container, ctx) {
    ctx = ctx || {};
    const blocks = (envelope && Array.isArray(envelope.blocks)) ? envelope.blocks : [];
    if (!envelope || envelope.schema_version !== SCHEMA) {
      // 모르는 스키마 버전 → 텍스트성 내용만 표시
      blocks.forEach((b) => { if (b && b.content) container.appendChild(renderText(b)); });
      return;
    }
    blocks.forEach((b) => {
      if (!b || typeof b !== "object") return;
      const fn = RENDERERS[b.type];
      try {
        // 모르는 타입은 버리지 않고 content가 있으면 텍스트로
        const node = fn ? fn(b, ctx) : (b.content ? renderText(b) : null);
        if (node) container.appendChild(node);
      } catch (e) {
        if (window.console) console.error("[chatbot] 블록 렌더링 실패", b.type, e);
      }
    });
  }

  window.ReadmeBlocks = { render: render };
})();
