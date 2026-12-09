/* ============================================================
   READ:ME — 통계 페이지 보기 전환 + AI 챗봇 통계 (templates/books/stats.html)
   - "도서 통계" / "AI 챗봇 통계" 전환 (주소 #chat 이면 챗봇 통계로 시작)
   - 챗봇 통계는 처음 열 때 CHAT_STATS_API_URL에서 불러옴 (기간 버튼·날짜 지정으로 다시 조회)
   - 데이터: chat/query_stats.py summary()
   ============================================================ */
(function () {
  "use strict";

  const PALETTE = [
    "#6366F1", "#14B8A6", "#F59E0B", "#EF4444", "#8B5CF6",
    "#06B6D4", "#10B981", "#F97316", "#EC4899", "#84CC16",
    "#3B82F6", "#A855F7", "#E11D48", "#0EA5E9", "#D97706",
  ];
  const DIFF_ORDER = JSON.parse(document.getElementById("difficulty-order").textContent);
  const DIFF_PALETTE = ["#10B981", "#3B82F6", "#F59E0B", "#EF4444"];

  const root = document.getElementById("chatStats");
  const bookView = document.getElementById("bookStats");
  const titleEl = document.getElementById("statsTitle");
  if (!root || !bookView) return;

  const $ = (id) => document.getElementById(id);
  const charts = {};
  let loaded = false;
  let lastData = null;
  let query = { period: root.querySelector(".period-btn.active")?.dataset.period || "30d" };
  let groupQuery = {};   // { group, cohort } — 기간과 따로 유지

  // ── 보기 전환 ──
  function showView(view) {
    const chat = view === "chat";
    bookView.hidden = chat;
    root.hidden = !chat;
    titleEl.textContent = chat ? "AI 챗봇 통계" : "도서 통계";
    document.querySelectorAll(".view-btn").forEach((b) => {
      const on = b.dataset.view === view;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    history.replaceState(null, "", chat ? "#chat" : location.pathname + location.search);
    if (chat && !loaded) { loaded = true; load(); }
    else if (chat && lastData) renderActiveTab();   // 숨겨져 있던 캔버스 크기 다시 맞춤
  }
  document.querySelectorAll(".view-btn").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));

  // ── 챗봇 통계 안의 탭 ──
  root.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      root.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      root.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $("ctab-" + btn.dataset.tab).classList.add("active");
      renderActiveTab();
    });
  });

  // ── 기간 ──
  root.querySelectorAll(".period-btn[data-period]").forEach((btn) => {
    btn.addEventListener("click", () => {
      root.querySelectorAll(".period-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("chatStart").value = "";
      $("chatEnd").value = "";
      query = { period: btn.dataset.period };
      load();
    });
  });
  $("chatRangeApply").addEventListener("click", () => {
    const start = $("chatStart").value, end = $("chatEnd").value;
    if (!start && !end) return;
    root.querySelectorAll(".period-btn").forEach((b) => b.classList.remove("active"));
    $("chatRangeApply").classList.add("active");
    query = { start, end };
    load();
  });

  // ── 그룹 (매니저 / 교육과정 → 기수) ──
  const groupData = JSON.parse(document.getElementById("chat-groups")?.textContent || '{"courses":[]}');
  const groupSel = $("chatGroup"), cohortSel = $("chatCohort");
  function fillCohorts(courseId) {
    const course = groupData.courses.find((c) => String(c.id) === courseId);
    cohortSel.replaceChildren(new Option("전체 기수", ""));
    (course?.cohorts || []).forEach((n) => cohortSel.add(new Option(`${n}기`, String(n))));
    cohortSel.hidden = !course || !course.cohorts.length;
  }
  function readGroup() {
    groupQuery = {};
    if (groupSel.value) groupQuery.group = groupSel.value;
    if (!cohortSel.hidden && cohortSel.value) groupQuery.cohort = cohortSel.value;
  }
  groupSel.addEventListener("change", () => { fillCohorts(groupSel.value); readGroup(); load(); });
  cohortSel.addEventListener("change", () => { readGroup(); load(); });

  async function load() {
    root.classList.add("is-loading");
    try {
      const res = await fetch(`${CHAT_STATS_API_URL}?${new URLSearchParams({ ...query, ...groupQuery })}`);
      if (!res.ok) throw new Error(res.status);
      lastData = await res.json();
      fillSummary(lastData);
      renderActiveTab();
    } catch (_) {
      $("chatRangeLabel").textContent = "통계를 불러오지 못했습니다.";
    } finally {
      root.classList.remove("is-loading");
    }
  }

  function fillSummary(d) {
    const r = d.range;
    $("chatRangeLabel").textContent = r.start ? `${r.label} · ${r.start} ~ ${r.end}` : r.label;
    $("c-total").textContent = d.total.toLocaleString();
    $("c-total-sub").textContent = d.total ? `후속 질문 ${d.followups.toLocaleString()}건 포함` : "기간 내 질문";
    $("c-avg").textContent = d.daily_avg.toLocaleString();
    const topTopic = d.topics[0], topIntent = d.intents[0];
    $("c-top-topic-cnt").textContent = topTopic ? topTopic.count.toLocaleString() : "—";
    $("c-top-topic").textContent = topTopic ? topTopic.name : "—";
    $("c-top-intent-cnt").textContent = topIntent ? topIntent.count.toLocaleString() : "—";
    $("c-top-intent").textContent = topIntent ? topIntent.name : "—";
    $("chatEmpty").hidden = d.total > 0;
  }

  // ── 차트 ──
  const tooltip = (unit, axis) => ({ callbacks: { label: (ctx) => ` ${ctx.parsed[axis].toLocaleString()}${unit}` } });

  function draw(id, config) {
    if (charts[id]) charts[id].destroy();
    charts[id] = new Chart($(id), config);
  }

  function hbar(id, rows, unit = "건") {
    draw(id, {
      type: "bar",
      data: {
        labels: rows.map((r) => r.name),
        datasets: [{ data: rows.map((r) => r.count), backgroundColor: rows.map((_, i) => PALETTE[i % PALETTE.length]), borderRadius: 4 }],
      },
      options: {
        indexAxis: "y", responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false }, tooltip: tooltip(unit, "x") },
        scales: { x: { beginAtZero: true, ticks: { precision: 0 } }, y: { ticks: { autoSkip: false } } },
      },
    });
  }

  function donut(id, labels, values, colors) {
    draw(id, {
      type: "doughnut",
      data: { labels, datasets: [{ data: values, backgroundColor: colors, borderWidth: 2 }] },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: "58%",
        plugins: {
          legend: { position: "right" },
          tooltip: { callbacks: { label: (ctx) => ` ${ctx.label}: ${ctx.parsed.toLocaleString()}건` } },
        },
      },
    });
  }

  // 90일이 넘으면 주 단위(월요일 시작)로 묶음
  function bucketDaily(daily) {
    if (daily.length <= 90) return daily.map((d) => ({ name: d.date.slice(5), count: d.count }));
    const weeks = new Map();
    daily.forEach((d) => {
      const dt = new Date(d.date + "T00:00:00");
      dt.setDate(dt.getDate() - ((dt.getDay() + 6) % 7));
      const key = dt.toISOString().slice(0, 10);
      weeks.set(key, (weeks.get(key) || 0) + d.count);
    });
    return [...weeks].map(([k, n]) => ({ name: k + " 주", count: n }));
  }

  const renderers = {
    topic: (d) => hbar("chatTopicChart", d.topics.slice(0, 20)),
    intent: (d) => donut("chatIntentChart", d.intents.map((r) => r.name), d.intents.map((r) => r.count),
                         d.intents.map((_, i) => PALETTE[i % PALETTE.length])),
    domain: (d) => {
      hbar("chatDomainChart", d.domains);
      const levels = DIFF_ORDER.filter((lv) => d.levels[lv]);
      const none = d.levels[""] || 0;
      donut("chatLevelChart",
            [...levels, ...(none ? ["언급 없음"] : [])],
            [...levels.map((lv) => d.levels[lv]), ...(none ? [none] : [])],
            [...levels.map((lv) => DIFF_PALETTE[DIFF_ORDER.indexOf(lv) % DIFF_PALETTE.length]), ...(none ? ["#CBD5E1"] : [])]);
    },
    daily: (d) => {
      const rows = bucketDaily(d.daily);
      draw("chatDailyChart", {
        type: "line",
        data: {
          labels: rows.map((r) => r.name),
          datasets: [{ data: rows.map((r) => r.count), borderColor: "#6366F1", backgroundColor: "rgba(99,102,241,.12)",
                       fill: true, tension: .3, pointRadius: rows.length > 45 ? 0 : 3 }],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { display: false }, tooltip: tooltip("건", "y") },
          scales: { y: { beginAtZero: true, ticks: { precision: 0 } }, x: { ticks: { maxTicksLimit: 12 } } },
        },
      });
    },
    book: (d) => hbar("chatBookChart", d.books, "회"),
  };

  function renderActiveTab() {
    if (!lastData) return;
    const tab = root.querySelector(".tab-btn.active")?.dataset.tab || "topic";
    renderers[tab](lastData);
  }

  if (location.hash === "#chat") showView("chat");
})();
