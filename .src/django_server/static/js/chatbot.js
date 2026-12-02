/* ============================================================
   READ:ME — AI 챗봇 (프로토타입)
   - 채팅 세션/메시지는 localStorage에 저장
   - 어떤 메시지에도 "안녕하세요."로 응답
   ============================================================ */
(function () {
  "use strict";

  const STORAGE_KEY = "readme_chatbot_sessions";
  const ACTIVE_KEY = "readme_chatbot_active";
  const PROTOTYPE_REPLY = "안녕하세요.";
  const TITLE_MAX = 30;

  const layout = document.getElementById("cbLayout");
  const listEl = document.getElementById("cbSessionList");
  const emptyEl = document.getElementById("cbSessionEmpty");
  const messagesEl = document.getElementById("cbMessages");
  const welcomeEl = document.getElementById("cbWelcome");
  const form = document.getElementById("cbForm");
  const input = document.getElementById("cbInput");
  const sendBtn = document.getElementById("cbSend");

  // ── 저장소 ────────────────────────────────────────────────
  function load(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) {
      return fallback;
    }
  }
  function save() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(sessions));
      if (activeId) localStorage.setItem(ACTIVE_KEY, activeId);
      else localStorage.removeItem(ACTIVE_KEY);
    } catch (e) { /* 저장 불가 환경(시크릿 모드 등)은 메모리로만 동작 */ }
  }

  let sessions = load(STORAGE_KEY, []);       // [{id, title, messages:[{role, content}], updatedAt}]
  let activeId = null;
  try { activeId = localStorage.getItem(ACTIVE_KEY); } catch (e) { /* noop */ }
  if (!sessions.some((s) => s.id === activeId)) activeId = null;
  let pending = false;

  function newId() {
    return (window.crypto && crypto.randomUUID)
      ? crypto.randomUUID()
      : Date.now().toString(36) + Math.random().toString(36).slice(2);
  }
  function activeSession() {
    return sessions.find((s) => s.id === activeId) || null;
  }

  // ── 렌더링 ────────────────────────────────────────────────
  const TRASH_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
    '<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>' +
    '<path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';

  function renderSessions() {
    listEl.innerHTML = "";
    const sorted = [...sessions].sort((a, b) => b.updatedAt - a.updatedAt);
    sorted.forEach((s) => {
      const li = document.createElement("li");
      li.className = "cb-session" + (s.id === activeId ? " active" : "");

      const titleBtn = document.createElement("button");
      titleBtn.type = "button";
      titleBtn.className = "cb-session-title";
      titleBtn.textContent = s.title;
      titleBtn.title = s.title;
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
    const s = activeSession();
    const msgs = s ? s.messages : [];
    welcomeEl.hidden = msgs.length > 0;
    msgs.forEach((m) => appendMessage(m.role, m.content));
    scrollToBottom();
  }

  function scrollToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  // ── 세션 조작 ─────────────────────────────────────────────
  function selectSession(id) {
    if (pending) return;
    activeId = id;
    save();
    renderSessions();
    renderMessages();
    closeSidebar();
    input.focus();
  }

  function startNewChat() {
    if (pending) return;
    // 빈 세션은 목록에 만들지 않고, 첫 메시지 전송 시 생성
    activeId = null;
    save();
    renderSessions();
    renderMessages();
    closeSidebar();
    input.focus();
  }

  function deleteSession(id) {
    if (pending && id === activeId) return;
    sessions = sessions.filter((s) => s.id !== id);
    if (id === activeId) activeId = null;
    save();
    renderSessions();
    renderMessages();
  }

  // ── 메시지 전송 ───────────────────────────────────────────
  function sendMessage(text) {
    let s = activeSession();
    if (!s) {
      s = {
        id: newId(),
        title: text.length > TITLE_MAX ? text.slice(0, TITLE_MAX) + "…" : text,
        messages: [],
        updatedAt: Date.now(),
      };
      sessions.push(s);
      activeId = s.id;
    }
    s.messages.push({ role: "user", content: text });
    s.updatedAt = Date.now();
    save();
    renderSessions();

    welcomeEl.hidden = true;
    appendMessage("user", text);

    // 응답 대기 표시 (프로토타입: 고정 응답)
    pending = true;
    updateSendState();
    const bubble = appendMessage("assistant", "");
    bubble.innerHTML = '<span class="cb-typing"><span></span><span></span><span></span></span>';
    scrollToBottom();

    const sessionId = s.id;
    setTimeout(() => {
      bubble.textContent = PROTOTYPE_REPLY;
      const target = sessions.find((x) => x.id === sessionId);
      if (target) {
        target.messages.push({ role: "assistant", content: PROTOTYPE_REPLY });
        target.updatedAt = Date.now();
        save();
      }
      pending = false;
      updateSendState();
      scrollToBottom();
    }, 500);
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
  document.getElementById("cbSidebarClose").addEventListener("click", closeSidebar);
  document.getElementById("cbBackdrop").addEventListener("click", closeSidebar);

  // ── 초기화 ────────────────────────────────────────────────
  renderSessions();
  renderMessages();
  input.focus();
})();
