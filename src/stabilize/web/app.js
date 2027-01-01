/* stabilize interactive workbench frontend (zero external dependencies, EN/KO/ZH) */
"use strict";

const SESSION_KEY = "stabilize_session_id";
const LANG_KEY = "stabilize_lang";
let sessionId = sessionStorage.getItem(SESSION_KEY) || "";
let currentLang = "en";
let currentThemeMode = localStorage.getItem("stabilize_theme") || "auto";

let liveState = null;
let liveEventSource = null;
let liveStreaming = false;
let livePolling = false;
let portfolioState = null;
let orderbookState = null;
let l3State = null;
let wheelState = null;
let alertsState = null;
let corralState = null;
let cookState = null;
let mementoState = null;
let bmqState = null;
let memrayState = null;
let causalState = null;
let rtlState = null;
let telemetryState = null;
let execState = null;
let diffState = null;
let benchState = null;
let selectedCycleIdx = 0;
let selectedNodeId = null;

function t(key, params = {}) {
  const dicts = window.STABILIZE_I18N || {};
  const dict = dicts[currentLang] || dicts.en || {};
  const fallback = (dicts.en && dicts.en[key]) || key;
  let template = Object.hasOwn(dict, key) ? dict[key] : fallback;
  for (const [k, v] of Object.entries(params)) {
    template = template.replaceAll(`{${k}}`, String(v));
  }
  return template;
}

function formatServerNote(data) {
  if (!data) return "";
  if (data.note_key) {
    const params = { ...(data.note_params || {}) };
    if (params.side) params.side = t(`side.${params.side}`);
    if (params.regime) params.regime = t(`regime.${params.regime}`);
    return t(data.note_key, params);
  }
  return data.note || "";
}

function detectInitialLang() {
  const urlLang = new URLSearchParams(window.location.search).get("lang");
  if (urlLang && Object.hasOwn(window.STABILIZE_I18N || {}, urlLang)) return urlLang;
  const saved = localStorage.getItem(LANG_KEY);
  if (saved && Object.hasOwn(window.STABILIZE_I18N || {}, saved)) return saved;
  const nav = (navigator.language || "en").toLowerCase();
  if (nav.startsWith("ko")) return "ko";
  if (nav.startsWith("zh")) return "zh";
  return "en";
}

function announce(msg) {
  const el = document.getElementById("live-announcer");
  if (el) {
    el.textContent = "";
    requestAnimationFrame(() => {
      el.textContent = msg;
    });
  }
}

function escapeHtml(text) {
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (sessionId) headers["X-Session-Id"] = sessionId;
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, { ...options, headers });
  const newSid = resp.headers.get("X-Session-Id");
  if (newSid && newSid !== sessionId) {
    sessionId = newSid;
    sessionStorage.setItem(SESSION_KEY, sessionId);
    updateExportLinks();
  }
  const data = await resp.json();
  if (!resp.ok) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

function updateExportLinks() {
  const q = sessionId ? `?session=${encodeURIComponent(sessionId)}` : "";
  const dotLink = document.getElementById("export-dot-link");
  const perfLink = document.getElementById("export-perfetto-link");
  const ssLink = document.getElementById("export-speedscope-link");
  const vcdLink = document.getElementById("export-vcd-link");
  if (dotLink) dotLink.href = `/api/portfolio/export/dot${q}`;
  if (perfLink) perfLink.href = `/api/portfolio/export/perfetto${q}`;
  if (ssLink) ssLink.href = `/api/portfolio/export/speedscope${q}`;
  if (vcdLink) vcdLink.href = `/api/portfolio/export/vcd${q}`;
}

/* ---------------- Language Switcher ---------------- */

function updateDocumentTitle() {
  const activeTab = document.querySelector('#workbench-tablist [aria-selected="true"]');
  if (activeTab) {
    document.title = `${activeTab.textContent.trim()} | stabilize`;
  } else {
    document.title = t("meta.title");
  }
}

function applyLanguage(lang) {
  if (!Object.hasOwn(window.STABILIZE_I18N || {}, lang)) lang = "en";
  currentLang = lang;
  localStorage.setItem(LANG_KEY, lang);
  const dict = window.STABILIZE_I18N[lang];
  document.documentElement.lang = dict.htmlLang || lang;

  const sel = document.getElementById("lang-select");
  if (sel && sel.value !== lang) sel.value = lang;

  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (key) el.textContent = t(key);
  });
  document.querySelectorAll("[data-i18n-html]").forEach((el) => {
    const key = el.getAttribute("data-i18n-html");
    if (key) el.innerHTML = t(key);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    const key = el.getAttribute("data-i18n-aria");
    if (key) el.setAttribute("aria-label", t(key));
  });

  updateThemeButtonLabel();
  updateDocumentTitle();

  // Live re-render of all loaded dynamic views without losing session state
  updateLiveStreamControls();
  if (liveState) renderLiveFeed(liveState);
  if (portfolioState) renderPortfolio(portfolioState, { keepCycle: true });
  if (orderbookState) renderOrderBook(orderbookState);
  if (l3State) renderL3Book(l3State);
  if (wheelState) renderWheel(wheelState);
  if (alertsState) renderAlerts(alertsState);
  if (corralState) renderCorral(corralState);
  if (cookState) renderCook(cookState);
  if (mementoState) renderMemento(mementoState);
  if (bmqState) renderBlazingMQ(bmqState);
  if (memrayState) renderMemray(memrayState);
  if (causalState) renderCausal(causalState);
  if (rtlState) renderRtl(rtlState);
  if (telemetryState) renderTelemetry(telemetryState);
  if (execState) renderExecution(execState);
  if (diffState) renderDiffResult(diffState);
  if (benchState) renderBenchResult(benchState);
}

function initLanguageSwitcher() {
  const sel = document.getElementById("lang-select");
  applyLanguage(detectInitialLang());
  sel.addEventListener("change", () => {
    applyLanguage(sel.value);
  });
}

/* ---------------- Theme Toggle (Auto / Light / Dark) ---------------- */

function updateThemeButtonLabel() {
  const lbl = document.getElementById("theme-label");
  const btn = document.getElementById("theme-toggle");
  if (lbl) lbl.textContent = t(`theme.${currentThemeMode}`);
  if (btn) btn.setAttribute("aria-pressed", String(currentThemeMode === "dark"));
}

function initThemeToggle() {
  const modes = ["auto", "light", "dark"];
  const btn = document.getElementById("theme-toggle");

  function applyTheme(m) {
    currentThemeMode = m;
    if (m === "auto") {
      document.documentElement.removeAttribute("data-theme");
    } else {
      document.documentElement.setAttribute("data-theme", m);
    }
    updateThemeButtonLabel();
  }

  applyTheme(currentThemeMode);
  btn.addEventListener("click", () => {
    const next = modes[(modes.indexOf(currentThemeMode) + 1) % modes.length];
    localStorage.setItem("stabilize_theme", next);
    applyTheme(next);
    if (liveState) renderLiveFeed(liveState);
    if (portfolioState) renderPortfolio(portfolioState, { keepCycle: true });
    if (corralState) renderCorral(corralState);
  });
}

/* ---------------- Accessible Tabs (focusgroup + keyboard fallback) ---------------- */

function initTabs() {
  const tablist = document.getElementById("workbench-tablist");
  const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
  const panels = tabs.map((tab) => document.getElementById(tab.dataset.panel));

  function selectTab(targetTab, { moveFocus = false } = {}) {
    tabs.forEach((tab, idx) => {
      const isSelected = tab === targetTab;
      tab.setAttribute("aria-selected", String(isSelected));
      tab.toggleAttribute("focusgroupstart", isSelected);
      tab.tabIndex = isSelected ? 0 : -1;
      const panel = panels[idx];
      if (isSelected) {
        panel.removeAttribute("hidden");
        panel.tabIndex = 0;
      } else {
        panel.hidden = "until-found";
        panel.removeAttribute("tabindex");
      }
    });
    targetTab.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (moveFocus) targetTab.focus();
    updateDocumentTitle();
  }

  tabs.forEach((tab, idx) => {
    tab.tabIndex = idx === 0 ? 0 : -1;
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (ev) => {
      let nextIdx = -1;
      if (ev.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
      else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (ev.key === "Home") nextIdx = 0;
      else if (ev.key === "End") nextIdx = tabs.length - 1;
      if (nextIdx !== -1) {
        ev.preventDefault();
        selectTab(tabs[nextIdx], { moveFocus: true });
      }
    });
  });

  panels.forEach((panel, idx) => {
    panel.addEventListener("beforematch", () => selectTab(tabs[idx]));
  });
}

/* ---------------- Tab 1: DAG & Portfolio Greeks ---------------- */

function syncPortfolioInputs(inputs) {
  const map = [
    ["inp-aapl", "out-aapl", inputs.aapl.toFixed(2)],
    ["inp-nvda", "out-nvda", inputs.nvda.toFixed(2)],
    ["inp-vix", "out-vix", inputs.vix.toFixed(2)],
  ];
  for (const [inpId, outId, formatted] of map) {
    document.getElementById(inpId).value = formatted;
    document.getElementById(outId).textContent = formatted;
  }
  document.getElementById("inp-cutoff").value = String(inputs.cutoff_tol);
  document.getElementById("inp-clock-step").value = "0";
}

function renderNodeInspector(state) {
  const el = document.getElementById("node-inspector");
  if (!el) return;
  if (selectedNodeId === null) {
    el.textContent = t("dag.inspectorHint");
    return;
  }
  const node = state.nodes.find((item) => item.id === selectedNodeId);
  if (!node) {
    selectedNodeId = null;
    el.textContent = t("dag.inspectorHint");
    return;
  }
  el.innerHTML = t("dag.nodeInspector", {
    id: node.id,
    label: escapeHtml(node.label),
    kind: escapeHtml(node.kind),
    height: node.height,
    cutoff: escapeHtml(node.cutoff),
    observed: node.observed,
    recomputed: node.recomputed_at,
    changed: node.changed_at,
    value: escapeHtml(node.value),
  });
}

function renderDAG(state, cycle) {
  const svg = document.getElementById("dag-svg");
  const statusMap = new Map();
  if (cycle) {
    for (const ev of cycle.events) statusMap.set(ev.id, ev.outcome);
  }

  const byH = new Map();
  for (const n of state.nodes) {
    if (!byH.has(n.height)) byH.set(n.height, []);
    byH.get(n.height).push(n);
  }
  const heights = Array.from(byH.keys()).sort((a, b) => a - b);
  const nodeW = 148;
  const nodeH = 44;
  const colGap = 18;
  const rowGap = 72;
  const pad = 26;
  const maxCols = Math.max(1, ...heights.map((h) => byH.get(h).length));
  const width = Math.max(660, pad * 2 + maxCols * (nodeW + colGap) + 28);
  const height = Math.max(290, pad * 2 + Math.max(1, heights.length) * rowGap + nodeH);

  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

  const pos = new Map();
  heights.forEach((h, rIdx) => {
    const row = byH.get(h);
    const totalW = row.length * nodeW + (row.length - 1) * colGap;
    const startX = 36 + (width - 36 - totalW) / 2;
    const y = height - pad - nodeH - rIdx * rowGap;
    row.forEach((n, cIdx) => pos.set(n.id, { x: startX + cIdx * (nodeW + colGap), y }));
  });

  const cs = getComputedStyle(document.documentElement);
  const surface = cs.getPropertyValue("--surface").trim() || "#ffffff";
  const border = cs.getPropertyValue("--border").trim() || "#cbd5e1";
  const text = cs.getPropertyValue("--text").trim() || "#0f172a";
  const muted = cs.getPropertyValue("--muted").trim() || "#64748b";
  const cobalt = cs.getPropertyValue("--cobalt").trim() || "#1d4ed8";
  const cobaltSoft = cs.getPropertyValue("--cobalt-soft").trim() || "#dbeafe";
  const emerald = cs.getPropertyValue("--emerald").trim() || "#15803d";
  const emeraldSoft = cs.getPropertyValue("--emerald-soft").trim() || "#dcfce7";
  const amber = cs.getPropertyValue("--amber").trim() || "#b45309";

  const parts = [
    `<title>${escapeHtml(t("dag.svgTitle", { nodes: state.nodes.length, heights: heights.length }))}</title>`,
    `<defs><marker id="dag-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 L10 5 L0 10 Z" fill="${muted}" opacity="0.7"/></marker></defs>`,
  ];

  heights.forEach((h, rIdx) => {
    const y = height - pad - nodeH - rIdx * rowGap + 26;
    parts.push(`<text x="10" y="${y}" fill="${muted}" font-family="IBM Plex Mono, monospace" font-size="11">h=${h}</text>`);
  });

  for (const e of state.edges) {
    const a = pos.get(e.src);
    const b = pos.get(e.dst);
    if (!a || !b) continue;
    const x1 = a.x + nodeW / 2;
    const y1 = a.y;
    const x2 = b.x + nodeW / 2;
    const y2 = b.y + nodeH;
    const active = statusMap.get(e.src) === "changed";
    parts.push(
      `<path d="M${x1},${y1} C${x1},${(y1 + y2) / 2} ${x2},${(y1 + y2) / 2} ${x2},${y2}" ` +
        `fill="none" stroke="${active ? cobalt : muted}" stroke-opacity="${active ? 0.85 : 0.45}" ` +
        `stroke-width="${active ? 1.9 : 1.25}" marker-end="url(#dag-arrow)" />`
    );
  }

  for (const n of state.nodes) {
    const p = pos.get(n.id);
    const st = statusMap.get(n.id);
    const fill = st === "changed" ? cobaltSoft : st === "cutoff" ? emeraldSoft : surface;
    const stroke = n.observed ? amber : st === "changed" ? cobalt : st === "cutoff" ? emerald : border;
    const strokeW = n.observed ? 2.2 : st ? 1.8 : 1.2;
    const lbl = n.label.length > 19 ? `${n.label.slice(0, 17)}…` : n.label;
    parts.push(
      `<g class="dag-node-group" data-node-id="${n.id}" transform="translate(${p.x},${p.y})">` +
        `<rect width="${nodeW}" height="${nodeH}" rx="7" fill="${fill}" stroke="${stroke}" stroke-width="${strokeW}" />` +
        `<text x="9" y="18" fill="${text}" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="600">${escapeHtml(lbl)}</text>` +
        `<text x="9" y="34" fill="${muted}" font-family="IBM Plex Sans, sans-serif" font-size="10">${escapeHtml(n.kind)} · ${escapeHtml(n.cutoff)}</text>` +
      `</g>`
    );
  }

  svg.innerHTML = parts.join("");
  svg.querySelectorAll(".dag-node-group").forEach((g) => {
    g.addEventListener("click", () => {
      selectedNodeId = Number(g.getAttribute("data-node-id"));
      renderNodeInspector(state);
    });
  });
}

