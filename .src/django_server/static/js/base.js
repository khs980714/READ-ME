/* 모든 화면 공통 (templates/base.html 끝에서 로드).
 * 각 부분은 해당 요소가 없으면 아무것도 하지 않음 (챗봇 화면은 네비·맨 위로 버튼이 없음).
 */

/* 좁은 화면에서 로그인 영역이 메뉴 아래 줄로 내려가면 두 줄 모두 가운데 정렬 */
(function () {
  const inner = document.querySelector(".navbar-inner");
  const links = inner && inner.querySelector(".nav-links");
  const right = inner && inner.querySelector(".nav-right");
  if (!links || !right) return;
  function sync() {
    inner.classList.remove("is-wrapped");
    inner.classList.toggle("is-wrapped", right.offsetTop > links.offsetTop);
  }
  new ResizeObserver(sync).observe(inner);
  sync();
})();

/* 유휴 타임아웃: 관리자 로그인 시 #idleModal이 있음 → 시간이 지나면 관리자 로그인만 해제 */
(function () {
  const modal = document.getElementById("idleModal");
  if (!modal) return;   // 관리자 로그인 상태에서만 있음
  const IDLE_TIMEOUT_MS = parseInt(modal.dataset.timeoutMs, 10);
  const WARNING_BEFORE_MS = 120000;  // 2분 전 경고
  const LOGOUT_URL = modal.dataset.logoutUrl;
  const CSRF = modal.dataset.csrf;

  let idleTimer = null;
  let warnTimer = null;
  let countdownInterval = null;
  const countdownEl = document.getElementById("idleCountdown");

  function doLogout() {
    const form = document.createElement("form");
    form.method = "POST";
    form.action = LOGOUT_URL;
    const csrf = document.createElement("input");
    csrf.type = "hidden";
    csrf.name = "csrfmiddlewaretoken";
    csrf.value = CSRF;
    form.appendChild(csrf);
    document.body.appendChild(form);
    form.submit();
  }

  function showWarning() {
    modal.classList.add("show");
    let secs = Math.round(WARNING_BEFORE_MS / 1000);
    countdownEl.textContent = Math.ceil(secs / 60);
    countdownInterval = setInterval(() => {
      secs -= 1;
      countdownEl.textContent = Math.ceil(secs / 60) || "< 1";
      if (secs <= 0) clearInterval(countdownInterval);
    }, 1000);
  }

  function hideWarning() {
    modal.classList.remove("show");
    if (countdownInterval) { clearInterval(countdownInterval); countdownInterval = null; }
  }

  function resetIdle() {
    hideWarning();
    clearTimeout(idleTimer);
    clearTimeout(warnTimer);
    warnTimer  = setTimeout(showWarning, IDLE_TIMEOUT_MS - WARNING_BEFORE_MS);
    idleTimer  = setTimeout(doLogout,    IDLE_TIMEOUT_MS);
  }

  document.getElementById("idleContinue").addEventListener("click", resetIdle);

  ["mousemove", "mousedown", "keypress", "touchstart", "scroll", "click"].forEach(evt => {
    document.addEventListener(evt, () => {
      if (!modal.classList.contains("show")) resetIdle();
    }, { passive: true });
  });

  resetIdle();
})();

/* 맨 위로 버튼 */
(function () {
  const btn = document.getElementById("scrollTopBtn");
  if (!btn) return;   // 챗봇 화면은 버튼 없음
  window.addEventListener("scroll", function () {
    btn.classList.toggle("scroll-top-btn--visible", window.scrollY > 300);
  }, { passive: true });
  btn.addEventListener("click", function () {
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
})();
