/* 도서 추가/수정 폼 (templates/books/manage_form.html)
   - URL은 #bookForm의 data-scrape-url / data-apply-thumbnail-url(수정 모드)에서 읽음 */

// ── 중복 도서 연결 확인 ──────────────────────────────────────
function submitWithConfirmLink() {
  document.getElementById("confirmLinkInput").value = "true";
  document.getElementById("bookForm").submit();
}

// ── 카테고리 체크박스 토글 ──────────────────────────────────
document.querySelectorAll(".checkbox-label").forEach(label => {
  const cb = label.querySelector("input[type=checkbox]");
  label.addEventListener("click", () => {
    cb.checked = !cb.checked;
    label.classList.toggle("checked", cb.checked);
  });
});

// ── 토스트 알림 ───────────────────────────────────────────
const toastEl = document.getElementById("toast");
let toastTimer = null;

function showToast(message, type, duration = 2400) {
  clearTimeout(toastTimer);
  toastEl.textContent = message;
  toastEl.className = "toast show" + (type ? ` toast--${type}` : "");
  if (type !== "loading") {
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), duration);
  }
}

// ── URL 수집 ─────────────────────────────────────────────
(function () {
  const btn    = document.getElementById("scrapeBtn");
  const urlIn  = document.getElementById("scrapeUrl");
  const SCRAPE_URL = document.getElementById("bookForm").dataset.scrapeUrl;

  function fillField(id, value) {
    if (value === undefined || value === null) return;
    const el = document.getElementById(id);
    if (el) el.value = value;
  }

  function fillDifficulty(value) {
    if (!value) return;
    const sel = document.getElementById("difficulty");
    if (!sel) return;
    for (const opt of sel.options) {
      if (opt.value === value) { sel.value = value; return; }
    }
  }

  btn.addEventListener("click", async () => {
    const url = urlIn.value.trim();
    if (!url) { showToast("URL을 입력해주세요.", "error"); return; }

    btn.disabled = true;
    showToast("수집 중…", "loading");

    try {
      const res = await fetch(SCRAPE_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value,
        },
        body: JSON.stringify({ url }),
      });
      const json = await res.json();

      if (json.status === "ok") {
        const d = json.data || {};
        fillField("title",            d.title);
        fillField("subtitle",         d.subtitle);
        fillField("edition",          d.edition);
        fillField("author",           d.author);
        fillField("publisher",        d.publisher);
        fillField("publication_year", d.publication_year);
        fillField("thumbnail_url",    d.thumbnail_url);
        fillField("description",      d.description);
        fillField("toc",              d.toc);
        fillDifficulty(d.difficulty);
        showToast("자동 입력 완료", "success");
      } else if (json.status === "unsupported") {
        showToast("지원하는 도서 사이트 링크만 이용 가능합니다.", "error");
      } else {
        showToast("오류: " + (json.message || "알 수 없는 오류"), "error");
      }
    } catch (e) {
      showToast("네트워크 오류: " + e.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
})();

// ── 썸네일 URL 즉시 적용 (수정 모드) ────────────────────────
(function () {
  const btn = document.getElementById("btnThumbApply");
  if (!btn) return;   // 수정 모드에서만 있는 버튼

  btn.addEventListener("click", async () => {
    const url = document.getElementById("thumbnail_url").value.trim();
    if (!url) { alert("URL을 입력하세요."); return; }

    btn.disabled = true;

    try {
      const res = await fetch(document.getElementById("bookForm").dataset.applyThumbnailUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value,
        },
        body: JSON.stringify({ thumbnail_url: url }),
      });
      const data = await res.json();
      if (data.ok) {
        alert("✓ 적용 완료");
      } else {
        alert("오류: " + (data.error || "알 수 없는 오류"));
      }
    } catch (e) {
      alert("연결 실패");
    } finally {
      btn.disabled = false;
    }
  });
})();