function renderCycleSelection(state, idx) {
  selectedCycleIdx = idx;
  const cycles = state.cycles || [];
  const slider = document.getElementById("cycle-slider");
  slider.max = String(Math.max(0, cycles.length - 1));
  slider.value = String(idx);

  const cycle = cycles[idx] || null;
  document.getElementById("cycle-idx-label").textContent = cycle ? `#${cycle.num}` : "—";
  document.getElementById("cycle-summary").textContent = cycle
    ? t("dag.cycleSummary", {
        num: cycle.num,
        recomputed: cycle.recomputed,
        total: state.nodes.length,
        cutoff: cycle.cutoff,
        dur: cycle.dur_us,
      })
    : t("dag.nodesOnly", { total: state.nodes.length });

  renderDAG(state, cycle);

  const tbody = document.getElementById("cycle-events-body");
  if (!cycle || !cycle.events.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">${escapeHtml(t("dag.noEvents"))}</td></tr>`;
    return;
  }
  tbody.innerHTML = cycle.events
    .map(
      (ev) =>
        `<tr><td class="mono">h=${ev.height}</td><td class="mono">${escapeHtml(ev.label)}</td>` +
        `<td><span class="badge ${ev.outcome === "cutoff" ? "badge-cutoff" : "badge-changed"}">${escapeHtml(t(`outcome.${ev.outcome}`))}</span></td>` +
        `<td class="mono">${ev.dur_us} µs</td></tr>`
    )
    .join("");
}

function renderPortfolio(state, { keepCycle = false } = {}) {
  portfolioState = state;
  syncPortfolioInputs(state.inputs);

  const m = state.metrics;
  const st = state.stats;
  const regimeLabel = t(`regime.${m.regime}`);
  const alertLabel = t(`alert.${m.risk_alert}`);

  const kpis = [
    [t("dag.kpiPv"), `$${m.net_pv.toLocaleString(undefined, { minimumFractionDigits: 2 })}`, "accent-cobalt"],
    [t("dag.kpiDelta"), `${m.net_delta >= 0 ? "+" : ""}${m.net_delta.toFixed(3)}`, ""],
    [t("dag.kpiRegime"), `${regimeLabel} (${m.eff_vol_pct.toFixed(1)}%)`, m.regime === "STRESS" ? "accent-amber" : "accent-emerald"],
    [t("dag.kpiAlert"), alertLabel, m.risk_alert === "HEDGE_REQUIRED" ? "accent-crimson" : "accent-emerald"],
    [t("dag.kpiStabs"), t("dag.cyclesUnit", { n: st.stabilizations }), ""],
    [t("dag.kpiCutoffs"), `${st.total_cutoff} / ${st.total_invalidated}`, "accent-emerald"],
  ];

  document.getElementById("dag-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("dag-note").textContent =
    formatServerNote(state) +
    t("dag.noteSuffix", {
      clock: state.inputs.clock_days.toFixed(2),
      safe: m.safe_ratio.toFixed(4),
    });

  document.getElementById("positions-body").innerHTML = [
    ["AAPL 195C (+100)", m.aapl_call],
    ["NVDA 130P (+150)", m.nvda_put],
  ]
    .map(
      ([name, g]) =>
        `<tr><th scope="row">${escapeHtml(name)}</th><td class="mono">$${g.price.toFixed(3)}</td>` +
        `<td class="mono">${g.delta.toFixed(4)}</td><td class="mono">${g.gamma.toFixed(5)}</td>` +
        `<td class="mono">$${g.position_value.toLocaleString(undefined, { minimumFractionDigits: 2 })}</td></tr>`
    )
    .join("");

  document.getElementById("dag-patdiff").textContent = state.patdiff || t("dag.noDiff");
  renderNodeInspector(state);

  const lastIdx = Math.max(0, (state.cycles || []).length - 1);
  const targetIdx = keepCycle ? Math.min(selectedCycleIdx, lastIdx) : lastIdx;
  renderCycleSelection(state, targetIdx);
}

function initPortfolioTab() {
  for (const [inpId, outId] of [
    ["inp-aapl", "out-aapl"],
    ["inp-nvda", "out-nvda"],
    ["inp-vix", "out-vix"],
  ]) {
    const inp = document.getElementById(inpId);
    const out = document.getElementById(outId);
    inp.addEventListener("input", () => {
      out.textContent = Number(inp.value).toFixed(2);
    });
  }

  document.getElementById("dag-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const payload = {
      action: "update",
      aapl: Number(document.getElementById("inp-aapl").value),
      nvda: Number(document.getElementById("inp-nvda").value),
      vix: Number(document.getElementById("inp-vix").value),
      cutoff_tol: Number(document.getElementById("inp-cutoff").value),
      advance_days: Number(document.getElementById("inp-clock-step").value),
    };
    const data = await apiFetch("/api/portfolio", { method: "POST", body: JSON.stringify(payload) });
    renderPortfolio(data);
    announce(t("dag.announceStabilized", { n: data.stats.stabilizations }));
  });

  document.querySelectorAll("[data-dag-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-dag-action");
      const data = await apiFetch("/api/portfolio", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderPortfolio(data);
      announce(formatServerNote(data));
    });
  });

  document.getElementById("dag-reset-btn").addEventListener("click", async () => {
    selectedNodeId = null;
    const data = await apiFetch("/api/portfolio", {
      method: "POST",
      body: JSON.stringify({ action: "reset" }),
    });
    renderPortfolio(data);
    announce(t("dag.announceReset"));
  });

  document.getElementById("cycle-slider").addEventListener("input", (ev) => {
    if (portfolioState) {
      renderCycleSelection(portfolioState, Number(ev.target.value));
    }
  });
}

/* ---------------- Tab 2: L2 Order Book (IncrMap) ---------------- */

function renderOrderBook(data) {
  orderbookState = data;
  const kpis = [
    [t("book.kpiBbo"), `$${data.best_bid.toFixed(2)} / $${data.best_ask.toFixed(2)}`, "accent-cobalt"],
    [t("book.kpiSpread"), `$${data.spread.toFixed(2)}`, ""],
    [t("book.kpiBidNotional"), `$${data.near_bid_notional.toLocaleString()}`, "accent-emerald"],
    [t("book.kpiAskNotional"), `$${data.near_ask_notional.toLocaleString()}`, "accent-crimson"],
    [t("book.kpiImbalance"), `${data.imbalance >= 0 ? "+" : ""}${data.imbalance.toFixed(4)}`, data.imbalance >= 0 ? "accent-emerald" : "accent-crimson"],
    [t("book.kpiEvals"), t("book.evalsVal", { last: data.last_tick_map_evals, total: data.total_levels }), "accent-amber"],
  ];
  document.getElementById("book-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("book-note").textContent =
    formatServerNote(data) +
    t("book.noteSuffix", { cycles: data.stabilizations, total: data.total_map_evals });

  const renderRows = (rows) =>
    rows
      .map(
        (r) =>
          `<tr><td class="mono">$${r.price.toFixed(2)}</td><td class="mono">${r.qty.toFixed(0)}</td>` +
          `<td>${r.in_band ? `<span class="badge badge-band">${escapeHtml(t("book.bandIn"))}</span>` : `<span class="muted">${escapeHtml(t("book.bandOut"))}</span>`}</td></tr>`
      )
      .join("");

  document.getElementById("bids-body").innerHTML = renderRows(data.bids);
  document.getElementById("asks-body").innerHTML = renderRows(data.asks);
}

function initOrderBookTab() {
  document.getElementById("book-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const payload = {
      action: "quote",
      side: document.getElementById("book-side").value,
      price: Number(document.getElementById("book-price").value),
      qty: Number(document.getElementById("book-qty").value),
    };
    const data = await apiFetch("/api/orderbook", { method: "POST", body: JSON.stringify(payload) });
    renderOrderBook(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-book-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-book-action");
      const data = await apiFetch("/api/orderbook", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderOrderBook(data);
      announce(formatServerNote(data));
    });
  });
}

/* ---------------- Tab 2b: Level-3 BookBuilder (FIFO) ---------------- */

function renderL3Book(data) {
  l3State = data;
  const kpis = [
    [t("l3.kpiOrders"), String(data.order_count), "accent-cobalt"],
    [
      t("l3.kpiBbo"),
      `$${data.best_bid.toFixed(2)} (${data.best_bid_qty.toFixed(0)}) / $${data.best_ask.toFixed(2)} (${data.best_ask_qty.toFixed(0)})`,
      "",
    ],
    [t("l3.kpiSpread"), `$${data.spread.toFixed(2)}`, ""],
    [
      t("l3.kpiImb"),
      `${data.imbalance >= 0 ? "+" : ""}${data.imbalance.toFixed(4)}`,
      data.imbalance >= 0 ? "accent-emerald" : "accent-crimson",
    ],
  ];
  document.getElementById("l3-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("l3-note").textContent = formatServerNote(data);

  const tbody = document.getElementById("l3-orders-body");
  if (!data.orders.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">${escapeHtml(t("l3.noOrders"))}</td></tr>`;
  } else {
    tbody.innerHTML = data.orders
      .map(
        (o) =>
          `<tr>` +
          `<td class="mono">#${o.order_id}</td>` +
          `<td><span class="badge ${o.side === "bid" ? "badge-ok" : "badge-firing"}">${escapeHtml(t(`side.${o.side}`))}</span></td>` +
          `<td class="mono">$${o.price.toFixed(2)}</td>` +
          `<td class="mono">${o.qty.toFixed(0)}</td>` +
          `<td><div class="inline-actions">` +
          `<button type="button" class="btn-mini" data-l3-op="execute" data-oid="${o.order_id}">${escapeHtml(t("l3.btnFill"))}</button>` +
          `<button type="button" class="btn-mini" data-l3-op="shrink" data-oid="${o.order_id}" data-qty="${o.qty}">${escapeHtml(t("l3.btnShrink"))}</button>` +
          `<button type="button" class="btn-mini" data-l3-op="grow" data-oid="${o.order_id}" data-qty="${o.qty}">${escapeHtml(t("l3.btnGrow"))}</button>` +
          `<button type="button" class="btn-danger-sm" data-l3-op="delete" data-oid="${o.order_id}">${escapeHtml(t("l3.btnCancel"))}</button>` +
          `</div></td></tr>`
      )
      .join("");

    tbody.querySelectorAll("[data-l3-op]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const op = btn.getAttribute("data-l3-op");
        const oid = Number(btn.getAttribute("data-oid"));
        const curQty = Number(btn.getAttribute("data-qty") || 0);
        let payload;
        if (op === "execute") {
          payload = { action: "execute", order_id: oid, fill_qty: 50 };
        } else if (op === "shrink") {
          payload = { action: "modify", order_id: oid, qty: Math.max(0, curQty - 20) };
        } else if (op === "grow") {
          payload = { action: "modify", order_id: oid, qty: curQty + 20 };
        } else {
          payload = { action: "delete", order_id: oid };
        }
        const next = await apiFetch("/api/l3book", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        renderL3Book(next);
        announce(formatServerNote(next));
      });
    });
  }

  const tapeEl = document.getElementById("l3-tape");
  tapeEl.innerHTML = data.events
    .map(
      (ev) =>
        `<div class="fired-row">[#${ev.seq}] ${escapeHtml(ev.kind)} #${ev.order_id} ${escapeHtml(t(`side.${ev.side}`))} ${ev.qty.toFixed(0)} @ $${ev.price.toFixed(2)} (rem=${ev.remaining_qty.toFixed(0)})</div>`
    )
    .join("");
}

