/* 데이터 관리 페이지 (templates/data_pipeline/index.html)
 *
 * 작업 8종(전체 파이프라인·수집·카테고리·난이도·임베딩·연도·동의어·수집 후보)은 createStreamHandler 하나로 처리:
 *   run(POST) → job_id → EventSource(stream) → start/progress/log/... → complete|preview|cancelled|fatal
 * 각 작업 카드 버튼은 일괄 실행, "도서 선택 작업" 카드는 같은 핸들러를 runSelected(ids)로 불러
 * 고른 도서만 처리 (진행 상황은 해당 작업 카드에 표시).
 * SSE 이벤트 형식은 data_pipeline/workers.py 상단 주석 참고.
 */
(function () {
// URL·CSRF는 템플릿의 #pipelineConfig data-* 에서 읽음 (stream·stop URL은 job_id 자리표시자를 떼고 사용)
const CFG = document.getElementById("pipelineConfig").dataset;
const JOB_ID_PLACEHOLDER = "00000000-0000-0000-0000-000000000000/";
const baseOf = (url) => url.replace(JOB_ID_PLACEHOLDER, "");

const CSRF_TOKEN             = CFG.csrf;
const BOOKS_LIST_URL         = CFG.booksListUrl;
const PIPELINE_RUN_URL       = CFG.pipelineRunUrl;
const PIPELINE_STREAM        = baseOf(CFG.pipelineStreamUrl);
const STOP_BASE              = baseOf(CFG.stopUrl);
const EMBED_RUN_URL          = CFG.embedRunUrl;
const EMBED_STREAM           = baseOf(CFG.embedStreamUrl);
const CLASSIFY_RUN_URL       = CFG.classifyRunUrl;
const CLASSIFY_STREAM        = baseOf(CFG.classifyStreamUrl);
const CLASSIFY_APPLY_URL     = CFG.classifyApplyUrl;
const YEAR_RUN_URL           = CFG.yearRunUrl;
const YEAR_STREAM            = baseOf(CFG.yearStreamUrl);
const CANDIDATES_APPLY_URL   = CFG.candidatesApplyUrl;
const CATEGORY_RUN_URL       = CFG.categoryRunUrl;
const CATEGORY_STREAM        = baseOf(CFG.categoryStreamUrl);
const CATEGORY_APPLY_URL     = CFG.categoryApplyUrl;
const COLLECT_RUN_URL        = CFG.collectRunUrl;
const COLLECT_STREAM         = baseOf(CFG.collectStreamUrl);
const SYNC_THUMBNAILS_URL    = CFG.syncThumbnailsUrl;
const THUMB_SCAN_URL         = CFG.thumbScanUrl;
const THUMB_CLEAN_URL        = CFG.thumbCleanUrl;
const SCRAP_CANDIDATES_URL   = CFG.scrapCandidatesUrl;
const SCRAP_APPLY_URL        = CFG.scrapApplyUrl;
const SCRAP_DISMISS_URL      = CFG.scrapDismissUrl;
const SCRAP_RESET_URL        = CFG.scrapResetUrl;
const SYNONYM_RUN_URL        = CFG.synonymRunUrl;
const SYNONYM_STREAM         = baseOf(CFG.synonymStreamUrl);
const SELECT_BOOKS_URL       = CFG.selectBooksUrl;
const JOB_HANDLERS = {};     // job 이름 → createStreamHandler 결과 (도서 선택 작업이 사용)

// 난이도 순서는 서버(BookList.Difficulty)가 내려줌 → 색은 순서별 클래스(level-0…, pipeline.css)
const LEVELS = JSON.parse(document.getElementById("difficulty-order").textContent);
const levelClass = (d) => { const i = LEVELS.indexOf(d); return i < 0 ? "level-none" : `level-${i}`; };

// 상태 문구 색 (tone-muted / tone-ok / tone-error)
function setTone(el, tone) {
  el.classList.remove("tone-muted", "tone-ok", "tone-error");
  el.classList.add(`tone-${tone}`);
}

// ── 공통 로그 렌더러 ─────────────────────────────────────────
function appendLog(container, type, opts = {}) {
  const { bookCode, title, errorMsg, subMsgs, difficulty, year, categories,
          bookListId, candidates } = opts;
  const entry = document.createElement("div");
  entry.className = `log-entry ${type}`;

  const icon = document.createElement("span");
  icon.className = "log-icon";
  icon.textContent = type === "success" ? "✓" : type === "error" ? "✗" : "·";

  const body = document.createElement("div");

  if (bookCode || title) {
    const main = document.createElement("div");
    if (bookCode) {
      const s = document.createElement("span");
      s.className = "log-book-code";
      s.textContent = `[${bookCode}] `;
      main.appendChild(s);
    }
    if (title) {
      const s = document.createElement("span");
      s.className = "log-title";
      s.textContent = title;
      main.appendChild(s);
    }
    if (difficulty) {
      const d = document.createElement("span");
      d.className = "log-sub-msg log-sub-msg--inline";
      d.textContent = `→ ${difficulty}`;
      main.appendChild(d);
    }
    if (year) {
      const d = document.createElement("span");
      d.className = "log-sub-msg log-sub-msg--inline";
      d.textContent = `→ ${year}`;
      main.appendChild(d);
    }
    if (categories && categories.length) {
      const d = document.createElement("span");
      d.className = "log-sub-msg log-sub-msg--inline";
      d.textContent = `→ ${categories.join(", ")}`;
      main.appendChild(d);
    }
    body.appendChild(main);
  } else if (errorMsg) {
    const m = document.createElement("div");
    m.className = "log-title";
    m.textContent = errorMsg;
    body.appendChild(m);
  }

  if (errorMsg && (bookCode || title)) {
    const e = document.createElement("div");
    e.className = "log-error-msg";
    e.textContent = "→ " + errorMsg;
    body.appendChild(e);
  }

  (subMsgs || []).forEach(m => {
    const s = document.createElement("div");
    s.className = "log-sub-msg";
    s.textContent = "  " + m;
    body.appendChild(s);
  });

  // 후보 도서 선택 버튼
  if (candidates && candidates.length > 1 && bookListId) {
    const btn = document.createElement("button");
    btn.className = "btn-ghost log-candidate-btn";
    btn.textContent = `도서 선택 (${candidates.length}건)`;
    btn.addEventListener("click", () => openCandidateModal(bookListId, title, candidates));
    body.appendChild(btn);
  }

  entry.appendChild(icon);
  entry.appendChild(body);
  container.appendChild(entry);
  container.scrollTop = container.scrollHeight;
}

// ── 후보 도서 팝오버 ─────────────────────────────────────────
const overlay   = document.getElementById("candidateOverlay");
const candList  = document.getElementById("candidateList");
const candTitle = document.getElementById("candidateBookTitle");
const candStatus = document.getElementById("candidateStatus");
document.getElementById("btnCandidateClose").addEventListener("click", () => {
  overlay.style.display = "none";
});
overlay.addEventListener("click", e => {
  if (e.target === overlay) overlay.style.display = "none";
});

function openCandidateModal(bookListId, title, candidates) {
  candTitle.textContent = title || "";
  candStatus.style.display = "none";
  candStatus.textContent = "";
  setTone(candStatus, "muted");
  candList.innerHTML = "";

  candidates.forEach(c => {
    const item = document.createElement("div");
    item.className = "cand-item";

    const info = document.createElement("div");
    info.className = "cand-item-info";
    info.innerHTML = `
      <div class="cand-item-title">
        ${escHtml(c.title)}
        ${c.edition_info ? `<span class="edition-tag">${escHtml(c.edition_info)}</span>` : ""}
      </div>
      <div class="cand-item-sub">${escHtml(c.subtitle)}</div>
    `;

    const selectBtn = document.createElement("button");
    selectBtn.className = "btn-primary cand-select";
    selectBtn.textContent = "선택";
    selectBtn.addEventListener("click", async () => {
      selectBtn.disabled = true;
      selectBtn.textContent = "적용 중...";
      candStatus.style.display = "block";
      candStatus.textContent = "도서 정보를 가져오는 중...";
      try {
        const res = await fetch(CANDIDATES_APPLY_URL, {
          method: "POST",
          headers: { "X-CSRFToken": CSRF_TOKEN, "Content-Type": "application/json" },
          body: JSON.stringify({ book_list_id: bookListId, href: c.href }),
        });
        const data = await res.json();
        if (data.ok) {
          setTone(candStatus, "ok");
          candStatus.textContent = `✓ 적용 완료 — 갱신된 항목: ${(data.updated_fields || []).join(", ") || "없음"}`;
          selectBtn.textContent = "완료";
        } else {
          setTone(candStatus, "error");
          candStatus.textContent = `✗ 오류: ${data.error || "알 수 없는 오류"}`;
          selectBtn.disabled = false;
          selectBtn.textContent = "선택";
        }
      } catch (e) {
        setTone(candStatus, "error");
        candStatus.textContent = "서버 연결 실패";
        selectBtn.disabled = false;
        selectBtn.textContent = "선택";
      }
    });

    item.appendChild(info);
    item.appendChild(selectBtn);
    candList.appendChild(item);
  });

  overlay.style.display = "flex";
}

// ── 수집 후보 선택 카드 ───────────────────────────────────
(function () {
  const btnLoad   = document.getElementById("btnScrapLoad");
  const btnReset  = document.getElementById("btnScrapReset");
  const wrap      = document.getElementById("scrapCandidateWrap");
  const listEl    = document.getElementById("scrapCandidateList");
  const countEl   = document.getElementById("scrapPendingCount");

  btnLoad.addEventListener("click", loadCandidates);

  btnReset.addEventListener("click", async () => {
    const cur = parseInt(countEl.textContent || "0");
    if (!confirm(`수집된 수집 후보 전체(${cur}건)를 초기화합니다.\n다음 파이프라인 실행 시 처음부터 다시 수집합니다.\n계속하겠습니까?`)) return;
    btnReset.disabled = true;
    try {
      const res  = await fetch(SCRAP_RESET_URL, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN },
      });
      const data = await res.json();
      if (data.ok) {
        countEl.textContent = "0";
        listEl.innerHTML = '<p class="scrap-empty">초기화 완료. 대기 중인 후보가 없습니다.</p>';
        wrap.style.display = "block";
      } else {
        alert("초기화 실패: " + (data.error || "알 수 없는 오류"));
      }
    } catch (e) {
      alert("서버 연결 실패: " + e.message);
    } finally {
      btnReset.disabled = false;
    }
  });

  async function loadCandidates() {
    btnLoad.disabled = true;
    btnLoad.textContent = "불러오는 중...";
    try {
      const res  = await fetch(SCRAP_CANDIDATES_URL);
      const data = await res.json();
      renderGroups(data.groups || []);
      wrap.style.display = "block";
    } catch (e) {
      alert("후보 목록 로드 실패: " + e.message);
    } finally {
      btnLoad.disabled = false;
      btnLoad.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="1 4 1 10 7 10"/><polyline points="23 20 23 14 17 14"/><path d="M20.49 9A9 9 0 0 0 5.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 0 1 3.51 15"/></svg> 후보 목록 불러오기`;
    }
  }

  function renderGroups(groups) {
    listEl.innerHTML = "";
    if (!groups.length) {
      listEl.innerHTML = '<p class="scrap-empty">대기 중인 후보가 없습니다.</p>';
      countEl.textContent = "0";
      return;
    }
    countEl.textContent = groups.length;
    groups.forEach(g => listEl.appendChild(buildGroupEl(g)));
  }

  function buildGroupEl(g) {
    const wrap = document.createElement("div");
    wrap.dataset.bookListId = g.book_list_id;
    wrap.className = "scrap-group";

    // 헤더
    const header = document.createElement("div");
    header.className = "scrap-group-header";
    header.innerHTML = `
      <div>
        <span class="scrap-group-title">${escHtml(g.book_title)}</span>
        <span class="scrap-group-codes">${g.book_codes.map(c => escHtml(c)).join(", ")}</span>
      </div>`;
    const dismissBtn = document.createElement("button");
    dismissBtn.className = "btn-ghost scrap-dismiss";
    dismissBtn.textContent = "건너뜀";
    dismissBtn.addEventListener("click", () => dismiss(g.book_list_id, wrap));
    header.appendChild(dismissBtn);
    wrap.appendChild(header);

    // 후보 목록
    g.candidates.forEach(c => {
      const row = document.createElement("div");
      row.className = "scrap-row";
      row.innerHTML = `
        <div class="scrap-row-info">
          <a href="${escHtml(c.href)}" target="_blank" rel="noopener noreferrer" class="scrap-row-link">${escHtml(c.title)}</a>
          ${c.subtitle    ? `<span class="scrap-row-sub">${escHtml(c.subtitle)}</span>` : ""}
          ${c.edition_info ? `<span class="edition-tag">${escHtml(c.edition_info)}</span>` : ""}
        </div>`;
      const selectBtn = document.createElement("button");
      selectBtn.className = "btn-primary scrap-select";
      selectBtn.textContent = "선택";
      selectBtn.addEventListener("click", () => apply(g.book_list_id, c.href, c.title, wrap, selectBtn));
      row.appendChild(selectBtn);
      wrap.appendChild(row);
    });

    // 결과 메시지 영역
    const msg = document.createElement("div");
    msg.className = "group-msg";
    msg.style.display = "none";
    wrap.appendChild(msg);

    return wrap;
  }

  async function apply(bookListId, href, title, groupEl, btn) {
    if (!confirm(`"${title}" 으로 DB를 덮어쓰겠습니까?\n상세 페이지에서 썸네일·저자·출판사·설명·목차를 수집합니다.`)) return;
    btn.disabled = true;
    btn.textContent = "수집 중...";
    const msg = groupEl.querySelector(".group-msg");
    msg.style.display = "block";
    setTone(msg, "muted");
    msg.textContent = "외부 도서 사이트 상세 페이지 수집 중...";
    try {
      const res  = await fetch(SCRAP_APPLY_URL, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN, "Content-Type": "application/json" },
        body: JSON.stringify({ book_list_id: bookListId, href }),
      });
      const data = await res.json();
      if (data.ok) {
        setTone(msg, "ok");
        msg.textContent = `✓ 적용 완료 — ${(data.updated_fields || []).join(", ")}`;
        countEl.textContent = Math.max(0, parseInt(countEl.textContent || "0") - 1);
        setTimeout(() => groupEl.remove(), 1800);
      } else {
        setTone(msg, "error");
        msg.textContent = "✗ 오류: " + (data.error || "알 수 없는 오류");
        btn.disabled = false;
        btn.textContent = "선택";
      }
    } catch (e) {
      setTone(msg, "error");
      msg.textContent = "서버 연결 실패";
      btn.disabled = false;
      btn.textContent = "선택";
    }
  }

  async function dismiss(bookListId, groupEl) {
    try {
      await fetch(SCRAP_DISMISS_URL, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN, "Content-Type": "application/json" },
        body: JSON.stringify({ book_list_id: bookListId }),
      });
      countEl.textContent = Math.max(0, parseInt(countEl.textContent || "0") - 1);
      groupEl.remove();
    } catch (e) {
      alert("건너뜀 처리 실패: " + e.message);
    }
  }
})();

// ── 미사용 썸네일 정리 ─────────────────────────────────────
(function () {
  const btnScan    = document.getElementById("btnThumbScan");
  const btnClean   = document.getElementById("btnThumbClean");
  const statusBadge = document.getElementById("thumbStatus");
  const resultWrap = document.getElementById("thumbResult");
  const summary    = document.getElementById("thumbSummary");
  const fileList   = document.getElementById("thumbFileList");

  let scannedFiles = [];

  function setStatus(state) {
    statusBadge.className = "status-badge " + state;
    const labels = { running: "스캔 중...", done: "완료", failed: "오류 발생" };
    statusBadge.textContent = labels[state] || "";
  }

  btnScan.addEventListener("click", async () => {
    btnScan.disabled = true;
    btnClean.style.display = "none";
    resultWrap.style.display = "none";
    fileList.innerHTML = "";
    setStatus("running");

    try {
      const res  = await fetch(THUMB_SCAN_URL);
      const data = await res.json();
      scannedFiles = data.files || [];
      const count  = data.count || 0;

      setStatus("done");
      resultWrap.style.display = "block";

      if (count === 0) {
        summary.textContent = "미사용 파일이 없습니다.";
        btnClean.style.display = "none";
      } else {
        summary.innerHTML = `미사용 파일 <strong>${count}개</strong>가 발견되었습니다.`;
        btnClean.style.display = "inline-flex";
        scannedFiles.forEach(p => {
          const row = document.createElement("div");
          row.className = "log-entry info";
          row.innerHTML = `<span class="log-icon">·</span><span class="log-sub-msg">${escHtml(p)}</span>`;
          fileList.appendChild(row);
        });
      }
    } catch (e) {
      setStatus("failed");
      summary.textContent = "스캔 실패: " + e.message;
      resultWrap.style.display = "block";
    } finally {
      btnScan.disabled = false;
    }
  });

  btnClean.addEventListener("click", async () => {
    if (!scannedFiles.length) return;
    if (!confirm(`미사용 썸네일 ${scannedFiles.length}개를 삭제합니다.\n이 작업은 되돌릴 수 없습니다.`)) return;

    btnClean.disabled = true;
    btnScan.disabled  = true;
    setStatus("running");
    statusBadge.textContent = "삭제 중...";

    try {
      const res  = await fetch(THUMB_CLEAN_URL, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN },
      });
      const data = await res.json();

      setStatus("done");
      scannedFiles = [];
      btnClean.style.display = "none";
      fileList.innerHTML = "";

      let msg = `${data.deleted}개 삭제 완료.`;
      if (data.failed) msg += ` (실패 ${data.failed}개)`;
      summary.innerHTML = msg;

      (data.files || []).forEach(f => {
        const row = document.createElement("div");
        row.className = "log-entry success";
        row.innerHTML = `<span class="log-icon">✓</span><span class="log-title">${escHtml(f)}</span>`;
        fileList.appendChild(row);
      });
    } catch (e) {
      setStatus("failed");
      summary.textContent = "삭제 실패: " + e.message;
    } finally {
      btnClean.disabled = false;
      btnScan.disabled  = false;
    }
  });
})();

function escHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// ── 공통 진행바 업데이트 ─────────────────────────────────────
function setProgress(bar, text, pct, done, total) {
  const p = total > 0 ? Math.round((done / total) * 100) : 0;
  bar.style.width = p + "%";
  text.textContent = `${done} / ${total}`;
  pct.textContent = p + "%";
}

function setStatus(badge, state) {
  badge.className = "status-badge " + state;
  const labels = { running: "실행 중...", done: "완료", failed: "오류 발생", cancelled: "중단됨" };
  badge.textContent = labels[state] || "";
}

// ── SSE 스트림 핸들러 팩토리 ─────────────────────────────────
function createStreamHandler({ runUrl, streamBase, btn, stopBtn, statusBadge,
                                progressWrap, progressBar, progressText, progressPct,
                                currentEl, stepEl, logWrap, logContainer,
                                startLabel, extraBody,
                                startVerb = "처리", onReset = null, onPreview = null }) {
  let es = null;
  let currentJobId = null;

  function setRunning(running) {
    btn.disabled = running;
    if (stopBtn) stopBtn.style.display = running ? "inline-flex" : "none";
  }

  let selectedIds = null;     // runSelected로 시작하면 이번 실행(재시도 포함)에만 book_list_ids를 보냄

  async function doRun(force = false) {
    setRunning(true);
    logContainer.innerHTML = "";
    progressWrap.style.display = "block";
    logWrap.style.display = "block";
    setProgress(progressBar, progressText, progressPct, 0, 0);
    currentEl.textContent = `${startLabel} 시작 중...`;
    setStatus(statusBadge, "running");
    if (onReset) onReset();

    const effectiveRunUrl = typeof runUrl === "function" ? runUrl() : runUrl;
    const effectiveStreamBase = typeof streamBase === "function" ? streamBase() : streamBase;
    try {
      const res = await fetch(effectiveRunUrl, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN, "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({}, typeof extraBody === "function" ? extraBody() : (extraBody || {}),
                                           force ? { force: true } : {},
                                           selectedIds ? { book_list_ids: selectedIds } : {})),
      });
      const data = await res.json();
      if (res.status === 409) {
        setRunning(false);
        statusBadge.className = "status-badge";
        if (confirm(`진행 중인 ${startLabel} 작업이 있습니다.\n다시 작업을 진행하겠습니까?`)) {
          doRun(true);
        }
        return;
      }
      if (!res.ok) {
        appendLog(logContainer, "error", { errorMsg: data.error || "알 수 없는 오류" });
        setStatus(statusBadge, "failed");
        setRunning(false);
        return;
      }
      startStream(data.job_id, effectiveStreamBase);
    } catch (e) {
      appendLog(logContainer, "error", { errorMsg: "서버 연결 실패: " + e.message });
      setStatus(statusBadge, "failed");
      setRunning(false);
    }
  }

  btn.addEventListener("click", () => { if (!btn.disabled) { selectedIds = null; doRun(); } });

  if (stopBtn) {
    stopBtn.addEventListener("click", async () => {
      if (!currentJobId) return;
      stopBtn.disabled = true;
      try {
        await fetch(STOP_BASE + currentJobId + "/", {
          method: "POST",
          headers: { "X-CSRFToken": CSRF_TOKEN },
        });
      } catch (_) {}
      stopBtn.disabled = false;
    });
  }

  function startStream(jobId, resolvedStreamBase) {
    currentJobId = jobId;
    if (es) es.close();
    let isDone = false;
    es = new EventSource(resolvedStreamBase + jobId + "/");

    es.onmessage = (e) => {
      const ev = JSON.parse(e.data);

      if (ev.type === "start") {
        const skippedMsg = ev.skipped ? ` (${ev.skipped}권 이미 수집됨, 건너뜀)` : "";
        appendLog(logContainer, "info", { errorMsg: `총 ${ev.total}권 ${startVerb} 시작${skippedMsg}` });

      } else if (ev.type === "step") {
        if (stepEl) stepEl.textContent = ev.step || "";

      } else if (ev.type === "progress") {
        setProgress(progressBar, progressText, progressPct, ev.done, ev.total);
        currentEl.textContent = ev.current ? `처리 중: ${ev.current}` : "";
        if (stepEl) stepEl.textContent = "";

      } else if (ev.type === "log") {
        if (ev.status === "success") {
          appendLog(logContainer, "success", {
            bookCode: ev.book_code, title: ev.title,
            subMsgs: ev.messages, difficulty: ev.difficulty,
            year: ev.year, categories: ev.categories,
          });
        } else {
          appendLog(logContainer, "error", {
            bookCode: ev.book_code, title: ev.title,
            errorMsg: ev.error, subMsgs: ev.messages
          });
        }

      } else if (ev.type === "candidates") {
        appendLog(logContainer, "info", {
          title: ev.title,
          bookListId: ev.book_list_id, candidates: ev.candidates,
        });

      } else if (ev.type === "cancelled") {
        isDone = true;
        currentEl.textContent = "";
        if (stepEl) stepEl.textContent = "";
        appendLog(logContainer, "info", {
          errorMsg: `중단됨 — ${ev.done}건 처리됨 (전체 ${ev.total}건 중)`
        });
        setStatus(statusBadge, "cancelled");
        es.close();
        setRunning(false);
        currentJobId = null;

      } else if (ev.type === "complete" || ev.type === "preview") {
        isDone = true;
        setProgress(progressBar, progressText, progressPct, ev.total, ev.total);
        currentEl.textContent = "";
        if (stepEl) stepEl.textContent = "";
        appendLog(logContainer, "info", {
          errorMsg: `완료 — 성공: ${ev.done}건, 오류: ${ev.errors}건, 합계: ${ev.total}건`
        });
        setStatus(statusBadge, ev.errors > 0 ? "failed" : "done");
        es.close();
        setRunning(false);
        currentJobId = null;
        // 분류 2종: DB에 바로 넣지 않고 결과 비교표를 보여줌 → 체크한 항목만 apply
        if (ev.type === "preview" && onPreview) onPreview(ev.results || []);

      } else if (ev.type === "fatal") {
        isDone = true;
        appendLog(logContainer, "error", { errorMsg: "치명적 오류: " + ev.error });
        setStatus(statusBadge, "failed");
        es.close();
        setRunning(false);
        currentJobId = null;
      }
    };

    es.onerror = () => {
      if (isDone) return;
      appendLog(logContainer, "error", { errorMsg: "스트림 연결이 끊겼습니다." });
      setStatus(statusBadge, "failed");
      es.close();
      setRunning(false);
      currentJobId = null;
    };
  }

  return {
    get running() { return btn.disabled; },
    runSelected(ids) {
      if (btn.disabled) return false;
      selectedIds = ids;
      doRun();
      return true;
    },
  };
}

// ── 분류 결과 비교표 (난이도·카테고리 공용) ────────────────────
// prefix: "classify" | "category" → #{prefix}PreviewWrap, #btn{Prefix}Apply …
function createPreviewPanel({ prefix, applyUrl, filter, toItem, renderCells }) {
  const $ = (suffix) => document.getElementById(prefix + suffix);
  const Prefix = prefix[0].toUpperCase() + prefix.slice(1);
  const previewWrap = $("PreviewWrap");
  const previewBody = $("PreviewBody");
  const selectAll   = $("SelectAll");
  const noChanges   = $("NoChanges");
  const previewCtrl = $("PreviewControls");
  const applyStatus = $("ApplyStatus");
  const btnApply    = document.getElementById(`btn${Prefix}Apply`);
  const btnCancel   = document.getElementById(`btn${Prefix}Cancel`);
  const rowCheck    = `${prefix}-row-check`;
  let previewResults = [];

  function reset() {
    previewWrap.style.display = "none";
    previewBody.innerHTML = "";
    previewResults = [];
    applyStatus.textContent = "";
  }

  function show(results) {
    const rows = filter ? results.filter(filter) : results;
    previewResults = rows;
    previewBody.innerHTML = "";
    applyStatus.textContent = "";
    selectAll.checked = true;

    if (!rows.length) {
      noChanges.style.display = "block";
      previewCtrl.style.display = "none";
      previewWrap.style.display = "block";
      return;
    }

    noChanges.style.display = "none";
    previewCtrl.style.display = "flex";

    rows.forEach((r, i) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td class="col-check">
          <input type="checkbox" class="${rowCheck}" data-idx="${i}" checked>
        </td>
        <td>${escHtml(r.title)}</td>
        ${renderCells(r)}`;
      previewBody.appendChild(tr);
    });

    previewWrap.style.display = "block";
  }

  // 전체 선택/해제
  selectAll.addEventListener("change", () => {
    previewBody.querySelectorAll(`.${rowCheck}`).forEach(cb => { cb.checked = selectAll.checked; });
  });

  // 개별 체크박스 변경 시 전체 선택 상태 동기화
  previewBody.addEventListener("change", (e) => {
    if (!e.target.classList.contains(rowCheck)) return;
    const all     = previewBody.querySelectorAll(`.${rowCheck}`);
    const checked = previewBody.querySelectorAll(`.${rowCheck}:checked`);
    selectAll.checked = all.length === checked.length;
  });

  btnCancel.addEventListener("click", () => {
    previewWrap.style.display = "none";
    previewResults = [];
  });

  btnApply.addEventListener("click", async () => {
    const items = [...previewBody.querySelectorAll(`.${rowCheck}:checked`)]
      .map(cb => toItem(previewResults[parseInt(cb.dataset.idx)]));

    if (!items.length) {
      setTone(applyStatus, "muted");
      applyStatus.textContent = "적용할 항목이 없습니다.";
      return;
    }

    btnApply.disabled = true;
    btnCancel.disabled = true;
    setTone(applyStatus, "muted");
    applyStatus.textContent = "적용 중...";

    try {
      const res = await fetch(applyUrl, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN, "Content-Type": "application/json" },
        body: JSON.stringify({ items }),
      });
      const data = await res.json();
      if (data.ok) {
        setTone(applyStatus, "ok");
        applyStatus.textContent = `✓ ${data.applied}건 적용 완료`;
        previewResults = [];
        setTimeout(() => { previewWrap.style.display = "none"; }, 2500);
      } else {
        setTone(applyStatus, "error");
        applyStatus.textContent = "오류: " + (data.error || "알 수 없는 오류");
      }
    } catch (e) {
      setTone(applyStatus, "error");
      applyStatus.textContent = "서버 연결 실패";
    } finally {
      btnApply.disabled = false;
      btnCancel.disabled = false;
    }
  });

  return { reset, show };
}

