/* ============================================================
   READ:ME — AI 챗봇
   - 채팅 세션/메시지는 서버(DB)에 저장 (/chat/api/...)
     · 로그인: 계정 기준, 마지막 대화 후 6개월 보존
     · 비로그인: 익명 쿠키 기준, 마지막 대화 후 24시간 보존
   - 소유자당 세션 최대 N개 (서버가 409 session_limit 반환)
   - 응답은 FastAPI가 만든 블록 봉투 → chatbot_blocks.js(ReadmeBlocks)가 카드·표·로드맵으로 렌더링
   ============================================================ */
(function () {
  "use strict";

  const LEGACY_STORAGE_KEYS = ["readme_chatbot_sessions", "readme_chatbot_active"];
  const ACTIVE_KEY = "readme_chatbot_active";   // sessionStorage: 탭 안에서 마지막으로 보던 세션

  const layout = document.getElementById("cbLayout");
  const listEl = document.getElementById("cbSessionList");
  const emptyEl = document.getElementById("cbSessionEmpty");
  const countEl = document.getElementById("cbSessionCount");
  const noticeEl = document.getElementById("cbNotice");
  const messagesEl = document.getElementById("cbMessages");
  const welcomeEl = document.getElementById("cbWelcome");
  const form = document.getElementById("cbForm");
  const input = document.getElementById("cbInput");
  const sendBtn = document.getElementById("cbSend");

  const API_BASE = layout.dataset.apiBase;       // "/chat/api/sessions/"
  const CSRF = layout.dataset.csrf;

  let limit = parseInt(layout.dataset.limit, 10) || 5;
  let sessions = [];        // [{id, title, last_active_at}] — 최신순
  let activeId = null;
  let messages = [];        // 활성 세션의 [{role, content, envelope?}]
  let pending = false;

  // 이전 버전(localStorage 저장)의 잔여 데이터 정리 — 서버로 이관하지 않음
  // 새 챗봇 배포(2026-12-07) 후 한 달이면 대부분 정리됨 → 2027-01 이후 이 줄과 LEGACY_STORAGE_KEYS 삭제 (backlog.md)
  try { LEGACY_STORAGE_KEYS.forEach((k) => localStorage.removeItem(k)); } catch (e) { /* noop */ }

  // ── API ───────────────────────────────────────────────────
  async function api(path, options) {
    const opts = Object.assign({ credentials: "same-origin", headers: {} }, options || {});
    if (opts.method && opts.method !== "GET") {
      opts.headers["X-CSRFToken"] = CSRF;
      if (opts.body) opts.headers["Content-Type"] = "application/json";
    }
    const res = await fetch(API_BASE + path, opts);
    let data = null;
    if (res.status !== 204) {
      try { data = await res.json(); } catch (e) { data = null; }
    }
    return { ok: res.ok, status: res.status, data: data };
  }

  // ── 스트리밍 (개발자 페이지에서 켰을 때) ───────────────────
  const STREAMING = "streaming" in layout.dataset;
  const STAGE_LABELS = { analyze: "질문을 분석하고 있어요", search: "도서를 찾고 있어요", compose: "답변을 쓰고 있어요" };

  /** 메시지 전송 + SSE 수신. 진행 상황은 onEvent로 넘기고, 끝나면 api()와 같은 모양으로 반환 */
  async function sendStreaming(path, body, onEvent) {
    const res = await fetch(API_BASE + path, {
      method: "POST", credentials: "same-origin", body: JSON.stringify(body),
      headers: { "X-CSRFToken": CSRF, "Content-Type": "application/json", "Accept": "text/event-stream" },
    });
    if (!(res.headers.get("Content-Type") || "").includes("text/event-stream")) {
      let data = null;     // 시작 전 오류(사용량 초과 등)이거나 그 사이 스트리밍이 꺼짐 → 일반 JSON 응답
      try { data = await res.json(); } catch (e) { /* noop */ }
      return { ok: res.ok, status: res.status, data: data };
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) return { ok: false, status: 0, data: null };   // done 없이 끊김
      buffer += decoder.decode(chunk.value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop();
      for (const part of parts) {
        if (!part.startsWith("data: ")) continue;
        const event = JSON.parse(part.slice(6));
        if (event.type === "done") return { ok: true, status: 200, data: event };
        if (event.type === "error") return { ok: false, status: 502, data: event };
        onEvent(event);
      }
    }
  }

  function showProgress(bubble, event) {
    if (event.type === "text") {
      bubble.textContent = event.content;
    } else if (event.type === "stage") {
      let label = bubble.querySelector(".cb-stage");
      if (!label) {
        label = document.createElement("span");
        label.className = "cb-stage";
        bubble.appendChild(label);
      }
      label.textContent = STAGE_LABELS[event.stage] || "";
    }
    scrollToBottom();
  }

  function uuidv4() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
    return h.slice(0, 8) + "-" + h.slice(8, 12) + "-" + h.slice(12, 16) + "-" + h.slice(16, 20) + "-" + h.slice(20);
  }

  function rememberActive() {
    try {
      if (activeId) sessionStorage.setItem(ACTIVE_KEY, activeId);
      else sessionStorage.removeItem(ACTIVE_KEY);
    } catch (e) { /* noop */ }
  }

  // ── 안내 문구 ─────────────────────────────────────────────
  function showNotice(text) {
    noticeEl.textContent = text;
    noticeEl.hidden = false;
  }
  function hideNotice() {
    noticeEl.hidden = true;
    noticeEl.textContent = "";
  }
  function limitMessage() {
    return "채팅은 최대 " + limit + "개까지 만들 수 있어요. 기존 채팅을 삭제해 주세요.";
  }

  // ── 렌더링 ────────────────────────────────────────────────
  const TITLE_MAX = 50;
  const PENCIL_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';
  const TRASH_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
    '<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>' +
    '<path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';

  function renderSessions() {
    listEl.innerHTML = "";
    sessions.forEach((s) => {
      const li = document.createElement("li");
      li.className = "cb-session" + (s.id === activeId ? " active" : "");

      const titleBtn = document.createElement("button");
      titleBtn.type = "button";
      titleBtn.className = "cb-session-title";
      titleBtn.textContent = s.title || "새 채팅";
      titleBtn.title = s.title || "";
      titleBtn.addEventListener("click", () => selectSession(s.id));

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "cb-session-action cb-session-rename";
      editBtn.setAttribute("aria-label", "채팅 이름 변경");
      editBtn.title = "이름 변경";
      editBtn.innerHTML = PENCIL_SVG;
      editBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        startRename(li, s);
      });
      titleBtn.addEventListener("dblclick", (e) => {
        e.preventDefault();
        startRename(li, s);
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "cb-session-action cb-session-delete";
      delBtn.title = "삭제";
      delBtn.setAttribute("aria-label", "채팅 삭제");
      delBtn.innerHTML = TRASH_SVG;
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteSession(s.id);
      });

      li.append(titleBtn, editBtn, delBtn);
      listEl.appendChild(li);
    });
    emptyEl.hidden = sessions.length > 0;
    countEl.textContent = "(" + sessions.length + "/" + limit + ")";
  }

  function appendMessage(role, content) {
    const wrap = document.createElement("div");
    wrap.className = "cb-msg cb-msg--" + role;
    const bubble = document.createElement("div");
    bubble.className = "cb-bubble";
    bubble.textContent = content;
    wrap.appendChild(bubble);
    messagesEl.appendChild(wrap);
    return bubble;
  }

  /** assistant 응답: 블록 봉투가 있으면 블록으로, 없으면(옛 메시지) 평문 말풍선으로 */
  function fillAssistant(bubble, message) {
    if (message.envelope && window.ReadmeBlocks) {
      bubble.textContent = "";
      bubble.classList.add("cb-answer");
      window.ReadmeBlocks.render(message.envelope, bubble, { onSend: submitText, onFill: fillInput });
    } else {
      bubble.textContent = message.content || "";
    }
  }

  function renderMessages() {
    messagesEl.querySelectorAll(".cb-msg").forEach((el) => el.remove());
    welcomeEl.hidden = messages.length > 0;
    messages.forEach((m) => {
      const bubble = appendMessage(m.role, m.content);
      if (m.role === "assistant") fillAssistant(bubble, m);
    });
    updateClarify();
    scrollToBottom();
  }

  /** 되묻기 버튼은 마지막 응답일 때만. 지난 되묻기에 답하면 서버가 이전 질문과 이어 주지 못함 */
  function updateClarify() {
    const last = messagesEl.querySelector(".cb-msg:last-of-type");
    messagesEl.querySelectorAll(".cb-clarify button").forEach((btn) => {
      btn.disabled = pending || !last || !last.contains(btn);
    });
  }

  function scrollToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  // ── 세션 조작 ─────────────────────────────────────────────
  async function loadSessions() {
    const res = await api("");
    if (!res.ok || !res.data) {
      showNotice("채팅 목록을 불러오지 못했어요. 새로고침해 주세요.");
      return;
    }
    sessions = res.data.sessions;
    limit = res.data.limit || limit;
    renderSessions();
  }

  async function selectSession(id) {
    if (pending) return;
    hideNotice();
    const res = await api(id + "/");
    if (!res.ok) {
      // 만료(24시간/6개월)되었거나 삭제된 세션
      sessions = sessions.filter((s) => s.id !== id);
      if (activeId === id) activeId = null;
      messages = [];
      rememberActive();
      renderSessions();
      renderMessages();
      showNotice("채팅을 찾을 수 없어요. 보존 기간이 지나 삭제되었을 수 있어요.");
      return;
    }
    activeId = id;
    messages = res.data.messages;
    rememberActive();
    renderSessions();
    renderMessages();
    closeSidebar();
    input.focus();
  }

  function startNewChat() {
    if (pending) return;
    // 빈 세션은 만들지 않고, 첫 메시지 전송 시 서버에 생성
    activeId = null;
    messages = [];
    rememberActive();
    renderSessions();
    renderMessages();
    closeSidebar();
    if (sessions.length >= limit) showNotice(limitMessage());
    else hideNotice();
    input.focus();
  }

  async function deleteSession(id) {
    if (pending && id === activeId) return;
    const res = await api(id + "/", { method: "DELETE" });
    if (!res.ok && res.status !== 404) {
      showNotice("채팅을 삭제하지 못했어요. 잠시 후 다시 시도해 주세요.");
      return;
    }
    sessions = sessions.filter((s) => s.id !== id);
    if (id === activeId) {
      activeId = null;
      messages = [];
      rememberActive();
      renderMessages();
    }
    renderSessions();
    hideNotice();
  }

  // ── 이름 변경 (인라인 편집) ──────────────────────────────
  function startRename(li, session) {
    if (li.classList.contains("editing")) return;
    li.classList.add("editing");
    const original = session.title || "";
    const field = document.createElement("input");
    field.type = "text";
    field.className = "cb-session-input";
    field.value = original;
    field.maxLength = TITLE_MAX;
    field.setAttribute("aria-label", "채팅 이름");
    li.querySelector(".cb-session-title").replaceWith(field);
    field.focus();
    field.select();

    let finished = false;
    async function finish(save) {
      if (finished) return;
      finished = true;
      const title = field.value.replace(/\s+/g, " ").trim();
      if (!save || !title || title === original) {
        renderSessions();
        return;
      }
      field.disabled = true;
      const res = await api(session.id + "/", { method: "PATCH", body: JSON.stringify({ title: title }) });
      if (res.ok && res.data) {
        session.title = res.data.title;
        hideNotice();
      } else if (res.status === 404) {
        sessions = sessions.filter((x) => x.id !== session.id);
        showNotice("채팅을 찾을 수 없어요. 보존 기간이 지나 삭제되었을 수 있어요.");
      } else {
        showNotice((res.data && res.data.message) || "이름을 바꾸지 못했어요. 잠시 후 다시 시도해 주세요.");
      }
      renderSessions();
    }
    field.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    field.addEventListener("blur", () => finish(true));
    field.addEventListener("click", (e) => e.stopPropagation());
  }

  function upsertSession(s) {
    sessions = [s].concat(sessions.filter((x) => x.id !== s.id));
  }

  // ── 메시지 전송 ───────────────────────────────────────────
  async function sendMessage(text) {
    const isNew = !activeId;
    if (isNew && sessions.length >= limit) {
      showNotice(limitMessage());
      input.value = text;
      autoResize();
      updateSendState();
      return;
    }
    hideNotice();
    const sessionId = activeId || uuidv4();

    welcomeEl.hidden = true;
    const userWrap = appendMessage("user", text).parentElement;

    pending = true;
    updateSendState();
    updateClarify();
    const bubble = appendMessage("assistant", "");
    bubble.innerHTML = '<span class="cb-typing"><span></span><span></span><span></span></span>';
    scrollToBottom();

    let res;
    try {
      res = STREAMING
        ? await sendStreaming(sessionId + "/messages/", { message: text }, (event) => showProgress(bubble, event))
        : await api(sessionId + "/messages/", {
          method: "POST",
          body: JSON.stringify({ message: text }),
        });
    } catch (e) {
      res = { ok: false, status: 0, data: null };
    }

    pending = false;

    if (res.ok && res.data) {
      fillAssistant(bubble, res.data.reply);
      activeId = res.data.session.id;
      messages.push({ role: "user", content: text }, res.data.reply);
      upsertSession(res.data.session);
      rememberActive();
      renderSessions();
    } else {
      // 실패: 보낸 말풍선을 되돌리고 입력창에 원문 복구
      bubble.parentElement.remove();
      userWrap.remove();
      welcomeEl.hidden = messages.length > 0;
      input.value = text;
      autoResize();
      const err = res.data || {};
      if (err.error === "session_limit") {
        limit = err.limit || limit;
        showNotice(err.message || limitMessage());
        loadSessions();
      } else if (res.status === 404) {
        showNotice("채팅을 찾을 수 없어요. 새 채팅에서 다시 시도해 주세요.");
        loadSessions();
        activeId = null;
        messages = [];
        rememberActive();
      } else {
        showNotice(err.message || "메시지를 보내지 못했어요. 잠시 후 다시 시도해 주세요.");
      }
    }
    updateSendState();
    updateClarify();
    if (res.ok) scrollToMessage(bubble.parentElement);
    else scrollToBottom();
  }

  // 긴 응답(로드맵·표)은 맨 아래가 아니라 답변 시작 부분이 보이도록
  function scrollToMessage(node) {
    const top = node.offsetTop - messagesEl.offsetTop - 12;
    messagesEl.scrollTop = Math.max(0, Math.min(top, messagesEl.scrollHeight));
  }

  // 후속 질문 칩·되묻기 선택지 클릭 → 그대로 전송
  function submitText(text) {
    if (pending || !text) return;
    sendMessage(text);
  }

  // 되묻기 답변 예시 클릭 → 입력창에 채우기만 (고쳐서 보낼 수 있게)
  function fillInput(text) {
    if (pending || !text) return;
    input.value = text;
    autoResize();
    updateSendState();
    input.focus();
  }

  function updateSendState() {
    sendBtn.disabled = pending || input.value.trim() === "";
  }

  function autoResize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || pending) return;
    input.value = "";
    autoResize();
    sendMessage(text);
  });

  input.addEventListener("input", () => {
    autoResize();
    updateSendState();
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit();
    }
  });

  document.getElementById("cbNewChat").addEventListener("click", startNewChat);

  // ── 모바일 사이드바 ───────────────────────────────────────
  function openSidebar() { layout.classList.add("sidebar-open"); }
  function closeSidebar() { layout.classList.remove("sidebar-open"); }
  document.getElementById("cbSidebarOpen").addEventListener("click", openSidebar);
  document.getElementById("cbBackdrop").addEventListener("click", closeSidebar);

  // 모바일 스와이프: 왼→오 = 채팅 목록 열기, 오→왼 = 채팅 화면으로 (목록 닫기)
  (function () {
    const mobile = window.matchMedia("(max-width: 768px)");
    const MIN_DX = 60;          // 이만큼 이상 가로로 움직여야 스와이프로 인정
    let startX = 0, startY = 0, tracking = false;

    // 가로 스크롤이 되는 요소(코드 블록 등) 안에서 시작한 터치는 스크롤에 양보
    function inHorizontalScroller(el) {
      for (; el && el !== layout; el = el.parentElement) {
        const ox = getComputedStyle(el).overflowX;
        if ((ox === "auto" || ox === "scroll") && el.scrollWidth > el.clientWidth) return true;
      }
      return false;
    }

    layout.addEventListener("touchstart", (e) => {
      tracking = mobile.matches && e.touches.length === 1 && !inHorizontalScroller(e.target);
      if (!tracking) return;
      startX = e.touches[0].clientX;
      startY = e.touches[0].clientY;
    }, { passive: true });

    layout.addEventListener("touchend", (e) => {
      if (!tracking) return;
      tracking = false;
      const t = e.changedTouches[0];
      const dx = t.clientX - startX;
      const dy = t.clientY - startY;
      if (Math.abs(dx) < MIN_DX || Math.abs(dx) < Math.abs(dy) * 1.5) return;  // 세로 스크롤은 무시
      if (dx > 0) openSidebar();
      else closeSidebar();
    }, { passive: true });

    layout.addEventListener("touchcancel", () => { tracking = false; }, { passive: true });
  })();

  // ── 초기화 ────────────────────────────────────────────────
  (async function init() {
    renderSessions();
    renderMessages();
    await loadSessions();
    let saved = null;
    try { saved = sessionStorage.getItem(ACTIVE_KEY); } catch (e) { /* noop */ }
    if (saved && sessions.some((s) => s.id === saved)) await selectSession(saved);
    input.focus();
  })();
})();