function initL3BookTab() {
  document.getElementById("l3-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const payload = {
      action: "add",
      side: document.getElementById("l3-side").value,
      price: Number(document.getElementById("l3-price").value),
      qty: Number(document.getElementById("l3-qty").value),
    };
    const data = await apiFetch("/api/l3book", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderL3Book(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-l3-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-l3-action");
      const data = await apiFetch("/api/l3book", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderL3Book(data);
      announce(formatServerNote(data));
    });
  });
}

/* ---------------- Tab 3: Hierarchical Timing Wheel ---------------- */

function renderWheel(data) {
  wheelState = data;
  const kpis = [
    [t("wheel.kpiNow"), String(data.now_tick), "accent-cobalt"],
    [t("wheel.kpiCount"), String(data.scheduled_count), ""],
    [t("wheel.kpiNext"), data.next_alarm_tick === null ? t("wheel.none") : String(data.next_alarm_tick), "accent-amber"],
    [t("wheel.kpiOverflow"), String(data.overflow_alarms), ""],
  ];
  document.getElementById("wheel-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("wheel-note").textContent = formatServerNote(data);

  document.getElementById("wheel-levels").innerHTML = data.levels
    .map((lvl) => {
      const pct = Math.min(100, Math.round((lvl.occupied_slots / Math.max(1, lvl.num_slots)) * 100));
      return (
        `<div class="wheel-level-row"><div class="wheel-level-head">` +
        `<strong>${escapeHtml(t("wheel.levelLabel", { lvl: lvl.level, slots: lvl.num_slots, span: lvl.span_ticks }))}</strong>` +
        `<span class="mono">${escapeHtml(t("wheel.alarmsUnit", { n: lvl.live_alarms }))}</span></div>` +
        `<div class="progress-track"><div class="progress-fill" style="width:${Math.max(lvl.live_alarms ? 6 : 0, pct)}%"></div></div></div>`
      );
    })
    .join("");

  const tbody = document.getElementById("wheel-scheduled-body");
  if (!data.scheduled.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">${escapeHtml(t("wheel.noScheduled"))}</td></tr>`;
  } else {
    tbody.innerHTML = data.scheduled
      .map(
        (al) =>
          `<tr><td class="mono">#${al.id}</td><td>${escapeHtml(al.label)}</td>` +
          `<td class="mono">${al.at_tick} (+${al.delta})</td>` +
          `<td class="mono">L${al.level}[${al.slot}]</td>` +
          `<td><button type="button" class="btn-danger-sm" data-cancel-alarm="${al.id}">${escapeHtml(t("wheel.cancel"))}</button></td></tr>`
      )
      .join("");
    tbody.querySelectorAll("[data-cancel-alarm]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const aid = Number(btn.getAttribute("data-cancel-alarm"));
        const next = await apiFetch("/api/wheel", {
          method: "POST",
          body: JSON.stringify({ action: "cancel", alarm_id: aid }),
        });
        renderWheel(next);
        announce(formatServerNote(next));
      });
    });
  }

  const firedEl = document.getElementById("wheel-fired-log");
  if (!data.fired_log.length) {
    firedEl.innerHTML = `<div class="muted">${escapeHtml(t("wheel.noFired"))}</div>`;
  } else {
    firedEl.innerHTML = data.fired_log
      .map(
        (f) =>
          `<div class="fired-row">${escapeHtml(t("wheel.firedEntry", { tick: f.at_tick, value: f.value }))}</div>`
      )
      .join("");
  }
}

function initWheelTab() {
  document.getElementById("wheel-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/wheel", {
      method: "POST",
      body: JSON.stringify({
        action: "add",
        label: document.getElementById("wheel-label").value,
        delay: Number(document.getElementById("wheel-delay").value),
      }),
    });
    renderWheel(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-wheel-step]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const step = Number(btn.getAttribute("data-wheel-step"));
      const data = await apiFetch("/api/wheel", {
        method: "POST",
        body: JSON.stringify({ action: "advance", step }),
      });
      renderWheel(data);
      announce(formatServerNote(data));
    });
  });

  document.getElementById("wheel-reset-btn").addEventListener("click", async () => {
    const data = await apiFetch("/api/wheel", {
      method: "POST",
      body: JSON.stringify({ action: "reset" }),
    });
    renderWheel(data);
    announce(t("wheel.announceReset"));
  });
}

/* ---------------- Tab 4: Alert DSL & Meta-Alerts ---------------- */

function renderAlerts(data) {
  alertsState = data;
  const sum = data.summary;
  const kpis = [
    [t("alerts.kpiFiring"), String(sum.firing), sum.firing > 0 ? "accent-crimson" : ""],
    [t("alerts.kpiPending"), String(sum.pending), sum.pending > 0 ? "accent-amber" : ""],
    [t("alerts.kpiOk"), String(sum.ok), "accent-emerald"],
    [t("alerts.kpiMeta"), String(sum.meta_count), sum.meta_count > 0 ? "accent-amber" : ""],
  ];
  document.getElementById("alerts-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("alerts-note").textContent = formatServerNote(data);

  document.getElementById("al-delta").value = String(data.signals.net_delta);
  document.getElementById("al-vix").value = String(data.signals.vix);
  document.getElementById("al-spread").value = String(data.signals.spread);
  document.getElementById("al-latency").value = String(data.signals.latency_ms);
  document.getElementById("al-limit").value = String(data.config.delta_limit);
  document.getElementById("al-for").value = String(data.config.for_cycles);

  const tbody = document.getElementById("alerts-rules-body");
  tbody.innerHTML = data.rules
    .map((r) => {
      const badgeCls =
        r.status === "firing"
          ? "badge-firing"
          : r.status === "pending"
            ? "badge-pending"
            : "badge-ok";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(r.name)}<br><span class="muted">${escapeHtml(r.severity)}</span></th>` +
        `<td class="mono">${escapeHtml(r.expr)}</td>` +
        `<td><span class="badge ${badgeCls}">${escapeHtml(t(`alerts.status.${r.status}`))}</span></td>` +
        `<td class="mono">${r.consecutive}/${r.for_cycles} · ${r.transitions}x</td>` +
        `</tr>`
      );
    })
    .join("");

  const metaEl = document.getElementById("alerts-meta-list");
  if (!data.meta_alerts.length) {
    metaEl.innerHTML = `<div class="status-note">${escapeHtml(t("alerts.metaHealthy"))}</div>`;
  } else {
    metaEl.innerHTML = data.meta_alerts
      .map((m) => {
        const isStorm = m.kind === "sustained_storm";
        return (
          `<div class="meta-card ${isStorm ? "meta-storm" : ""}">` +
          `<span class="badge ${isStorm ? "badge-firing" : "badge-pending"}">${escapeHtml(t(`alerts.metaKind.${m.kind}`))}</span> ` +
          `<strong class="mono">${escapeHtml(m.rule_name)}</strong> — ${escapeHtml(m.detail)}` +
          `</div>`
        );
      })
      .join("");
  }
}

function initAlertsTab() {
  document.getElementById("alerts-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const payload = {
      action: "evaluate",
      net_delta: Number(document.getElementById("al-delta").value),
      vix: Number(document.getElementById("al-vix").value),
      spread: Number(document.getElementById("al-spread").value),
      latency_ms: Number(document.getElementById("al-latency").value),
    };
    const data = await apiFetch("/api/alerts", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderAlerts(data);
    announce(formatServerNote(data));
  });

  document.getElementById("alerts-recompile-btn").addEventListener("click", async () => {
    const payload = {
      action: "recompile",
      delta_limit: Number(document.getElementById("al-limit").value),
      for_cycles: Number(document.getElementById("al-for").value),
    };
    const data = await apiFetch("/api/alerts", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderAlerts(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-alerts-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-alerts-action");
      const data = await apiFetch("/api/alerts", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderAlerts(data);
      announce(formatServerNote(data));
    });
  });
}

/* ---------------- Tab 5: Structured Concurrency (Corral) ---------------- */

const CORRAL_PRESETS = {
  primary: { primary_latency: 60, backup_stagger: 100, backup_latency: 55, timeout: 250, primary_fails: false },
  backup: { primary_latency: 180, backup_stagger: 100, backup_latency: 55, timeout: 250, primary_fails: false },
  fail: { primary_latency: 70, backup_stagger: 100, backup_latency: 55, timeout: 250, primary_fails: true },
  timeout: { primary_latency: 400, backup_stagger: 200, backup_latency: 220, timeout: 150, primary_fails: false },
};

function renderCorral(data) {
  corralState = data;
  const winnerLabel = t(`corral.winner.${data.winner}`);
  const kpis = [
    [
      t("corral.kpiWinner"),
      winnerLabel,
      data.winner === "timeout" ? "accent-crimson" : "accent-emerald",
    ],
    [t("corral.kpiElapsed"), `${data.elapsed_ms} ms`, "accent-cobalt"],
    [t("corral.kpiCancelled"), String(data.cancelled_tasks), "accent-amber"],
    [t("corral.kpiLeaked"), String(data.leaked_tasks), "accent-emerald"],
  ];
  document.getElementById("corral-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  // SVG Gantt Timeline
  const svg = document.getElementById("corral-svg");
  const spans = data.spans || [];
  const maxTick = Math.max(10, data.elapsed_ms, ...spans.map((s) => s.end_ms));
  const leftCol = 165;
  const rightPad = 24;
  const chartW = 460;
  const width = leftCol + chartW + rightPad;
  const rowH = 38;
  const topPad = 28;
  const height = topPad + Math.max(1, spans.length) * rowH + 18;

  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);

  const cs = getComputedStyle(document.documentElement);
  const text = cs.getPropertyValue("--text").trim() || "#0f172a";
  const muted = cs.getPropertyValue("--muted").trim() || "#64748b";
  const border = cs.getPropertyValue("--border").trim() || "#cbd5e1";
  const cobalt = cs.getPropertyValue("--cobalt").trim() || "#1d4ed8";
  const emerald = cs.getPropertyValue("--emerald").trim() || "#15803d";
  const amber = cs.getPropertyValue("--amber").trim() || "#b45309";
  const crimson = cs.getPropertyValue("--crimson").trim() || "#b91c1c";

  const parts = [
    `<title>${escapeHtml(`${winnerLabel} (${data.elapsed_ms} ms)`)}</title>`,
  ];

  // Vertical grid ticks (5 steps)
  for (let i = 0; i <= 4; i++) {
    const tickVal = Math.round((maxTick * i) / 4);
    const x = leftCol + (chartW * i) / 4;
    parts.push(
      `<line x1="${x}" y1="${topPad - 6}" x2="${x}" y2="${height - 10}" stroke="${border}" stroke-dasharray="3,3" />` +
        `<text x="${x}" y="16" text-anchor="middle" fill="${muted}" font-family="IBM Plex Mono, monospace" font-size="10">${tickVal}ms</text>`
    );
  }

  spans.forEach((sp, idx) => {
    const y = topPad + idx * rowH;
    const isChild = sp.parent_id !== null;
    const x1 = leftCol + (sp.start_ms / maxTick) * chartW;
    const barW = Math.max(6, ((sp.end_ms - sp.start_ms) / maxTick) * chartW);
    const color =
      sp.status === "completed"
        ? isChild
          ? emerald
          : cobalt
        : sp.status === "cancelled"
          ? amber
          : crimson;
    const prefix = isChild ? "└ " : "";
    const labelText = `${prefix}${sp.name}`;
    parts.push(
      `<text x="8" y="${y + 20}" fill="${text}" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="${isChild ? 500 : 700}">${escapeHtml(labelText)}</text>` +
        `<rect x="${x1}" y="${y + 6}" width="${barW}" height="20" rx="4" fill="${color}" fill-opacity="0.86" />` +
        `<text x="${Math.min(width - 6, x1 + barW + 5)}" y="${y + 20}" fill="${muted}" font-family="IBM Plex Mono, monospace" font-size="10">${sp.end_ms - sp.start_ms}ms</text>`
    );
  });
  svg.innerHTML = parts.join("");

  // Task spans table
  const tbody = document.getElementById("corral-spans-body");
  tbody.innerHTML = spans
    .map((sp) => {
      const badgeCls =
        sp.status === "completed"
          ? "badge-ok"
          : sp.status === "cancelled"
            ? "badge-cancelled"
            : "badge-firing";
      const indent = sp.parent_id !== null ? "└ " : "";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(indent + sp.name)}</th>` +
        `<td class="mono">${sp.start_ms} → ${sp.end_ms} ms</td>` +
        `<td><span class="badge ${badgeCls}">${escapeHtml(t(`corral.status.${sp.status}`))}</span></td>` +
        `<td class="mono">${escapeHtml(sp.summary)}</td>` +
        `</tr>`
      );
    })
    .join("");
}

async function runCorralSimulation() {
  const payload = {
    primary_latency: Number(document.getElementById("co-primary").value),
    backup_stagger: Number(document.getElementById("co-stagger").value),
    backup_latency: Number(document.getElementById("co-backup").value),
    timeout: Number(document.getElementById("co-timeout").value),
    primary_fails: document.getElementById("co-fail").checked,
  };
  const data = await apiFetch("/api/corral/race", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  renderCorral(data);
  return data;
}

function initCorralTab() {
  document.getElementById("corral-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await runCorralSimulation();
    announce(`${t(`corral.winner.${data.winner}`)} (${data.elapsed_ms} ms)`);
  });

  document.querySelectorAll("[data-corral-preset]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const key = btn.getAttribute("data-corral-preset");
      const preset = CORRAL_PRESETS[key];
      if (!preset) return;
      document.getElementById("co-primary").value = String(preset.primary_latency);
      document.getElementById("co-stagger").value = String(preset.backup_stagger);
      document.getElementById("co-backup").value = String(preset.backup_latency);
      document.getElementById("co-timeout").value = String(preset.timeout);
      document.getElementById("co-fail").checked = preset.primary_fails;
      const data = await runCorralSimulation();
      announce(`${t(`corral.winner.${data.winner}`)} (${data.elapsed_ms} ms)`);
    });
  });
}