// 작업 카드 요소는 id 규칙으로 찾음: btn{Prefix}, btn{Prefix}Stop, {prefix}Status, {prefix}ProgressWrap …
function jobElements(prefix) {
  const $ = (suffix) => document.getElementById(prefix + suffix);
  const Prefix = prefix[0].toUpperCase() + prefix.slice(1);
  return {
    btn:          document.getElementById(`btn${Prefix}`),
    stopBtn:      document.getElementById(`btn${Prefix}Stop`),
    statusBadge:  $("Status"),
    progressWrap: $("ProgressWrap"),
    progressBar:  $("ProgressBar"),
    progressText: $("ProgressText"),
    progressPct:  $("ProgressPct"),
    currentEl:    $("Current"),
    stepEl:       $("Step"),          // 전체 파이프라인만 있음 (없으면 null)
    logWrap:      $("LogWrap"),
    logContainer: $("Log"),
  };
}

// ── 파이프라인 섹션 ──────────────────────────────────────────
JOB_HANDLERS.pipeline = createStreamHandler({
  ...jobElements("pipeline"),
  runUrl: PIPELINE_RUN_URL, streamBase: PIPELINE_STREAM, startLabel: "파이프라인",
});

// ── 임베딩 섹션 ──────────────────────────────────────────────
JOB_HANDLERS.embed = createStreamHandler({
  ...jobElements("embed"),
  runUrl: EMBED_RUN_URL, streamBase: EMBED_STREAM, startLabel: "임베딩",
});

