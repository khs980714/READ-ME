/* ============================================================
   READ:ME — AI 챗봇
   - 채팅 세션/메시지는 서버(DB)에 저장 (/chat/api/...)
     · 로그인: 계정 기준, 마지막 대화 후 6개월 보존
     · 비로그인: 익명 쿠키 기준, 마지막 대화 후 24시간 보존
   - 소유자당 세션 최대 N개 (서버가 409 session_limit 반환)
   - 응답은 LLM 연동 전까지 서버의 고정 문구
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
  let messages = [];        // 활성 세션의 [{role, content}]
  let pending = false;

  // 이전 버전(localStorage 저장)의 잔여 데이터 정리 — 서버로 이관하지 않음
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

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "cb-session-delete";
      delBtn.setAttribute("aria-label", "채팅 삭제");
      delBtn.innerHTML = TRASH_SVG;
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteSession(s.id);
      });

      li.append(titleBtn, delBtn);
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

  function renderMessages() {
    messagesEl.querySelectorAll(".cb-msg").forEach((el) => el.remove());
    welcomeEl.hidden = messages.length > 0;
    messages.forEach((m) => appendMessage(m.role, m.content));
    scrollToBottom();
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
    const bubble = appendMessage("assistant", "");
    bubble.innerHTML = '<span class="cb-typing"><span></span><span></span><span></span></span>';
    scrollToBottom();

    let res;
    try {
      res = await api(sessionId + "/messages/", {
        method: "POST",
        body: JSON.stringify({ message: text }),
      });
    } catch (e) {
      res = { ok: false, status: 0, data: null };
    }

    pending = false;

    if (res.ok && res.data) {
      bubble.textContent = res.data.reply.content;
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
    scrollToBottom();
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