/* ---------------- Tab 6: Patience Diff ---------------- */

const DIFF_PRESETS = {
  code: {
    old: `def stabilize(state):\n    heap = state.recompute_heap\n    while heap.length > 0:\n        node = heap.remove_min()\n        recompute(node)\n\ndef cutoff_equal(a, b):\n    return a == b\n\ndef check_invariants(state):\n    state.recompute_heap.check_invariant()\n`,
    new: `def stabilize(state):\n    commit_pending_vars(state)\n    heap = state.recompute_heap\n    while heap.length > 0:\n        node = heap.remove_min()\n        if node.is_necessary and node.is_valid:\n            recompute(node)\n\ndef cutoff_abs_tol(eps):\n    return lambda a, b: abs(a - b) <= eps\n\ndef cutoff_equal(a, b):\n    return a is b or a == b\n\ndef check_invariants(state):\n    state.recompute_heap.check_invariant()\n    state.adjust_heights_heap.check_invariant()\n`,
  },
  risk: {
    old: `cycle: 1\nregime: NORMAL\neff_vol: 16.00%\nAAPL_spot: 190.00\nNVDA_spot: 135.00\nnet_pv: $741.31\nnet_delta: +5.711\nrisk_alert: BALANCED`,
    new: `cycle: 4\nregime: STRESS\neff_vol: 35.62%\nAAPL_spot: 196.50\nNVDA_spot: 135.00\nnet_pv: $2,522.42\nnet_delta: +4.049\nrisk_alert: BALANCED`,
  },
};

function renderDiffResult(res) {
  diffState = res;
  document.getElementById("diff-summary").textContent = t("diff.summary", res.summary);
  const container = document.getElementById("diff-output");
  if (!res.rows.length) {
    container.innerHTML = `<div class="muted" style="padding:12px">${escapeHtml(t("diff.empty"))}</div>`;
    return;
  }
  container.innerHTML = res.rows
    .map((row) => {
      const sigil = row.op === "delete" ? "-" : row.op === "insert" ? "+" : " ";
      const content = row.spans
        .map((sp) => {
          const safe = escapeHtml(sp.text);
          if (sp.op === "delete") return `<span class="tok-del">${safe}</span>`;
          if (sp.op === "insert") return `<span class="tok-ins">${safe}</span>`;
          return safe;
        })
        .join("");
      return (
        `<div class="diff-row op-${row.op}">` +
        `<span class="diff-ln">${row.old_no ?? ""}</span>` +
        `<span class="diff-ln">${row.new_no ?? ""}</span>` +
        `<span class="diff-sigil">${sigil}</span>` +
        `<span>${content}</span></div>`
      );
    })
    .join("");
}

async function runPatdiff() {
  const old_text = document.getElementById("diff-old").value;
  const new_text = document.getElementById("diff-new").value;
  const res = await apiFetch("/api/patdiff", {
    method: "POST",
    body: JSON.stringify({ old_text, new_text }),
  });
  renderDiffResult(res);
}

function initDiffTab() {
  document.getElementById("diff-old").value = DIFF_PRESETS.code.old;
  document.getElementById("diff-new").value = DIFF_PRESETS.code.new;

  document.getElementById("diff-preset-code").addEventListener("click", () => {
    document.getElementById("diff-old").value = DIFF_PRESETS.code.old;
    document.getElementById("diff-new").value = DIFF_PRESETS.code.new;
    runPatdiff();
  });
  document.getElementById("diff-preset-risk").addEventListener("click", () => {
    document.getElementById("diff-old").value = DIFF_PRESETS.risk.old;
    document.getElementById("diff-new").value = DIFF_PRESETS.risk.new;
    runPatdiff();
  });
  document.getElementById("diff-run-btn").addEventListener("click", () => {
    runPatdiff();
    announce(t("diff.announce"));
  });
}

/* ---------------- Tab 5: Live Benchmarks ---------------- */

function renderBenchResult(res) {
  benchState = res;
  const outEl = document.getElementById("bench-results");
  const statusEl = document.getElementById("bench-status");
  const pg = res.portfolio_greeks;
  const im = res.incr_map_orderbook;
  const tw = res.timing_wheel;

  const pgPct = Math.max(4, Math.round((pg.incremental_ms / Math.max(1, pg.naive_ms)) * 100));
  const imPct = Math.max(4, Math.round((im.incremental_ms / Math.max(1, im.naive_ms)) * 100));

  outEl.innerHTML = `
    <article class="bench-card">
      <h3>${escapeHtml(t("bench.card1Title"))}</h3>
      <p class="muted">${escapeHtml(t("bench.card1Sub", { options: pg.options, underlyings: pg.underlyings, ticks: pg.ticks }))}</p>
      <div class="bench-speedup">${escapeHtml(t("bench.faster", { x: pg.speedup_x }))}</div>
      <div class="bench-bar-row">
        <div class="bench-bar-meta"><span>${escapeHtml(t("bench.card1Incr", { evals: pg.node_evals_incremental.toLocaleString() }))}</span><span class="mono">${pg.incremental_ms} ms</span></div>
        <div class="progress-track"><div class="bench-bar-fill-incr" style="width:${pgPct}%"></div></div>
      </div>
      <div class="bench-bar-row">
        <div class="bench-bar-meta"><span>${escapeHtml(t("bench.card1Naive", { evals: pg.node_evals_naive.toLocaleString() }))}</span><span class="mono">${pg.naive_ms} ms</span></div>
        <div class="progress-track"><div class="bench-bar-fill-naive" style="width:100%"></div></div>
      </div>
      <p class="muted mono">${escapeHtml(t("bench.card1Drift", { pv: pg.max_pv_error.toExponential(2), delta: pg.max_delta_error.toExponential(2) }))}</p>
    </article>

    <article class="bench-card">
      <h3>${escapeHtml(t("bench.card2Title"))}</h3>
      <p class="muted">${escapeHtml(t("bench.card2Sub", { levels: im.levels.toLocaleString(), ticks: im.ticks }))}</p>
      <div class="bench-speedup">${escapeHtml(t("bench.faster", { x: im.speedup_x }))}</div>
      <div class="bench-bar-row">
        <div class="bench-bar-meta"><span>${escapeHtml(t("bench.card2Incr"))}</span><span class="mono">${im.incremental_ms} ms</span></div>
        <div class="progress-track"><div class="bench-bar-fill-incr" style="width:${imPct}%"></div></div>
      </div>
      <div class="bench-bar-row">
        <div class="bench-bar-meta"><span>${escapeHtml(t("bench.card2Naive"))}</span><span class="mono">${im.naive_ms} ms</span></div>
        <div class="progress-track"><div class="bench-bar-fill-naive" style="width:100%"></div></div>
      </div>
      <p class="muted mono">${escapeHtml(t("bench.card2Drift", { err: im.max_error.toExponential(2) }))}</p>
    </article>

    <article class="bench-card">
      <h3>${escapeHtml(t("bench.card3Title"))}</h3>
      <p class="muted">${escapeHtml(t("bench.card3Sub", { alarms: tw.alarms.toLocaleString() }))}</p>
      <div class="bench-speedup">${escapeHtml(t("bench.card3Rate", { rate: tw.ops_per_sec.toLocaleString() }))}</div>
      <p class="muted mono">${escapeHtml(t("bench.card3Timing", { sched: tw.schedule_ms, fire: tw.advance_fire_ms }))}</p>
      <p class="muted mono">${escapeHtml(t("bench.card3Fired", { fired: tw.fired.toLocaleString() }))}</p>
    </article>
  `;
  statusEl.textContent = t("bench.done");
}

function initBenchTab() {
  const form = document.getElementById("bench-form");
  const btn = document.getElementById("bench-run-btn");
  const statusEl = document.getElementById("bench-status");

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    btn.disabled = true;
    statusEl.textContent = t("bench.running");
    try {
      const payload = {
        options: Number(document.getElementById("b-options").value),
        ticks: Number(document.getElementById("b-ticks").value),
        map_size: Number(document.getElementById("b-map-size").value),
        map_ticks: 400,
        alarms: Number(document.getElementById("b-alarms").value),
      };
      const res = await apiFetch("/api/bench", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      renderBenchResult(res);
      announce(t("bench.announce", { x: res.portfolio_greeks.speedup_x }));
    } catch (err) {
      statusEl.textContent = t("bench.err", { msg: err.message });
    } finally {
      btn.disabled = false;
    }
  });
}

/* ---------------- Tab 1: Live Financial & Macro Feed (open-data-api-hub) ---------------- */

function getLiveControlParams() {
  const instEl = document.getElementById("live-instrument");
  const cutEl = document.getElementById("live-cutoff");
  const intEl = document.getElementById("live-interval");
  const binEl = document.getElementById("live-binance");
  return {
    instrument: instEl ? instEl.value : "BTC-PERPETUAL",
    cutoff_usd: cutEl ? Number(cutEl.value || 5) : 5,
    interval: intEl ? Number(intEl.value || 3) : 3,
    include_binance: binEl ? binEl.checked : true,
  };
}

function updateLiveStreamControls() {
  const badge = document.getElementById("live-stream-badge");
  const badgeText = document.getElementById("live-stream-badge-text");
  const toggleBtn = document.getElementById("live-stream-toggle");
  const params = getLiveControlParams();
  if (!badge || !badgeText || !toggleBtn) return;

  badge.classList.toggle("is-streaming", liveStreaming);
  if (liveStreaming) {
    badgeText.textContent = t("live.badgeStreaming", { sec: params.interval });
    toggleBtn.textContent = t("live.btnStop");
  } else if (livePolling) {
    badgeText.textContent = t("live.badgePolling");
    toggleBtn.textContent = t("live.btnStart");
  } else {
    badgeText.textContent = t("live.badgeIdle");
    toggleBtn.textContent = t("live.btnStart");
  }
}

function renderLiveSparkline(history, instrument) {
  const svg = document.getElementById("live-spark-svg");
  if (!svg) return;
  const width = 640;
  const height = 130;
  const padX = 54;
  const padY = 20;
  const cs = getComputedStyle(document.documentElement);
  const muted = cs.getPropertyValue("--muted").trim() || "#64748b";
  const border = cs.getPropertyValue("--border").trim() || "#cbd5e1";
  const cobalt = cs.getPropertyValue("--cobalt").trim() || "#1d4ed8";
  const emerald = cs.getPropertyValue("--emerald").trim() || "#15803d";

  const key = instrument === "ETH-PERPETUAL" ? "eth" : "btc";
  const pts = (history || []).filter((h) => typeof h[key] === "number" && h[key] > 0);
  if (!pts.length) {
    svg.innerHTML =
      `<title>${escapeHtml(t("live.sparkAria"))}</title>` +
      `<text x="${width / 2}" y="${height / 2}" text-anchor="middle" fill="${muted}" font-family="IBM Plex Sans, sans-serif" font-size="12">${escapeHtml(t("live.sparkEmpty"))}</text>`;
    return;
  }

  const vals = pts.map((p) => p[key]);
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = maxV - minV || Math.max(1, maxV * 0.0005);
  const plotW = width - padX - 18;
  const plotH = height - padY * 2;

  const coords = pts.map((p, idx) => {
    const x = pts.length === 1 ? padX + plotW / 2 : padX + (idx / (pts.length - 1)) * plotW;
    const y = padY + plotH - ((p[key] - minV) / span) * plotH;
    return { x, y, v: p[key], tick: p.tick };
  });

  const linePoints = coords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
  const last = coords[coords.length - 1];
  const parts = [
    `<title>${escapeHtml(`${instrument}: $${last.v.toLocaleString()} (${pts.length} ticks)`)}</title>`,
    `<line x1="${padX}" y1="${padY}" x2="${width - 14}" y2="${padY}" stroke="${border}" stroke-dasharray="3,3" />`,
    `<line x1="${padX}" y1="${height - padY}" x2="${width - 14}" y2="${height - padY}" stroke="${border}" stroke-dasharray="3,3" />`,
    `<text x="${padX - 6}" y="${padY + 4}" text-anchor="end" fill="${muted}" font-family="IBM Plex Mono, monospace" font-size="10">$${maxV.toLocaleString(undefined, { maximumFractionDigits: 2 })}</text>`,
    `<text x="${padX - 6}" y="${height - padY + 4}" text-anchor="end" fill="${muted}" font-family="IBM Plex Mono, monospace" font-size="10">$${minV.toLocaleString(undefined, { maximumFractionDigits: 2 })}</text>`,
  ];
  if (coords.length >= 2) {
    parts.push(
      `<polyline points="${linePoints}" fill="none" stroke="${cobalt}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" />`
    );
  }
  for (const c of coords) {
    parts.push(`<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="2.8" fill="${cobalt}" />`);
  }
  parts.push(
    `<circle cx="${last.x.toFixed(1)}" cy="${last.y.toFixed(1)}" r="4.5" fill="${emerald}" />` +
      `<text x="${Math.min(width - 80, last.x + 8)}" y="${Math.max(14, last.y - 6)}" fill="${emerald}" font-family="IBM Plex Mono, monospace" font-size="10" font-weight="600">#${last.tick} $${last.v.toLocaleString(undefined, { maximumFractionDigits: 2 })}</text>`
  );
  svg.innerHTML = parts.join("");
}