// ── 난이도 분류 섹션 (결과 비교 후 적용) ─────────────────────────
(function () {
  const preview = createPreviewPanel({
    prefix: "classify",
    applyUrl: CLASSIFY_APPLY_URL,
    filter: r => r.old_difficulty !== r.new_difficulty,   // 난이도가 바뀐 항목만
    toItem: r => ({ book_list_id: r.book_list_id, difficulty: r.new_difficulty }),
    renderCells: r => `
        <td class="text-center ${levelClass(r.old_difficulty)}">${escHtml(r.old_difficulty || "(미분류)")}</td>
        <td class="text-center cell-level-new ${levelClass(r.new_difficulty)}">
          → ${escHtml(r.new_difficulty)}
        </td>`,
  });
  JOB_HANDLERS.classify = createStreamHandler({
    ...jobElements("classify"),
    runUrl: CLASSIFY_RUN_URL, streamBase: CLASSIFY_STREAM, startLabel: "난이도 분류",
    startVerb: "분류", onReset: preview.reset, onPreview: preview.show,
  });
})();

// ── 연도 추출 섹션 ───────────────────────────────────────────
JOB_HANDLERS.year = createStreamHandler({
  ...jobElements("year"),
  runUrl: YEAR_RUN_URL, streamBase: YEAR_STREAM, startLabel: "연도 추출",
});

