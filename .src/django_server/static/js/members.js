/* 계정 관리 화면 (templates/accounts/manage.html): 체크박스 일괄 배정 · 필터 목록 교체 */

/* ── 체크박스 · 일괄 배정 버튼 (표가 교체돼도 동작하도록 이벤트 위임) ── */
function syncChecks() {
  const checks = Array.from(document.querySelectorAll(".row-check"));
  const all = document.getElementById("checkAll");
  const n = checks.filter((c) => c.checked).length;
  document.getElementById("bulkSubmit").disabled = n === 0;
  if (all) {
    all.checked = n > 0 && n === checks.length;
    all.indeterminate = n > 0 && n < checks.length;
  }
  checks.forEach((c) => c.closest("tr").classList.toggle("is-checked", c.checked));
}
document.addEventListener("change", (e) => {
  if (e.target.id === "checkAll") {
    document.querySelectorAll(".row-check").forEach((c) => { c.checked = e.target.checked; });
    syncChecks();
  } else if (e.target.classList.contains("row-check")) {
    syncChecks();
  }
});
syncChecks();

/* ── 필터: 새로고침 없이 목록만 교체 ── */
(function () {
  const form = document.getElementById("filterForm");
  const base = form.getAttribute("action") || location.pathname;
  let controller = null;

  function urlFromForm() {
    const params = new URLSearchParams();
    new FormData(form).forEach((v, k) => { if (v) params.append(k, v); });
    const qs = params.toString();
    return qs ? `${base}?${qs}` : base;
  }

  async function load(url, push) {
    if (controller) controller.abort();          // 이전 요청 취소 (늦게 온 응답이 덮어쓰지 않도록)
    controller = new AbortController();
    const results = document.getElementById("acctResults");
    results.classList.add("is-loading");
    results.setAttribute("aria-busy", "true");
    try {
      const res = await fetch(url, { signal: controller.signal, credentials: "same-origin",
                                     headers: { "X-Requested-With": "fetch" } });
      // 로그인 만료 등으로 다른 페이지로 넘어갔으면 전체 이동으로 처리
      if (!res.ok || res.redirected) { location.href = url; return; }
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const newResults = doc.getElementById("acctResults");
      const newForm = doc.getElementById("filterForm");
      if (!newResults || !newForm) { location.href = url; return; }

      results.replaceWith(newResults);
      // 기수: 선택지만 교체 (포커스 유지)
      form.cohort.innerHTML = newForm.cohort.innerHTML;
      ["course", "cohort", "role"].forEach((name) => { form[name].value = newForm[name].value; });
      document.getElementById("filterReset").innerHTML = doc.getElementById("filterReset").innerHTML;
      // 배정 폼이 처리 후 돌아올 필터
      const rq = doc.querySelector('#bulkForm input[name="return_query"]');
      if (rq) document.querySelector('#bulkForm input[name="return_query"]').value = rq.value;
      // 새로고침했을 때처럼 지난 알림·재확인 창은 정리
      document.querySelectorAll(".acct-flash, .acct-confirm").forEach((el) => el.remove());

      if (push) history.pushState({ acctFilter: true }, "", url);
      syncChecks();
    } catch (err) {
      if (err.name !== "AbortError") location.href = url;
    } finally {
      const cur = document.getElementById("acctResults");
      cur.classList.remove("is-loading");
      cur.removeAttribute("aria-busy");
    }
  }

  form.addEventListener("change", (e) => {
    if (e.target.name === "course") form.cohort.value = "";  // 과정이 바뀌면 기수는 초기화
    load(urlFromForm(), true);
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); load(urlFromForm(), true); });
  document.getElementById("filterReset").addEventListener("click", (e) => {
    const a = e.target.closest("a");
    if (!a) return;
    e.preventDefault();
    load(a.getAttribute("href"), true);
  });
  // 뒤로/앞으로 가기: 주소 기준으로 다시 불러오기
  window.addEventListener("popstate", () => load(location.pathname + location.search, false));
})();