function renderLiveFeed(data) {
  liveState = data;
  const m = data.market || {};
  const mac = data.macro || {};
  const inc = data.incremental || {};

  const fmtUsd = (v, digits = 2) =>
    v === null || v === undefined
      ? "—"
      : `$${Number(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
  const fmtNum = (v, digits = 2) =>
    v === null || v === undefined
      ? "—"
      : Number(v).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });

  const regimeText = t(`live.regime.${inc.regime || "NORMAL"}`);
  const kpis = [
    [t("live.kpiSpot"), `${fmtUsd(m.btc_mark, 1)} / ${fmtUsd(m.eth_mark, 1)}`, "accent-cobalt"],
    [
      t("live.kpiIv"),
      m.btc_atm_iv_pct !== null && m.btc_atm_iv_pct !== undefined
        ? `${m.btc_atm_iv_pct.toFixed(2)}% (${regimeText})`
        : "—",
      inc.regime === "HIGH_VOL" ? "accent-amber" : "accent-emerald",
    ],
    [
      t("live.kpiMacro"),
      `${mac.nyfed_effr_pct !== null && mac.nyfed_effr_pct !== undefined ? `${mac.nyfed_effr_pct.toFixed(2)}%` : "—"} · ${mac.usd_krw !== null && mac.usd_krw !== undefined ? `₩${fmtNum(mac.usd_krw, 1)}` : "—"}`,
      "",
    ],
    [
      t("live.kpiPv"),
      inc.portfolio_pv_usd !== null && inc.portfolio_pv_usd !== undefined
        ? `${fmtUsd(inc.portfolio_pv_usd, 2)} (₩${fmtNum(inc.portfolio_pv_krw, 0)})`
        : "—",
      "accent-emerald",
    ],
    [
      t("live.kpiMap"),
      t("book.evalsVal", { last: inc.last_tick_map_evals ?? 0, total: inc.total_levels ?? 0 }),
      "accent-amber",
    ],
    [
      t("live.kpiDag"),
      `${inc.last_recomputed ?? 0} / ${inc.last_cutoff ?? 0}`,
      "accent-emerald",
    ],
  ];

  document.getElementById("live-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("live-note").textContent = formatServerNote(data);

  document.getElementById("live-book-meta").textContent = t("live.bookMeta", {
    spread: m.spread_usd !== null && m.spread_usd !== undefined ? m.spread_usd.toFixed(2) : "—",
    bps: m.spread_bps !== null && m.spread_bps !== undefined ? m.spread_bps.toFixed(3) : "—",
    imb: `${(inc.imbalance ?? 0) >= 0 ? "+" : ""}${(inc.imbalance ?? 0).toFixed(4)}`,
    evals: inc.last_tick_map_evals ?? 0,
    levels: inc.total_levels ?? 0,
  });

  renderLiveSparkline(data.history || [], data.instrument || "BTC-PERPETUAL");

  // Official Central Bank Macro Benchmarks
  const macroRows = [
    ["NY Fed EFFR", mac.nyfed_effr_pct !== null && mac.nyfed_effr_pct !== undefined ? `${mac.nyfed_effr_pct.toFixed(2)}%` : "—", mac.nyfed_date || "—"],
    ["ECB USD/KRW", mac.usd_krw !== null && mac.usd_krw !== undefined ? `₩${fmtNum(mac.usd_krw, 2)}` : "—", mac.ecb_fx_date || "—"],
    ["ECB USD/JPY", mac.usd_jpy !== null && mac.usd_jpy !== undefined ? `¥${fmtNum(mac.usd_jpy, 2)}` : "—", mac.ecb_fx_date || "—"],
    ["ECB EUR/USD", mac.eur_usd !== null && mac.eur_usd !== undefined ? fmtNum(mac.eur_usd, 4) : "—", mac.ecb_fx_date || "—"],
    ["ECB AAA 10Y", mac.ecb_10y_pct !== null && mac.ecb_10y_pct !== undefined ? `${mac.ecb_10y_pct.toFixed(3)}%` : "—", mac.ecb_10y_date || "—"],
    ["BoC USD/CAD", mac.boc_usdcad !== null && mac.boc_usdcad !== undefined ? fmtNum(mac.boc_usdcad, 4) : "—", mac.boc_date || "—"],
  ];
  document.getElementById("live-macro-body").innerHTML = macroRows
    .map(
      ([series, val, period]) =>
        `<tr><th scope="row" class="mono">${escapeHtml(series)}</th><td class="mono">${escapeHtml(val)}</td><td class="mono muted">${escapeHtml(period)}</td></tr>`
    )
    .join("");

  // Upstream Provider Health Matrix
  const providers = data.providers || [];
  document.getElementById("live-providers-body").innerHTML = providers
    .map((p) => {
      const badgeCls = !p.ok ? "badge-firing" : p.cached ? "badge-cached" : "badge-ok";
      const badgeTxt = !p.ok
        ? t("live.statusErr")
        : p.cached
          ? t("live.statusCached")
          : t("live.statusLive");
      const detail = p.ok ? `${p.row_count} rows` : p.error || "failed";
      return (
        `<tr>` +
        `<th scope="row">${escapeHtml(p.label)}</th>` +
        `<td><span class="badge ${badgeCls}">${escapeHtml(badgeTxt)}</span></td>` +
        `<td class="mono">${p.cached ? "0 ms" : `${p.latency_ms} ms`}</td>` +
        `<td class="mono muted">${escapeHtml(detail)}</td>` +
        `</tr>`
      );
    })
    .join("");

  // Live Deribit L2 Order Book
  const ob = data.orderbook || { bids: [], asks: [] };
  const fmtBookRows = (rows) =>
    rows
      .map(
        (r) =>
          `<tr><td class="mono">$${Number(r.price).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</td>` +
          `<td class="mono">$${Number(r.qty).toLocaleString(undefined, { maximumFractionDigits: 0 })}</td></tr>`
      )
      .join("");
  document.getElementById("live-bids-body").innerHTML = fmtBookRows(ob.bids || []);
  document.getElementById("live-asks-body").innerHTML = fmtBookRows(ob.asks || []);

  // Compiled Alert DSL rules on live stream
  const liveAlerts = data.alerts || [];
  document.getElementById("live-alerts-body").innerHTML = liveAlerts
    .map((r) => {
      const badgeCls =
        r.status === "firing"
          ? "badge-firing"
          : r.status === "pending"
            ? "badge-pending"
            : "badge-ok";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(r.name)}</th>` +
        `<td><span class="badge ${badgeCls}">${escapeHtml(t(`alerts.status.${r.status}`))}</span></td>` +
        `<td class="mono muted">${escapeHtml(r.expr)}</td>` +
        `</tr>`
      );
    })
    .join("");

  // Most Liquid Deribit Options
  const topOpts = data.top_options || [];
  document.getElementById("live-options-body").innerHTML = topOpts
    .map(
      (opt) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(opt.instrument_name)}</th>` +
        `<td class="mono">${opt.mark_iv !== null ? `${opt.mark_iv}%` : "—"}</td>` +
        `<td class="mono">${opt.open_interest !== null ? Number(opt.open_interest).toLocaleString() : "—"}</td>` +
        `</tr>`
    )
    .join("");

  document.getElementById("live-patdiff").textContent = data.patdiff || t("live.noDiff");
  document.getElementById("live-rows-json").textContent = JSON.stringify(data.rows || [], null, 2);
}

async function pollLiveOnce({ forceMacro = false } = {}) {
  if (livePolling) return;
  livePolling = true;
  updateLiveStreamControls();
  try {
    const params = getLiveControlParams();
    const data = await apiFetch("/api/live/poll", {
      method: "POST",
      body: JSON.stringify({
        instrument: params.instrument,
        cutoff_usd: params.cutoff_usd,
        include_binance: params.include_binance,
        force_macro: forceMacro,
      }),
    });
    renderLiveFeed(data);
    announce(formatServerNote(data));
  } catch (err) {
    document.getElementById("live-note").textContent = t("dag.connectError", { msg: err.message });
  } finally {
    livePolling = false;
    updateLiveStreamControls();
  }
}

function stopLiveStream() {
  liveStreaming = false;
  if (liveEventSource) {
    liveEventSource.close();
    liveEventSource = null;
  }
  updateLiveStreamControls();
}

function startLiveStream() {
  stopLiveStream();
  const params = getLiveControlParams();
  const qs = new URLSearchParams({
    instrument: params.instrument,
    cutoff: String(params.cutoff_usd),
    interval: String(params.interval),
    include_binance: params.include_binance ? "1" : "0",
    max_ticks: "30",
  });
  if (sessionId) qs.set("session", sessionId);

  liveStreaming = true;
  updateLiveStreamControls();
  const es = new EventSource(`/api/live/stream?${qs.toString()}`);
  liveEventSource = es;

  es.addEventListener("tick", (ev) => {
    try {
      const snap = JSON.parse(ev.data);
      renderLiveFeed(snap);
    } catch {
      /* ignore malformed SSE frame */
    }
  });

  es.addEventListener("done", () => {
    es.close();
    if (liveEventSource === es) {
      liveEventSource = null;
      if (liveStreaming && !document.hidden) {
        startLiveStream();
      } else {
        liveStreaming = false;
        updateLiveStreamControls();
      }
    }
  });

  es.onerror = () => {
    if (liveEventSource === es) {
      es.close();
      liveEventSource = null;
      liveStreaming = false;
      updateLiveStreamControls();
    }
  };
}

function initLiveTab() {
  document.getElementById("live-stream-toggle").addEventListener("click", () => {
    if (liveStreaming) {
      stopLiveStream();
    } else {
      startLiveStream();
    }
  });

  document.getElementById("live-poll-btn").addEventListener("click", () => {
    pollLiveOnce({ forceMacro: false });
  });

  document.getElementById("live-macro-btn").addEventListener("click", () => {
    pollLiveOnce({ forceMacro: true });
  });

  document.getElementById("live-sync-btn").addEventListener("click", async () => {
    const portData = await apiFetch("/api/live/sync_portfolio", {
      method: "POST",
      body: JSON.stringify({}),
    });
    renderPortfolio(portData);
    document.getElementById("live-note").textContent = formatServerNote(portData);
    announce(t("live.syncedToast"));
  });

  for (const id of ["live-instrument", "live-cutoff", "live-interval", "live-binance"]) {
    document.getElementById(id).addEventListener("change", () => {
      if (liveStreaming) {
        startLiveStream();
      } else {
        pollLiveOnce({ forceMacro: false });
      }
    });
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden && liveStreaming) {
      stopLiveStream();
    }
  });

  updateLiveStreamControls();
}

/* ---------------- Tab 7: Cook DRF & Memento / FastFreeze (Two Sigma) ---------------- */

function renderCook(data) {
  cookState = data;
  const u = data.utilization;
  const c = data.counts;
  const kpis = [
    [t("cook.kpiUtil"), `${u.cpu_pct}% / ${u.mem_pct}% / ${u.gpu_pct}%`, "accent-cobalt"],
    [t("cook.kpiTick"), `#${data.now_tick}`, ""],
    [t("cook.kpiRunWait"), `${c.running} / ${c.waiting}`, "accent-emerald"],
    [t("cook.kpiPreempt"), String(c.preemptions), c.preemptions > 0 ? "accent-amber" : ""],
  ];
  document.getElementById("cook-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("cook-note").textContent = formatServerNote(data);

  document.getElementById("cook-fairness").innerHTML = (data.users || [])
    .map(
      (usr) =>
        `<div class="wheel-level-row"><div class="wheel-level-head">` +
        `<strong class="mono">${escapeHtml(usr.user)}</strong>` +
        `<span class="mono">DRF ${usr.drf_pct}% · ${usr.cpus}c / ${usr.mem_gb}G / ${usr.gpus}g</span></div>` +
        `<div class="progress-track"><div class="progress-fill" style="width:${Math.max(usr.drf_pct > 0 ? 4 : 0, Math.min(100, usr.drf_pct))}%"></div></div></div>`
    )
    .join("");

  document.getElementById("cook-jobs-body").innerHTML = (data.jobs || [])
    .map((j) => {
      const badgeCls =
        j.status === "running"
          ? "badge-ok"
          : j.status === "preempted"
            ? "badge-firing"
            : j.status === "waiting"
              ? "badge-pending"
              : "badge-cached";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(j.job_id)}<br><span class="muted">${escapeHtml(j.name)}</span></th>` +
        `<td class="mono">${escapeHtml(j.user)}</td>` +
        `<td class="mono">${j.cpus}c/${j.mem_gb}G/${j.gpus}g</td>` +
        `<td class="mono">${j.priority}</td>` +
        `<td class="mono">${j.remaining_ticks}/${j.duration_ticks}</td>` +
        `<td><span class="badge ${badgeCls}">${escapeHtml(t(`cook.status.${j.status}`))}</span></td>` +
        `</tr>`
      );
    })
    .join("");

  const pEl = document.getElementById("cook-preempt-log");
  if (!data.preemptions || !data.preemptions.length) {
    pEl.innerHTML = `<div class="muted">${escapeHtml(t("cook.noPreempt"))}</div>`;
  } else {
    pEl.innerHTML = data.preemptions
      .map(
        (ev) =>
          `<div class="fired-row">${escapeHtml(
            t("cook.preemptEntry", {
              tick: ev.tick,
              oldId: ev.preempted_job_id,
              oldUser: ev.preempted_user,
              oldDrf: (ev.preempted_user_drf * 100).toFixed(1),
              newId: ev.incoming_job_id,
              newUser: ev.incoming_user,
              newDrf: (ev.incoming_user_drf * 100).toFixed(1),
            })
          )}</div>`
      )
      .join("");
  }
}

function initCookTab() {
  document.getElementById("cook-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const payload = {
      action: "submit",
      user: document.getElementById("ck-user").value,
      name: document.getElementById("ck-name").value,
      cpus: Number(document.getElementById("ck-cpus").value),
      mem_gb: Number(document.getElementById("ck-mem").value),
      gpus: Number(document.getElementById("ck-gpus").value),
      priority: Number(document.getElementById("ck-prio").value),
      duration_ticks: 4,
    };
    const data = await apiFetch("/api/cook", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderCook(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-cook-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-cook-action");
      const data = await apiFetch("/api/cook", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderCook(data);
      announce(formatServerNote(data));
    });
  });
}

function renderMemento(data) {
  mementoState = data;
  const st = data.stats;
  const out = data.outputs;
  const kpis = [
    [
      t("memento.kpiVal"),
      `$${Number(out.fair_val).toLocaleString()} / ${Number(out.alpha_score).toLocaleString()}`,
      "accent-cobalt",
    ],
    [t("memento.kpiHitRate"), `${st.hit_rate_pct}% (${st.hits}/${st.hits + st.misses})`, "accent-emerald"],
    [t("memento.kpiCache"), String(st.cached_entries), ""],
    [t("memento.kpiCps"), String(st.checkpoints_count), "accent-amber"],
  ];
  document.getElementById("memento-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("memento-note").textContent = formatServerNote(data);
  document.getElementById("mem-spot").value = String(data.inputs.spot);
  document.getElementById("mem-vol").value = String(data.inputs.vol);
  document.getElementById("mem-weight").value = String(data.inputs.alpha_w);

  const cpsBody = document.getElementById("memento-cps-body");
  cpsBody.innerHTML = (data.checkpoints || [])
    .map(
      (cp) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(cp.checkpoint_id)}</th>` +
        `<td>${escapeHtml(cp.label)}</td>` +
        `<td class="mono muted">${escapeHtml(cp.digest.slice(0, 10))}</td>` +
        `<td><button type="button" class="btn-mini" data-restore-cp="${escapeHtml(cp.checkpoint_id)}">${escapeHtml(t("memento.restoreBtn"))}</button></td>` +
        `</tr>`
    )
    .join("");

  cpsBody.querySelectorAll("[data-restore-cp]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cid = btn.getAttribute("data-restore-cp");
      const next = await apiFetch("/api/memento", {
        method: "POST",
        body: JSON.stringify({ action: "restore", checkpoint_id: cid }),
      });
      renderMemento(next);
      announce(formatServerNote(next));
    });
  });

  document.getElementById("memento-prov-body").innerHTML = (data.provenance || [])
    .map(
      (r) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(r.fn_name)}@${escapeHtml(r.version)}</th>` +
        `<td class="mono muted">${escapeHtml(r.digest.slice(0, 12))}</td>` +
        `<td><span class="badge ${r.cache_hit ? "badge-ok" : "badge-changed"}">${escapeHtml(r.cache_hit ? t("memento.hit") : t("memento.miss"))}</span></td>` +
        `<td class="mono">${r.duration_us} µs</td>` +
        `</tr>`
    )
    .join("");

  document.getElementById("memento-patdiff").textContent = data.patdiff || t("memento.noDiff");
}

function initMementoTab() {
  document.getElementById("memento-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const payload = {
      action: "evaluate",
      spot: Number(document.getElementById("mem-spot").value),
      vol: Number(document.getElementById("mem-vol").value),
      alpha_w: Number(document.getElementById("mem-weight").value),
    };
    const data = await apiFetch("/api/memento", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderMemento(data);
    announce(formatServerNote(data));
  });

  document.getElementById("fastfreeze-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const label = document.getElementById("ff-label").value;
    const data = await apiFetch("/api/memento", {
      method: "POST",
      body: JSON.stringify({ action: "freeze", label }),
    });
    renderMemento(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-memento-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-memento-action");
      const data = await apiFetch("/api/memento", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderMemento(data);
      announce(formatServerNote(data));
    });
  });
}

/* ---------------- Tab 8: BlazingMQ, Memray & Causal-TS (Bloomberg) ---------------- */

function renderBlazingMQ(data) {
  bmqState = data;
  const m = data.metrics;
  const kpis = [
    [t("bmq.kpiDepth"), `${m.depth} / ${m.high_watermark}`, m.backpressure_active ? "accent-amber" : "accent-cobalt"],
    [t("bmq.kpiConfirmed"), `${m.confirmed} / ${m.deduplicated}`, "accent-emerald"],
    [t("bmq.kpiPoison"), String(m.poison_pills), m.poison_pills > 0 ? "accent-amber" : ""],
    [
      t("bmq.kpiBackpressure"),
      m.backpressure_active ? t("bmq.bpActive") : t("bmq.bpNormal"),
      m.backpressure_active ? "accent-amber" : "accent-emerald",
    ],
  ];
  document.getElementById("bmq-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");
  document.getElementById("bmq-note").textContent = formatServerNote(data);
  document.getElementById("bmq-mode").value = m.routing_mode;

  const cBody = document.getElementById("bmq-consumers-body");
  cBody.innerHTML = (data.consumers || [])
    .map(
      (c) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(c.consumer_id)}</th>` +
        `<td class="mono muted">${escapeHtml(c.app_id)}</td>` +
        `<td class="mono">${c.priority}</td>` +
        `<td class="mono">${c.confirmed_count + c.broadcast_received} / ${c.nack_count}</td>` +
        `<td><button type="button" class="btn-mini" data-toggle-consumer="${escapeHtml(c.consumer_id)}">` +
        `<span class="badge ${c.online ? "badge-ok" : "badge-firing"}">${escapeHtml(c.online ? t("bmq.online") : t("bmq.offline"))}</span>` +
        `</button></td></tr>`
    )
    .join("");

  cBody.querySelectorAll("[data-toggle-consumer]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const cid = btn.getAttribute("data-toggle-consumer");
      const next = await apiFetch("/api/blazingmq", {
        method: "POST",
        body: JSON.stringify({ action: "toggle_consumer", consumer_id: cid }),
      });
      renderBlazingMQ(next);
      announce(formatServerNote(next));
    });
  });

  const evEl = document.getElementById("bmq-events-log");
  evEl.innerHTML = [...(data.events || [])]
    .reverse()
    .slice(0, 14)
    .map(
      (ev) =>
        `<div class="fired-row">[t=${ev.tick}] <strong>${escapeHtml(ev.event)}</strong> ${escapeHtml(ev.msg_id)}${ev.consumer_id ? ` -> ${escapeHtml(ev.consumer_id)}` : ""} · ${escapeHtml(ev.detail)}</div>`
    )
    .join("");

  const dlqEl = document.getElementById("bmq-dlq-log");
  if (!data.dead_letters || !data.dead_letters.length) {
    dlqEl.innerHTML = `<div class="muted">${escapeHtml(t("bmq.noDlq"))}</div>`;
  } else {
    dlqEl.innerHTML = [...data.dead_letters]
      .reverse()
      .map(
        (d) =>
          `<div class="fired-row"><strong>${escapeHtml(d.msg_id)}</strong> (attempts=${d.delivery_attempts}) · ${escapeHtml(d.last_reason || "poison pill")}</div>`
      )
      .join("");
  }
}