// ── 카테고리 분류 섹션 (결과 비교 후 적용) ───────────────────────
(function () {
  const preview = createPreviewPanel({
    prefix: "category",
    applyUrl: CATEGORY_APPLY_URL,
    toItem: r => ({ book_list_id: r.book_list_id, categories: r.new_categories }),
    renderCells: r => `
        <td class="cell-old">${escHtml(r.old_categories.length ? r.old_categories.join(", ") : "(없음)")}</td>
        <td class="cell-new">→ ${escHtml(r.new_categories.join(", "))}</td>`,
  });
  JOB_HANDLERS.category = createStreamHandler({
    ...jobElements("category"),
    runUrl: CATEGORY_RUN_URL, streamBase: CATEGORY_STREAM, startLabel: "카테고리 분류",
    startVerb: "분류", onReset: preview.reset, onPreview: preview.show,
  });
})();

// ── 데이터 수집 섹션 ─────────────────────────────────────────
JOB_HANDLERS.collect = createStreamHandler({
  ...jobElements("collect"),
  runUrl: COLLECT_RUN_URL, streamBase: COLLECT_STREAM, startLabel: "데이터 수집",
});

// ── 검색 동의어 추출 섹션 ─────────────────────────────────────
JOB_HANDLERS.synonym = createStreamHandler({
  ...jobElements("synonym"),
  runUrl: SYNONYM_RUN_URL, streamBase: SYNONYM_STREAM, startLabel: "동의어 추출", startVerb: "추출",
});

