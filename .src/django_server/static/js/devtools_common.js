/* 개발자 페이지와 모델 평가 화면이 함께 쓰는 함수 (devtools.js · eval.js보다 먼저 불러옴) */
window.DevTools = (function () {
  "use strict";

  /** 다른 탭에서 다시 로그인하면 토큰이 바뀌므로 쿠키 값을 먼저 씀 */
  const csrf = (root) => (document.cookie.match(/(?:^|; )csrftoken=([^;]+)/) || [])[1] || root.dataset.csrf;

  /** data-api·data-csrf가 있는 요소로 API 호출 함수를 만듦. 실패하면 Error에 status와 data(응답 본문)를 붙임 */
  function makeApi(root) {
    return async function api(path, method, body) {
      const opts = { method: method || "GET", headers: {}, credentials: "same-origin" };
      if (opts.method !== "GET") opts.headers["X-CSRFToken"] = csrf(root);
      if (body) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
      let res, data = null;
      try { res = await fetch(root.dataset.api + path, opts); } catch (e) { throw new Error("서버에 연결하지 못했습니다."); }
      try { data = await res.json(); } catch (e) { /* 본문 없음 */ }
      if (!res.ok || !data) {
        throw Object.assign(new Error((data && data.error) || "요청에 실패했습니다 (HTTP " + res.status + ")."), { status: res.status, data: data });
      }
      return data;
    };
  }

  /** el("p", {class: "x", onclick: f}, 자식...) — 문자열 자식은 항상 텍스트로 넣음 */
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === false || v == null) return;
      if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (k in node && typeof v !== "string") node[k] = v;
      else node.setAttribute(k, v);
    });
    node.append(...children.flat(2).filter((c) => c != null && c !== ""));
    return node;
  }

  function makeNotice(node) {
    return function notice(text, isError) {
      node.hidden = !text;
      node.textContent = text || "";
      node.classList.toggle("is-error", Boolean(isError));
      if (text) node.scrollIntoView({ block: "nearest" });
    };
  }

  function when(iso) {
    return new Date(iso).toLocaleString("ko-KR", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Seoul" });
  }

  const providerName = (id) => ({ local: "Local", nvidia: "NVIDIA NIM", groq: "Groq" }[id] || id);

  return { makeApi, el, makeNotice, when, providerName };
})();