function initBlazingMQTab() {
  document.getElementById("bmq-mode").addEventListener("change", async (ev) => {
    const data = await apiFetch("/api/blazingmq", {
      method: "POST",
      body: JSON.stringify({ action: "set_mode", mode: ev.target.value }),
    });
    renderBlazingMQ(data);
    announce(formatServerNote(data));
  });

  document.getElementById("bmq-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/blazingmq", {
      method: "POST",
      body: JSON.stringify({
        action: "publish",
        symbol: document.getElementById("bmq-symbol").value,
        dedup_key: document.getElementById("bmq-dedup").value,
        poison: document.getElementById("bmq-poison").checked,
      }),
    });
    renderBlazingMQ(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-bmq-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-bmq-action");
      const data = await apiFetch("/api/blazingmq", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderBlazingMQ(data);
      announce(formatServerNote(data));
    });
  });
}

function renderMemray(data) {
  memrayState = data;
  const rep = data.report;
  const kpis = [
    [t("memray.kpiPeak"), `${rep.peak_kib.toFixed(1)} KiB`, "accent-cobalt"],
    [
      t("memray.kpiRetained"),
      `${rep.net_retained_kib >= 0 ? "+" : ""}${rep.net_retained_kib.toFixed(1)} KiB`,
      rep.leak_suspected ? "accent-amber" : "accent-emerald",
    ],
    [
      t("memray.kpiBudget"),
      rep.budget_passed ? `${t("memray.pass")} (≤${data.limit_kib} KiB)` : `${t("memray.exceeded")}`,
      rep.budget_passed ? "accent-emerald" : "accent-amber",
    ],
    [t("memray.kpiAllocs"), `${rep.total_allocations.toLocaleString()} (${rep.duration_ms} ms)`, ""],
  ];
  document.getElementById("memray-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");
  document.getElementById("memray-note").textContent = formatServerNote(data);
  document.getElementById("mr-workload").value = data.workload;
  document.getElementById("mr-limit").value = String(data.limit_kib);

  const buckets = rep.histogram || [];
  const maxBytes = Math.max(1, ...buckets.map((b) => b.total_bytes));
  document.getElementById("memray-hist").innerHTML = buckets
    .map((b) => {
      const pct = Math.round((b.total_bytes / maxBytes) * 100);
      return (
        `<div class="wheel-level-row"><div class="wheel-level-head">` +
        `<strong class="mono">${escapeHtml(b.label)}</strong>` +
        `<span class="mono">${b.total_kib.toFixed(1)} KiB · ${b.count} allocs</span></div>` +
        `<div class="progress-track"><div class="progress-fill" style="width:${Math.max(b.total_bytes > 0 ? 4 : 0, pct)}%"></div></div></div>`
      );
    })
    .join("");

  document.getElementById("memray-hotspots-body").innerHTML = (rep.hotspots || [])
    .map(
      (h) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(h.location)}</th>` +
        `<td class="mono">${h.size_kib.toFixed(2)} KiB</td>` +
        `<td class="mono">${h.count}</td>` +
        `<td class="mono ${h.size_diff_bytes > 8192 ? "accent-amber" : "muted"}">${h.size_diff_kib >= 0 ? "+" : ""}${h.size_diff_kib.toFixed(2)} KiB</td>` +
        `</tr>`
    )
    .join("");
}

function initMemrayTab() {
  document.getElementById("memray-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/memray", {
      method: "POST",
      body: JSON.stringify({
        action: "profile",
        workload: document.getElementById("mr-workload").value,
        limit_kib: Number(document.getElementById("mr-limit").value),
      }),
    });
    renderMemray(data);
    announce(formatServerNote(data));
  });

  document.getElementById("memray-leak-btn").addEventListener("click", async () => {
    const data = await apiFetch("/api/memray", {
      method: "POST",
      body: JSON.stringify({
        action: "profile",
        workload: "leak_stress",
        limit_kib: 128,
      }),
    });
    renderMemray(data);
    announce(formatServerNote(data));
  });
}

function renderCausalSvg(graph, predictions, shockVar) {
  const svg = document.getElementById("causal-svg");
  const vars = graph.variables || [];
  const edges = graph.edges || [];
  const w = 620;
  const h = 230;
  svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

  const positions = {};
  const layout = [
    [90, 68],
    [255, 68],
    [420, 68],
    [545, 138],
    [255, 178],
  ];
  vars.forEach((v, idx) => {
    positions[v] = layout[idx] || [90 + idx * 110, 115];
  });

  let html = `<defs>
    <marker id="causal-arrow-pos" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#2563eb"/>
    </marker>
    <marker id="causal-arrow-neg" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#d97706"/>
    </marker>
  </defs>`;

  for (const e of edges) {
    const p1 = positions[e.source];
    const p2 = positions[e.target];
    if (!p1 || !p2) continue;
    const dx = p2[0] - p1[0];
    const dy = p2[1] - p1[1];
    const dist = Math.max(1, Math.hypot(dx, dy));
    const r = 46;
    const sx = p1[0] + (dx / dist) * r;
    const sy = p1[1] + (dy / dist) * (r * 0.52);
    const tx = p2[0] - (dx / dist) * (r + 5);
    const ty = p2[1] - (dy / dist) * (r * 0.52 + 4);
    const mx = (sx + tx) / 2;
    const my = (sy + ty) / 2 - 10;
    const color = e.partial_corr >= 0 ? "#2563eb" : "#d97706";
    const marker = e.partial_corr >= 0 ? "url(#causal-arrow-pos)" : "url(#causal-arrow-neg)";
    const sw = Math.max(1.6, Math.min(4.0, Math.abs(e.partial_corr) * 4.5));
    html += `<line x1="${sx.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${tx.toFixed(1)}" y2="${ty.toFixed(1)}" stroke="${color}" stroke-width="${sw.toFixed(1)}" marker-end="${marker}" opacity="0.88"/>`;
    html += `<text x="${mx.toFixed(1)}" y="${my.toFixed(1)}" text-anchor="middle" font-size="10" font-family="ui-monospace, monospace" fill="${color}">t-${e.lag} (${e.partial_corr >= 0 ? "+" : ""}${e.partial_corr.toFixed(2)})</text>`;
  }

  for (const v of vars) {
    const [cx, cy] = positions[v];
    const pred = predictions[v] || 0;
    const isShock = v === shockVar;
    const stroke = isShock ? "#2563eb" : Math.abs(pred) > 0.01 ? "#10b981" : "var(--border-strong, #94a3b8)";
    const sw = isShock ? 2.4 : 1.5;
    html += `<g>
      <rect x="${cx - 52}" y="${cy - 22}" width="104" height="44" rx="8" fill="var(--bg-elevated, #ffffff)" stroke="${stroke}" stroke-width="${sw}"/>
      <text x="${cx}" y="${cy - 3}" text-anchor="middle" font-size="11" font-weight="600" font-family="ui-monospace, monospace" fill="var(--text-primary, #0f172a)">${escapeHtml(v)}</text>
      <text x="${cx}" y="${cy + 13}" text-anchor="middle" font-size="10" font-family="ui-monospace, monospace" fill="var(--text-muted, #64748b)">${isShock ? "SHOCK" : `Δ=${pred >= 0 ? "+" : ""}${pred.toFixed(2)}`}</text>
    </g>`;
  }
  svg.innerHTML = html;
}

function renderCausal(data) {
  causalState = data;
  const g = data.graph;
  const cfg = data.config;
  const kpis = [
    [t("causal.kpiEdges"), String((g.edges || []).length), "accent-cobalt"],
    [t("causal.kpiSuppressed"), String(g.spurious_suppressed), g.spurious_suppressed > 0 ? "accent-emerald" : ""],
    [
      t("causal.kpiMode"),
      cfg.include_time_index ? t("causal.modeOn") : t("causal.modeOff"),
      cfg.include_time_index ? "accent-emerald" : "accent-amber",
    ],
    [t("causal.kpiSamples"), `${(g.variables || []).length} × ${g.n_samples}`, ""],
  ];
  document.getElementById("causal-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");
  document.getElementById("causal-note").textContent = formatServerNote(data);
  document.getElementById("cs-cdnots").checked = Boolean(cfg.include_time_index);
  document.getElementById("cs-trend").value = String(cfg.trend_strength);
  document.getElementById("cs-lag").value = String(cfg.max_lag);
  document.getElementById("cs-shock-var").value = cfg.shock_var;
  document.getElementById("cs-shock-sigma").value = String(cfg.shock_sigma);

  renderCausalSvg(g, data.dag_predictions || {}, cfg.shock_var);

  const eBody = document.getElementById("causal-edges-body");
  if (!g.edges || !g.edges.length) {
    eBody.innerHTML = `<tr><td colspan="4" class="muted">${escapeHtml(t("causal.noEdges"))}</td></tr>`;
  } else {
    eBody.innerHTML = g.edges
      .map(
        (e) =>
          `<tr>` +
          `<th scope="row" class="mono">${escapeHtml(e.source)}(t-${e.lag}) → ${escapeHtml(e.target)}</th>` +
          `<td class="mono">${e.partial_corr >= 0 ? "+" : ""}${e.partial_corr.toFixed(3)}</td>` +
          `<td class="mono">${e.f_stat.toFixed(2)}</td>` +
          `<td class="mono muted">${e.p_value < 0.0001 ? "<1e-4" : e.p_value.toFixed(4)}</td>` +
          `</tr>`
      )
      .join("");
  }

  const preds = data.dag_predictions || {};
  const maxAbs = Math.max(0.5, ...Object.values(preds).map((v) => Math.abs(v)));
  document.getElementById("causal-preds").innerHTML = Object.entries(preds)
    .map(([name, val]) => {
      const pct = Math.round((Math.abs(val) / maxAbs) * 100);
      return (
        `<div class="wheel-level-row"><div class="wheel-level-head">` +
        `<strong class="mono">${escapeHtml(name)}</strong>` +
        `<span class="mono">${val >= 0 ? "+" : ""}${val.toFixed(3)} σ</span></div>` +
        `<div class="progress-track"><div class="progress-fill" style="width:${Math.max(Math.abs(val) > 0 ? 4 : 0, pct)}%"></div></div></div>`
      );
    })
    .join("");
}

function initCausalTab() {
  document.getElementById("causal-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/causal", {
      method: "POST",
      body: JSON.stringify({
        action: "discover",
        include_time_index: document.getElementById("cs-cdnots").checked,
        trend_strength: Number(document.getElementById("cs-trend").value),
        max_lag: Number(document.getElementById("cs-lag").value),
        shock_var: document.getElementById("cs-shock-var").value,
        shock_sigma: Number(document.getElementById("cs-shock-sigma").value),
      }),
    });
    renderCausal(data);
    announce(formatServerNote(data));
  });

  document.getElementById("causal-toggle-btn").addEventListener("click", async () => {
    const cur = document.getElementById("cs-cdnots").checked;
    const data = await apiFetch("/api/causal", {
      method: "POST",
      body: JSON.stringify({
        action: "discover",
        include_time_index: !cur,
        trend_strength: Number(document.getElementById("cs-trend").value),
        max_lag: Number(document.getElementById("cs-lag").value),
        shock_var: document.getElementById("cs-shock-var").value,
        shock_sigma: Number(document.getElementById("cs-shock-sigma").value),
      }),
    });
    renderCausal(data);
    announce(formatServerNote(data));
  });
}

/* ---------------- Tab 9: FPGA RTL & Switch Telemetry (IMC Trading) ---------------- */

function formatHierarchyTree(nodes, prefix = "") {
  const lines = [];
  nodes.forEach((n, idx) => {
    const isLast = idx === nodes.length - 1;
    const branch = prefix ? (isLast ? "└─ " : "├─ ") : "";
    const tag = n.external ? " [external]" : ` (${n.port_count || 0} ports)`;
    lines.push(`${prefix}${branch}${n.instance} : ${n.module}${tag}`);
    if (n.children && n.children.length) {
      const nextPrefix = prefix + (prefix ? (isLast ? "   " : "│  ") : "  ");
      lines.push(...formatHierarchyTree(n.children, nextPrefix));
    }
  });
  return lines;
}

function renderRtl(data) {
  rtlState = data;
  const an = data.analysis;
  const s = an.summary;
  const kpis = [
    [t("rtl.kpiMods"), String(s.module_count), "accent-cobalt"],
    [t("rtl.kpiPorts"), String(s.port_count), ""],
    [t("rtl.kpiTop"), (an.top_modules && an.top_modules[0]) || "—", "accent-emerald"],
    [
      t("rtl.kpiDiags"),
      `${s.error_count}E / ${s.warning_count}W`,
      s.error_count > 0 || s.warning_count > 0 ? "accent-amber" : "accent-emerald",
    ],
  ];
  document.getElementById("rtl-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");
  document.getElementById("rtl-note").textContent = formatServerNote(data);
  const srcEl = document.getElementById("rtl-source");
  if (document.activeElement !== srcEl) {
    srcEl.value = data.source || "";
  }

  const treeLines = formatHierarchyTree(an.hierarchy || []);
  document.getElementById("rtl-hierarchy").textContent = treeLines.join("\n") || "—";

  document.getElementById("rtl-mods-body").innerHTML = (an.modules || [])
    .map((m) => {
      const blocks = [
        m.has_always_ff ? "always_ff" : "",
        m.has_always_comb ? "always_comb" : "",
      ]
        .filter(Boolean)
        .join(", ") || "structural";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(m.name)}</th>` +
        `<td class="mono muted">${escapeHtml(m.kind)}</td>` +
        `<td class="mono">${(m.ports || []).length}</td>` +
        `<td class="mono muted">${escapeHtml(blocks)}</td>` +
        `</tr>`
      );
    })
    .join("");

  const dEl = document.getElementById("rtl-diags");
  if (!an.diagnostics || !an.diagnostics.length) {
    dEl.innerHTML = `<div class="muted">${escapeHtml(t("rtl.noDiags"))}</div>`;
  } else {
    dEl.innerHTML = an.diagnostics
      .map((d) => {
        const cls = d.severity === "error" ? "badge-firing" : d.severity === "warning" ? "badge-pending" : "badge-cached";
        return (
          `<div class="fired-row"><span class="badge ${cls}">${escapeHtml(d.code)}</span> ` +
          `<strong>${escapeHtml(d.module)}:${d.line}</strong> · ${escapeHtml(d.message)}</div>`
        );
      })
      .join("");
  }
}

