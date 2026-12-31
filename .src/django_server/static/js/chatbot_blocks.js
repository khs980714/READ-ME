/* ============================================================
   READ:ME — AI 챗봇 응답 블록 렌더러 (docs/chatbot-design.md §7)
   - 서버가 보낸 봉투 {schema_version, intent, format, blocks[]}의 블록 type별로 컴포넌트를 그림
   - 보안: LLM이 쓴 문자열(reason, content 등)은 항상 textContent로만 넣고 innerHTML을 쓰지 않음.
           URL은 서버가 채운 book 객체의 값만 쓰며, 상대 경로·http(s)만 허용
   - 사용: ReadmeBlocks.render(envelope, container, { onSend(text), onFill(text) })
   ============================================================ */
(function () {
  "use strict";

  const SCHEMA = "rf-1";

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
    if (b.need) box.appendChild(el("p", "cb-clarify-need", "필요한 정보: " + b.need));
    box.appendChild(el("p", "cb-clarify-q", b.question || ""));
    box.appendChild(chips(b.options, ctx.onSend));                 // 누르면 바로 전송
    if ((b.examples || []).length) {                               // 누르면 입력창에 채우기만
      box.appendChild(el("p", "cb-clarify-hint", "이렇게 답해도 돼요"));
      box.appendChild(chips(b.examples, ctx.onFill, "cb-chips--examples"));
    }
    if (b.allow_free_text) box.appendChild(el("p", "cb-clarify-hint", b.hint || "직접 입력해도 돼요."));
    return box;
  }

  // 가로 카드: 표지 → 제목 → 저자·출판사 → 난이도·코드 → (extra) → 추천 이유 → 상세 보기 버튼
  // extra: 카드 본문에 덧붙일 노드 배열 (예: 목차 일치 줄), cls: 카드 변형 클래스
  // ※ items.map(slideCard)처럼 넘기면 배열 순번이 extra로 들어가므로 항상 화살표 함수로 감싸서 호출
  function slideCard(ref, extra, cls) {
    const book = (ref && ref.book) || {};
    if (!Array.isArray(extra)) extra = [];
    if (typeof cls !== "string") cls = "";
    const card = el("article", "cb-slide" + (cls ? " " + cls : ""));
    const cover = el("div", "cb-slide-cover");
    cover.appendChild(thumb(book, "cb-slide-thumb"));
    card.appendChild(cover);
    const body = el("div", "cb-slide-body");
    body.appendChild(link(book.detail_url, "cb-slide-title", book.title || "도서"));
    // 저자·출판사는 각각 한 줄, 넘치면 말줄임 (전체 문구는 title 툴팁)
    [book.author, book.publisher].filter(Boolean).forEach((v) => {
      const p = el("p", "cb-book-meta cb-slide-meta", v);
      p.title = v;
      body.appendChild(p);
    });
    body.appendChild(infoRow(book));
    extra.forEach((n) => n && body.appendChild(n));
    if (ref.reason) body.appendChild(el("p", "cb-slide-reason", ref.reason));
    card.appendChild(body);
    const url = safeUrl(book.detail_url);
    if (url) card.appendChild(link(url, "cb-slide-action", "상세 보기"));
    return card;
  }

  /** 가로 캐러셀: 터치는 기본 스크롤, 마우스는 드래그, 좌우 화살표는 한 화면씩 이동 */
  function carousel(nodes) {
    const wrap = el("div", "cb-carousel");
    const track = el("div", "cb-carousel-track");
    nodes.forEach((n) => track.appendChild(n));
    const prev = el("button", "cb-carousel-nav cb-carousel-nav--prev");
    const next = el("button", "cb-carousel-nav cb-carousel-nav--next");
    [[prev, "이전 도서", -1], [next, "다음 도서", 1]].forEach(([btn, label, dir]) => {
      btn.type = "button";
      btn.setAttribute("aria-label", label);
      btn.addEventListener("click", () => {
        track.scrollBy({ left: dir * track.clientWidth * 0.85, behavior: "smooth" });
      });
    });
    wrap.append(track, prev, next);

    function update() {
      const max = track.scrollWidth - track.clientWidth;
      prev.hidden = track.scrollLeft <= 2;
      next.hidden = track.scrollLeft >= max - 2;
    }
    track.addEventListener("scroll", update, { passive: true });
    if (window.ResizeObserver) new ResizeObserver(update).observe(track);
    requestAnimationFrame(update);

    // 마우스 드래그 (터치·펜은 브라우저 기본 스크롤에 맡김)
    let startX = 0, startLeft = 0, dragging = false, moved = false;
    track.addEventListener("pointerdown", (e) => {
      if (e.pointerType !== "mouse" || e.button !== 0) return;
      dragging = true; moved = false;
      startX = e.clientX; startLeft = track.scrollLeft;
    });
    track.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const dx = e.clientX - startX;
      if (!moved && Math.abs(dx) > 5) {
        moved = true;
        track.setPointerCapture(e.pointerId);
        track.classList.add("is-dragging");
      }
      if (moved) track.scrollLeft = startLeft - dx;
    });
    function endDrag() {
      if (!dragging) return;
      dragging = false;
      track.classList.remove("is-dragging");
    }
    track.addEventListener("pointerup", endDrag);
    track.addEventListener("pointercancel", endDrag);
    // 드래그 직후의 클릭(링크 이동)은 무시
    track.addEventListener("click", (e) => {
      if (moved) { e.preventDefault(); e.stopPropagation(); moved = false; }
    }, true);
    track.addEventListener("dragstart", (e) => e.preventDefault());
    return wrap;
  }

  function renderBookCards(b) {
    const box = el("div", "cb-cards-block");
    if (b.title) box.appendChild(el("p", "cb-panel-title", b.title));
    box.appendChild(carousel((b.items || []).map((ref) => slideCard(ref))));
    return box;
  }

  // keyword_search 결과: 서버가 고른 도서 전체를 카드 캐러셀로 (추천 이유 없음)
  function renderBookTable(b) {
    const box = el("div", "cb-cards-block");
    const rows = (b.rows || []).filter((r) => r.book);
    box.appendChild(carousel(rows.map((r) => slideCard({ book: r.book }))));
    if (b.more_url) box.appendChild(link(b.more_url, "cb-link-btn", "도서 목록에서 더 보기 →"));
    return box;
  }

  // 넓은 질문: 갈래별 묶음 (이름 · 종 수 · 카드 캐러셀 · 묶음마다 더 보기)
  function renderBookGroups(b) {
    const box = el("div", "cb-cards-block cb-levels");
    (b.groups || []).forEach((g) => {
      const rows = (g.rows || []).filter((r) => r.book);
      if (!rows.length) return;
      const group = el("section", "cb-level-group");
      const head = el("div", "cb-level-head");
      head.appendChild(el("span", "cb-group-name", g.label));
      head.appendChild(el("span", "cb-level-tip", g.total + "종"));
      group.appendChild(head);
      group.appendChild(carousel(rows.map((r) => slideCard({ book: r.book }))));
      if (g.more_url) group.appendChild(link(g.more_url, "cb-link-btn", "도서 목록에서 더 보기 →"));
      box.appendChild(group);
    });
    return box;
  }

  // 수준별 추천: 순서 번호 없이 난이도별 묶음(배지 · 한 줄 설명 · 카드 캐러셀). 단계 번호는 로드맵에만
  function renderLadder(b) {
    const box = el("div", "cb-cards-block cb-levels");
    if (b.topic) box.appendChild(el("p", "cb-panel-title", b.topic));
    (b.steps || []).forEach((s) => {
      const group = el("section", "cb-level-group");
      const head = el("div", "cb-level-head");
      const badge = diffBadge(s.level);
      if (badge) head.appendChild(badge);
      if (s.tip) head.appendChild(el("span", "cb-level-tip", s.tip));
      group.appendChild(head);
      group.appendChild(carousel((s.items || []).map((ref) => slideCard(ref))));
      box.appendChild(group);
    });
    return box;
  }

  // 로드맵: 번호 붙은 세로 단계 + 단계마다 도서 추천과 같은 카드 캐러셀
  function renderRoadmap(b) {
    const stages = (b.stages || []).filter((s) => (s.items || []).length);
    const total = stages.reduce((n, s) => n + s.items.length, 0);
    const box = panel("cb-roadmap");
    const head = el("div", "cb-roadmap-head");
    head.appendChild(el("p", "cb-roadmap-target", b.target || "추천 학습 순서"));
    head.appendChild(el("span", "cb-roadmap-count", stages.length + "단계 · 책 " + total + "권"));
    box.appendChild(head);

    const ol = el("ol", "cb-steps");
    stages.forEach((s, i) => {
      const li = el("li", "cb-step");
      li.appendChild(el("span", "cb-step-dot", String(i + 1)));
      const body = el("div", "cb-step-body");
      const top = el("div", "cb-step-head");
      top.appendChild(el("span", "cb-step-title", s.title));
      body.appendChild(top);
      if (s.goal) body.appendChild(el("p", "cb-step-sub", s.goal));
      // 단계 도서는 도서 추천(book_cards)과 같은 카드 캐러셀
      const list = el("div", "cb-cards-block cb-roadmap-books");
      list.appendChild(carousel(s.items.map((ref) => slideCard(ref))));
      body.appendChild(list);
      li.appendChild(body);
      ol.appendChild(li);
    });
    box.appendChild(ol);
    return box;
  }

  function renderCertKit(b) {
    const box = panel("cb-cert");
    box.appendChild(el("p", "cb-panel-title", b.exam || "자격증"));
    const sections = b.sections || [];
    const tabs = el("div", "cb-tabs");
    tabs.setAttribute("role", "tablist");
    const tabPanel = el("div", "cb-cert-panel");
    function show(i) {
      tabs.querySelectorAll(".cb-tab").forEach((t, j) => t.setAttribute("aria-selected", String(i === j)));
      tabPanel.textContent = "";
      tabPanel.appendChild(carousel((sections[i].items || []).map((ref) => slideCard(ref))));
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
      if (set.note) s.appendChild(el("p", "cb-set-note", set.note));
      s.appendChild(carousel((set.books || []).map((bk) => slideCard({ book: bk }))));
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

  // 목차 일치: 도서 카드 캐러셀 — 카드마다 일치한 목차 줄(주제어 강조)과 이유
  function renderTocMatch(b) {
    const box = el("div", "cb-cards-block cb-tocmatch");
    const terms = (b.query_topic || "").split(/\s+/);
    if (b.query_topic) box.appendChild(el("p", "cb-panel-title", "목차에서 찾은 \"" + b.query_topic + "\""));
    const cards = (b.matches || []).filter((m) => m.book).map((m) => {
      const ul = el("ul", "cb-tocmatch-chapters");
      (m.chapters || []).forEach((c) => {
        const li = el("li");
        li.title = c;
        li.appendChild(highlighted(c, terms));
        ul.appendChild(li);
      });
      return slideCard({ book: m.book, reason: m.why }, [ul], "cb-slide--toc");
    });
    box.appendChild(carousel(cards));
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
    book_groups: renderBookGroups,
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