// ── 도서 선택 작업 (계정 관리처럼 체크해서 고른 도서만 처리) ──────────
(function () {
  const root = document.getElementById("selectCard");
  if (!root) return;
  const q        = document.getElementById("selQuery");
  const status   = document.getElementById("selStatus");
  const tbody    = document.getElementById("selRows");
  const checkAll = document.getElementById("selCheckAll");
  const pager    = document.getElementById("selPager");
  const totalEl  = document.getElementById("selTotal");
  const countEl  = document.getElementById("selCount");
  const jobSel   = document.getElementById("selJob");
  const runBtn   = document.getElementById("selRun");
  const allBtn   = document.getElementById("selAllMatching");
  const clearBtn = document.getElementById("selClear");
  const msg      = document.getElementById("selMsg");

  const selected = new Set();   // 페이지·검색을 바꿔도 유지
  let page = 1;
  let timer = null;

  function params(extra) {
    const p = new URLSearchParams({ q: q.value.trim(), status: status.value, ...extra });
    return `${SELECT_BOOKS_URL}?${p}`;
  }
  function updateBar() {
    countEl.textContent = String(selected.size);
    runBtn.disabled = !selected.size || !jobSel.value;
    clearBtn.disabled = !selected.size;
    const boxes = [...tbody.querySelectorAll(".row-check")];
    checkAll.checked = boxes.length > 0 && boxes.every((b) => b.checked);
  }
  const td = (text, cls) => {
    const c = document.createElement("td");
    if (cls) c.className = cls;
    c.textContent = text;
    return c;
  };
  const mark = (ok) => td(ok ? "✓" : "—", ok ? "sel-ok text-center" : "sel-miss text-center");

  function render(data) {
    tbody.textContent = "";
    totalEl.textContent = String(data.total);
    if (!data.rows.length) {
      const tr = document.createElement("tr");
      const c = td("조건에 맞는 도서가 없습니다.", "sel-empty");
      c.colSpan = 8;
      tr.append(c);
      tbody.append(tr);
    }
    data.rows.forEach((r) => {
      const tr = document.createElement("tr");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.className = "row-check";
      cb.checked = selected.has(r.id);
      cb.setAttribute("aria-label", `${r.title} 선택`);
      cb.addEventListener("change", () => {
        if (cb.checked) selected.add(r.id); else selected.delete(r.id);
        tr.classList.toggle("is-checked", cb.checked);
        updateBar();
      });
      tr.classList.toggle("is-checked", cb.checked);
      const c0 = document.createElement("td");
      c0.className = "col-check";
      c0.append(cb);
      const titleCell = td("", "sel-title");
      const t = document.createElement("div");
      t.textContent = r.title;
      const sub = document.createElement("div");
      sub.className = "sel-sub";
      sub.textContent = [r.code, r.author].filter(Boolean).join(" · ");
      titleCell.append(t, sub);
      const lv = td(r.difficulty || "—", `text-center ${levelClass(r.difficulty)}`);
      tr.append(c0, titleCell, mark(r.collected), td(r.categories.join(", ") || "—", "sel-cats"),
                lv, mark(r.embedded), td(r.year ? String(r.year) : "—", "text-center"));
      tbody.append(tr);
    });
    pager.textContent = "";
    if (data.pages > 1) {
      const mk = (label, p, disabled) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn-sm-syn";
        b.textContent = label;
        b.disabled = disabled;
        b.addEventListener("click", () => load(p));
        return b;
      };
      const info = document.createElement("span");
      info.className = "sel-page-info";
      info.textContent = `${data.page} / ${data.pages}`;
      pager.append(mk("이전", data.page - 1, data.page <= 1), info, mk("다음", data.page + 1, data.page >= data.pages));
    }
    updateBar();
  }

  async function load(p = 1) {
    page = p;
    root.classList.add("is-loading");
    try {
      const res = await fetch(params({ page }));
      render(await res.json());
    } catch (_) {
      msg.textContent = "도서 목록을 불러오지 못했습니다.";
    } finally {
      root.classList.remove("is-loading");
    }
  }

  q.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => load(1), 300); });
  q.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });
  status.addEventListener("change", () => load(1));
  jobSel.addEventListener("change", updateBar);
  checkAll.addEventListener("change", () => {
    tbody.querySelectorAll(".row-check").forEach((cb) => {
      if (cb.checked !== checkAll.checked) { cb.checked = checkAll.checked; cb.dispatchEvent(new Event("change")); }
    });
  });
  clearBtn.addEventListener("click", () => { selected.clear(); load(page); });
  allBtn.addEventListener("click", async () => {
    try {
      const data = await (await fetch(params({ ids: 1 }))).json();
      data.ids.forEach((id) => selected.add(id));
      msg.textContent = data.truncated ? `최대 ${data.ids.length}권까지만 선택했어요.` : `${data.ids.length}권을 선택했어요.`;
      load(page);
    } catch (_) { msg.textContent = "선택하지 못했습니다."; }
  });

  runBtn.addEventListener("click", () => {
    const handler = JOB_HANDLERS[jobSel.value];
    if (!handler || !selected.size) return;
    const label = jobSel.options[jobSel.selectedIndex].text;
    if (handler.running) { msg.textContent = `${label} 작업이 이미 진행 중입니다.`; return; }
    if (!confirm(`선택한 ${selected.size}권에 "${label}" 작업을 실행할까요?`)) return;
    handler.runSelected([...selected]);
    msg.textContent = `${label} 작업을 시작했어요. 진행 상황은 아래 작업 카드에 표시됩니다.`;
    document.getElementById(`${jobSel.value}Card`)?.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  load(1);
})();