function initRtlTab() {
  document.getElementById("rtl-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/rtl", {
      method: "POST",
      body: JSON.stringify({
        action: "analyze",
        source: document.getElementById("rtl-source").value,
      }),
    });
    renderRtl(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-rtl-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-rtl-action");
      const data = await apiFetch("/api/rtl", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderRtl(data);
      announce(formatServerNote(data));
    });
  });
}

function renderTelemetry(data) {
  telemetryState = data;
  const lz = data.lanz;
  const sum = lz.summary;
  const ifw = data.ifwatch;
  const host = data.peekaboo || {};
  const kpis = [
    [
      t("tel.kpiPeakLat"),
      `${sum.peak_latency_ns.toLocaleString()} ns`,
      sum.peak_latency_ns > 1500 ? "accent-amber" : "accent-cobalt",
    ],
    [t("tel.kpiDepth"), `${sum.total_depth_kb} KB`, ""],
    [
      t("tel.kpiDrops"),
      `${sum.total_drops} / ${sum.congested_ports}`,
      sum.total_drops > 0 || sum.congested_ports > 0 ? "accent-amber" : "accent-emerald",
    ],
    [
      t("tel.kpiNics"),
      `${ifw.up_count}/${(ifw.interfaces || []).length} (${ifw.total_flaps})`,
      ifw.up_count < (ifw.interfaces || []).length ? "accent-amber" : "accent-emerald",
    ],
  ];
  document.getElementById("tel-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");
  document.getElementById("tel-note").textContent = formatServerNote(data);

  document.getElementById("tel-ports-body").innerHTML = (lz.ports || [])
    .map((p) => {
      const cls =
        p.status === "MICROBURST"
          ? "badge-firing"
          : p.status === "CONGESTED"
            ? "badge-pending"
            : "badge-ok";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(p.port)}</th>` +
        `<td class="mono">${p.queue_depth_kb} KB</td>` +
        `<td class="mono">${p.latency_ns} ns</td>` +
        `<td class="mono">${p.tx_drops}</td>` +
        `<td><span class="badge ${cls}">${escapeHtml(p.status)}</span></td>` +
        `</tr>`
      );
    })
    .join("");

  const nBody = document.getElementById("tel-nics-body");
  nBody.innerHTML = (ifw.interfaces || [])
    .map(
      (n) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(n.name)}</th>` +
        `<td class="mono muted">${escapeHtml(n.driver)}</td>` +
        `<td class="mono">${n.speed_gbps}G</td>` +
        `<td class="mono">${n.flaps}</td>` +
        `<td><button type="button" class="btn-mini" data-toggle-nic="${escapeHtml(n.name)}">` +
        `<span class="badge ${n.link_up ? "badge-ok" : "badge-firing"}">${escapeHtml(n.link_up ? t("tel.up") : t("tel.down"))}</span>` +
        `</button></td></tr>`
    )
    .join("");

  nBody.querySelectorAll("[data-toggle-nic]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const nic = btn.getAttribute("data-toggle-nic");
      const next = await apiFetch("/api/telemetry", {
        method: "POST",
        body: JSON.stringify({ action: "toggle_nic", interface: nic }),
      });
      renderTelemetry(next);
      announce(formatServerNote(next));
    });
  });

  document.getElementById("tel-patdiff").textContent = ifw.patdiff || t("tel.noDiff");

  const memStr =
    host.mem_total_mib !== null && host.mem_total_mib !== undefined
      ? `${host.mem_avail_mib} / ${host.mem_total_mib} MiB (${host.mem_used_pct}% used)`
      : "—";
  const loadStr = Array.isArray(host.load_avg) ? host.load_avg.join(" / ") : "—";
  const hostNics = (host.host_nics || [])
    .map((x) => `${x.name}:${x.operstate}(mtu=${x.mtu})`)
    .join(", ");
  document.getElementById("tel-host-box").innerHTML = [
    `OS: ${host.os || "?"} ${host.release || ""} (${host.machine || "?"}) · Python ${host.python_version || "?"}`,
    `CPUs: ${host.cpu_count || 1} · Load Avg (1/5/15m): ${loadStr}`,
    `Memory: ${memStr}`,
    `Runtime NICs: ${hostNics || "—"}`,
  ]
    .map((line) => `<div class="fired-row">${escapeHtml(line)}</div>`)
    .join("");
}

function initTelemetryTab() {
  document.getElementById("tel-lanz-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/telemetry", {
      method: "POST",
      body: JSON.stringify({
        action: "ingest",
        port: document.getElementById("tel-port").value,
        queue_depth_kb: Number(document.getElementById("tel-depth").value),
        tx_drops: Number(document.getElementById("tel-drops").value),
      }),
    });
    renderTelemetry(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-tel-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-tel-action");
      const data = await apiFetch("/api/telemetry", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderTelemetry(data);
      announce(formatServerNote(data));
    });
  });
}


/* ---------------- Algo Execution & TCA Tab (Millennium CLS-inspired) ---------------- */

function renderExecution(data) {
  execState = data;
  const r = data.result;
  if (!r) return;

  const darkPct = (r.venues || [])
    .filter((v) => v.kind !== "LIT")
    .reduce((acc, v) => acc + v.pct, 0);

  const kpis = [
    [
      t("exec.kpiIs"),
      `${r.is_bps.toFixed(2)} bps`,
      r.is_bps > 10 ? "accent-amber" : "accent-cobalt",
    ],
    [
      t("exec.kpiAdj"),
      `${r.adjusted_is_bps.toFixed(2)} bps`,
      r.adjusted_is_bps > 8 ? "accent-amber" : "accent-emerald",
    ],
    [
      t("exec.kpiVwap"),
      `${r.vwap_slippage_bps.toFixed(2)} bps`,
      Math.abs(r.vwap_slippage_bps) > 10 ? "accent-amber" : "",
    ],
    [
      t("exec.kpiDark"),
      `${darkPct.toFixed(1)}%`,
      darkPct > 0 ? "accent-emerald" : "",
    ],
  ];
  document.getElementById("exec-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");
  document.getElementById("exec-note").textContent = formatServerNote(data);

  const attrLabels = [
    ["alpha", t("exec.attrAlpha")],
    ["timing", t("exec.attrTiming")],
    ["permanent", t("exec.attrPermanent")],
    ["leakage", t("exec.attrLeakage")],
    ["spread", t("exec.attrSpread")],
    ["temporary", t("exec.attrTemporary")],
    ["fees", t("exec.attrFees")],
    ["opportunity", t("exec.attrOpportunity")],
  ];
  const maxAbs = Math.max(
    1,
    ...attrLabels.map(([k]) => Math.abs((r.attribution && r.attribution[k]) || 0))
  );
  document.getElementById("exec-attr").innerHTML = attrLabels
    .map(([k, label]) => {
      const val = (r.attribution && r.attribution[k]) || 0;
      const pct = Math.min(100, Math.round((Math.abs(val) / maxAbs) * 100));
      const fillCls = val > 0 ? "bench-bar-fill-naive" : "bench-bar-fill-incr";
      return (
        `<div class="bench-bar-row">` +
        `<div class="bench-bar-meta"><span>${escapeHtml(label)}</span>` +
        `<span class="mono">${val >= 0 ? "+" : ""}${val.toFixed(3)} bps</span></div>` +
        `<div class="progress-track"><div class="${fillCls}" style="width:${pct}%"></div></div>` +
        `</div>`
      );
    })
    .join("");

  document.getElementById("exec-venues-body").innerHTML = (r.venues || [])
    .map((v) => {
      const cls =
        v.kind === "INTERNAL"
          ? "badge-ok"
          : v.kind === "DARK"
            ? "badge-pending"
            : "badge-inactive";
      return (
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(v.venue)}</th>` +
        `<td><span class="badge ${cls}">${escapeHtml(v.kind)}</span></td>` +
        `<td class="mono">${Number(v.qty).toLocaleString()}</td>` +
        `<td class="mono">${v.pct.toFixed(1)}%</td>` +
        `<td class="mono">${v.fills}</td>` +
        `<td class="mono">${v.fee_bps.toFixed(2)}</td>` +
        `</tr>`
      );
    })
    .join("");

  document.getElementById("exec-sched-body").innerHTML = (r.schedule || [])
    .map(
      (b) =>
        `<tr>` +
        `<th scope="row" class="mono">#${b.bucket + 1}</th>` +
        `<td class="mono">${Number(b.market_volume).toLocaleString()}</td>` +
        `<td class="mono">${Number(b.planned).toLocaleString()}</td>` +
        `<td class="mono">${b.dark_pct.toFixed(1)}%</td>` +
        `<td class="mono">${b.participation_pct.toFixed(2)}%</td>` +
        `<td class="mono">${b.mid.toFixed(4)}</td>` +
        `</tr>`
    )
    .join("");

  document.getElementById("exec-cmp-body").innerHTML = (data.comparison || [])
    .map(
      (c) =>
        `<tr${c.selected ? ' class="row-highlight"' : ""}>` +
        `<th scope="row" class="mono">${escapeHtml(c.strategy)}</th>` +
        `<td class="mono">${c.expected_cost_bps.toFixed(2)} bps</td>` +
        `<td class="mono">${c.timing_risk_bps.toFixed(2)} bps</td>` +
        `<td class="mono">${c.is_bps.toFixed(2)} bps</td>` +
        `<td class="mono">${c.adjusted_is_bps.toFixed(2)} bps</td>` +
        `<td class="mono">${(c.completion * 100).toFixed(1)}%</td>` +
        `</tr>`
    )
    .join("");

  const al = data.alpha || {};
  const contribs = al.contributions || {};
  document.getElementById("exec-alpha-box").textContent =
    `${t("exec.alphaBlended")}: ${Number(al.blended_bps || 0).toFixed(2)} bps  |  ` +
    Object.entries(contribs)
      .map(([k, v]) => `${k}=${Number(v).toFixed(2)}`)
      .join("  ");
  const alphaCheck = document.getElementById("exec-alpha-on");
  if (alphaCheck) alphaCheck.checked = Boolean(data.use_alpha);

  const ab = data.ab;
  if (!ab) {
    document.getElementById("exec-ab-stats").textContent = t("exec.abEmpty");
    document.getElementById("exec-ab-body").innerHTML = "";
  } else {
    const ct = ab.cluster_test;
    const nt = ab.naive_test;
    const winLabel =
      ab.winner === "inconclusive" ? t("exec.abInconclusive") : ab.winner;
    document.getElementById("exec-ab-stats").textContent =
      `${t("exec.abCluster")}: t=${ct.t.toFixed(3)}, df=${ct.df.toFixed(1)}, p=${ct.p.toFixed(4)}
` +
      `${t("exec.abNaive")}: t=${nt.t.toFixed(3)}, df=${nt.df.toFixed(1)}, p=${nt.p.toFixed(4)}
` +
      `${t("exec.abWinner")}: ${winLabel}`;
    const rows = [
      ["A", ab.arm_a, ab.arms.A],
      ["B", ab.arm_b, ab.arms.B],
    ];
    document.getElementById("exec-ab-body").innerHTML = rows
      .map(
        ([tag, cfg, st]) =>
          `<tr>` +
          `<th scope="row" class="mono">${tag}</th>` +
          `<td class="mono">${escapeHtml(cfg.strategy)} (${escapeHtml(cfg.use_dark ? t("exec.darkYes") : t("exec.darkNo"))})</td>` +
          `<td class="mono">${Math.round(st.orders)}</td>` +
          `<td class="mono">${Math.round(st.clusters)}</td>` +
          `<td class="mono">${st.mean_bps.toFixed(3)}</td>` +
          `<td class="mono">${st.std_bps.toFixed(3)}</td>` +
          `</tr>`
      )
      .join("");
  }

  const tca = data.tca || {};
  document.getElementById("exec-blotter-body").innerHTML = (tca.blotter || [])
    .map(
      (o) =>
        `<tr>` +
        `<th scope="row" class="mono">${escapeHtml(o.order_id)}</th>` +
        `<td class="mono">${escapeHtml(o.strategy)}</td>` +
        `<td class="mono">${escapeHtml(o.side)}</td>` +
        `<td class="mono">$${(o.notional / 1e6).toFixed(2)}M</td>` +
        `<td class="mono">${o.is_bps.toFixed(2)} bps</td>` +
        `<td class="mono">${o.dark_pct.toFixed(1)}%</td>` +
        `</tr>`
    )
    .join("");
  document.getElementById("exec-tca-strat").textContent = (tca.by_strategy || [])
    .map((x) => `${x.strategy}: n=${x.orders}, wavg IS=${x.wavg_is_bps.toFixed(2)} bps`)
    .join("  |  ");
}

function initExecutionTab() {
  document.getElementById("exec-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/execution", {
      method: "POST",
      body: JSON.stringify({
        action: "run",
        strategy: document.getElementById("exec-strategy").value,
        side: document.getElementById("exec-side").value,
        pct_adv: Number(document.getElementById("exec-qty").value),
        urgency: Number(document.getElementById("exec-urgency").value),
        pov_rate: Number(document.getElementById("exec-pov").value),
        use_dark: document.getElementById("exec-dark").checked,
        use_alpha: document.getElementById("exec-alpha-on").checked,
      }),
    });
    renderExecution(data);
    announce(formatServerNote(data));
  });

  document.getElementById("exec-alpha-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const data = await apiFetch("/api/execution", {
      method: "POST",
      body: JSON.stringify({
        action: "set_alpha",
        ofi_1m: Number(document.getElementById("alpha-ofi").value),
        reversion_5m: Number(document.getElementById("alpha-rev").value),
        momentum_30m: Number(document.getElementById("alpha-mom").value),
        use_alpha: true,
      }),
    });
    renderExecution(data);
    announce(formatServerNote(data));
  });

  document.getElementById("exec-ab-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const aStrat = document.getElementById("ab-a-strategy").value;
    const bStrat = document.getElementById("ab-b-strategy").value;
    const aDark = document.getElementById("ab-a-dark").checked;
    const bDark = document.getElementById("ab-b-dark").checked;
    const data = await apiFetch("/api/execution", {
      method: "POST",
      body: JSON.stringify({
        action: "ab_test",
        arm_a_name: `A:${aStrat}${aDark ? "+dark" : ""}`,
        arm_a_strategy: aStrat,
        arm_a_dark: aDark,
        arm_b_name: `B:${bStrat}${bDark ? "+dark" : ""}`,
        arm_b_strategy: bStrat,
        arm_b_dark: bDark,
        n_orders: Number(document.getElementById("ab-orders").value),
        metric: document.getElementById("ab-metric").value,
      }),
    });
    renderExecution(data);
    announce(formatServerNote(data));
  });

  document.querySelectorAll("[data-exec-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-exec-action");
      const data = await apiFetch("/api/execution", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderExecution(data);
      announce(formatServerNote(data));
    });
  });
}

/* ---------------- Bootstrap ---------------- */

async function bootstrap() {
  initThemeToggle();
  initLanguageSwitcher();
  initTabs();
  initLiveTab();
  initPortfolioTab();
  initOrderBookTab();
  initL3BookTab();
  initWheelTab();
  initAlertsTab();
  initCorralTab();
  initCookTab();
  initMementoTab();
  initBlazingMQTab();
  initMemrayTab();
  initCausalTab();
  initRtlTab();
  initTelemetryTab();
  initExecutionTab();
  initDiffTab();
  initBenchTab();

  try {
    // Establish session ID once so all tabs share the same server-side session
    const pData = await apiFetch("/api/portfolio");
    renderPortfolio(pData);
    updateExportLinks();

    const [
      bData,
      l3Data,
      wData,
      alData,
      ckData,
      memData,
      bmqData,
      mrData,
      csData,
      rtlData,
      telData,
      execData,
    ] = await Promise.all([
      apiFetch("/api/orderbook"),
      apiFetch("/api/l3book"),
      apiFetch("/api/wheel"),
      apiFetch("/api/alerts"),
      apiFetch("/api/cook"),
      apiFetch("/api/memento"),
      apiFetch("/api/blazingmq"),
      apiFetch("/api/memray"),
      apiFetch("/api/causal"),
      apiFetch("/api/rtl"),
      apiFetch("/api/telemetry"),
      apiFetch("/api/execution"),
    ]);
    renderOrderBook(bData);
    renderL3Book(l3Data);
    renderWheel(wData);
    renderAlerts(alData);
    renderCook(ckData);
    renderMemento(memData);
    renderBlazingMQ(bmqData);
    renderMemray(mrData);
    renderCausal(csData);
    renderRtl(rtlData);
    renderTelemetry(telData);
    renderExecution(execData);

    await Promise.all([runCorralSimulation(), runPatdiff()]);

    // Start live real-time SSE streaming from open-data-api-hub automatically when visible
    if (!document.hidden) {
      startLiveStream();
    } else {
      pollLiveOnce({ forceMacro: false });
    }
  } catch (err) {
    document.getElementById("dag-note").textContent = t("dag.connectError", { msg: err.message });
    document.getElementById("live-note").textContent = t("dag.connectError", { msg: err.message });
  }
}

document.addEventListener("DOMContentLoaded", bootstrap);