// ── 썸네일 일괄 갱신 섹션 ────────────────────────────────────
(function () {
  const btn        = document.getElementById("btnSyncThumb");
  const statusBadge = document.getElementById("thumbSyncStatus");

  btn.addEventListener("click", async () => {
    if (btn.disabled) return;
    btn.disabled = true;
    statusBadge.className = "status-badge running";
    statusBadge.textContent = "갱신 시작 중...";

    try {
      const res  = await fetch(SYNC_THUMBNAILS_URL, {
        method: "POST",
        headers: { "X-CSRFToken": CSRF_TOKEN },
      });
      const data = await res.json();
      if (data.ok) {
        statusBadge.className = "status-badge done";
        statusBadge.textContent = data.message || "백그라운드 갱신 시작됨";
      } else {
        statusBadge.className = "status-badge failed";
        statusBadge.textContent = data.message || "이미 갱신 중입니다.";
      }
    } catch (e) {
      statusBadge.className = "status-badge failed";
      statusBadge.textContent = "서버 연결 실패";
    } finally {
      btn.disabled = false;
    }
  });
})();

// ── 통계 카드 팝오버 ─────────────────────────────────────────
(function () {
  const overlay  = document.getElementById("statPopoverOverlay");
  const titleEl  = document.getElementById("statPopoverTitle");
  const countEl  = document.getElementById("statPopoverCount");
  const body     = document.getElementById("statPopoverBody");
  const closeBtn = document.getElementById("statPopoverClose");

  function closePopover() {
    overlay.classList.remove("open");
    body.innerHTML = '<p class="stat-popover-loading">불러오는 중...</p>';
  }

  closeBtn.addEventListener("click", closePopover);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) closePopover(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePopover(); });

  document.querySelectorAll(".stat-card-issue[data-popover-type]").forEach(card => {
    card.addEventListener("click", async () => {
      const type  = card.dataset.popoverType;
      const title = card.dataset.popoverTitle;
      titleEl.textContent = title;
      countEl.textContent = "";
      body.innerHTML = '<p class="stat-popover-loading">불러오는 중...</p>';
      overlay.classList.add("open");

      try {
        const res  = await fetch(BOOKS_LIST_URL + "?type=" + type);
        const data = await res.json();

        if (!res.ok || !data.books) {
          body.innerHTML = `<p class="stat-popover-empty">오류: ${escHtml(data.error || "알 수 없는 오류")}</p>`;
          return;
        }

        countEl.textContent = `(${data.books.length}권)`;

        if (!data.books.length) {
          body.innerHTML = '<p class="stat-popover-empty">해당 도서가 없습니다.</p>';
          return;
        }

        body.innerHTML = data.books.map(b => `
          <a href="${escHtml(b.url)}" class="stat-popover-item" target="_blank" rel="noopener">
            <span class="stat-popover-code">${escHtml(b.book_code)}</span>
            <span class="stat-popover-title">${escHtml(b.title)}</span>
          </a>`).join("");
      } catch (e) {
        body.innerHTML = `<p class="stat-popover-empty">서버 연결 실패: ${escHtml(e.message)}</p>`;
      }
    });
  });
})();
})();
