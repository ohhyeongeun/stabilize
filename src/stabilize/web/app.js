/* stabilize interactive workbench frontend (zero external dependencies) */
"use strict";

const SESSION_KEY = "stabilize_session_id";
let sessionId = sessionStorage.getItem(SESSION_KEY) || "";
let portfolioState = null;
let selectedCycleIdx = 0;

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
  if (dotLink) dotLink.href = `/api/portfolio/export/dot${q}`;
  if (perfLink) perfLink.href = `/api/portfolio/export/perfetto${q}`;
}

/* ---------------- Theme Toggle (Auto / Light / Dark) ---------------- */

function initThemeToggle() {
  const modes = ["auto", "light", "dark"];
  let mode = localStorage.getItem("stabilize_theme") || "auto";
  const btn = document.getElementById("theme-toggle");
  const lbl = document.getElementById("theme-label");

  function applyTheme(m) {
    if (m === "auto") {
      document.documentElement.removeAttribute("data-theme");
    } else {
      document.documentElement.setAttribute("data-theme", m);
    }
    lbl.textContent = `Theme: ${m[0].toUpperCase()}${m.slice(1)}`;
    btn.setAttribute("aria-pressed", String(m === "dark"));
  }

  applyTheme(mode);
  btn.addEventListener("click", () => {
    mode = modes[(modes.indexOf(mode) + 1) % modes.length];
    localStorage.setItem("stabilize_theme", mode);
    applyTheme(mode);
    if (portfolioState) renderPortfolio(portfolioState);
  });
}

/* ---------------- Accessible Tabs (focusgroup + keyboard fallback) ---------------- */

function initTabs() {
  const tablist = document.getElementById("workbench-tablist");
  const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
  const panels = tabs.map((t) => document.getElementById(t.dataset.panel));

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
    document.title = `${targetTab.textContent.trim()} | stabilize`;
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

  // Sync tab state when browser find-in-page reveals a hidden=until-found panel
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
    `<title>Incremental computation DAG with ${state.nodes.length} necessary nodes across ${heights.length} height levels</title>`,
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
      const nid = Number(g.getAttribute("data-node-id"));
      const node = state.nodes.find((item) => item.id === nid);
      if (!node) return;
      document.getElementById("node-inspector").innerHTML =
        `<strong>#${node.id} ${escapeHtml(node.label)}</strong> · kind=${escapeHtml(node.kind)} · height=${node.height} · ` +
        `cutoff=${escapeHtml(node.cutoff)} · observed=${node.observed} · recomputed_at=#${node.recomputed_at} · ` +
        `changed_at=#${node.changed_at}<br>value: ${escapeHtml(node.value)}`;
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
    ? `Cycle #${cycle.num} · ${cycle.recomputed}/${state.nodes.length} nodes recomputed (${cycle.cutoff} cutoff) · ${cycle.dur_us} µs`
    : `${state.nodes.length} necessary nodes`;

  renderDAG(state, cycle);

  const tbody = document.getElementById("cycle-events-body");
  if (!cycle || !cycle.events.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">No node recomputations in this cycle.</td></tr>`;
    return;
  }
  tbody.innerHTML = cycle.events
    .map(
      (ev) =>
        `<tr><td class="mono">h=${ev.height}</td><td class="mono">${escapeHtml(ev.label)}</td>` +
        `<td><span class="badge ${ev.outcome === "cutoff" ? "badge-cutoff" : "badge-changed"}">${escapeHtml(ev.outcome)}</span></td>` +
        `<td class="mono">${ev.dur_us} µs</td></tr>`
    )
    .join("");
}

function renderPortfolio(state) {
  portfolioState = state;
  syncPortfolioInputs(state.inputs);

  const m = state.metrics;
  const st = state.stats;
  const kpis = [
    ["Net Portfolio PV", `$${m.net_pv.toLocaleString(undefined, { minimumFractionDigits: 2 })}`, "accent-cobalt"],
    ["Net Delta", `${m.net_delta >= 0 ? "+" : ""}${m.net_delta.toFixed(3)}`, ""],
    ["Vol Regime (bind)", `${m.regime} (${m.eff_vol_pct.toFixed(1)}%)`, m.regime === "STRESS" ? "accent-amber" : "accent-emerald"],
    ["Risk Alert (if_)", m.risk_alert, m.risk_alert === "HEDGE_REQUIRED" ? "accent-crimson" : "accent-emerald"],
    ["Stabilizations", `${st.stabilizations} cycles`, ""],
    ["Cutoffs / Invalidated", `${st.total_cutoff} / ${st.total_invalidated}`, "accent-emerald"],
  ];

  document.getElementById("dag-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("dag-note").textContent =
    `${state.note} (Clock: ${state.inputs.clock_days.toFixed(2)}d · safe_div=${m.safe_ratio.toFixed(4)})`;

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

  document.getElementById("dag-patdiff").textContent = state.patdiff || "No diff from previous cycle (all changes pruned by Cutoff).";

  const lastIdx = Math.max(0, (state.cycles || []).length - 1);
  renderCycleSelection(state, lastIdx);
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
    announce(`Stabilized cycle ${data.stats.stabilizations}.`);
  });

  document.querySelectorAll("[data-dag-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-dag-action");
      const data = await apiFetch("/api/portfolio", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderPortfolio(data);
      announce(data.note);
    });
  });

  document.getElementById("dag-reset-btn").addEventListener("click", async () => {
    const data = await apiFetch("/api/portfolio", {
      method: "POST",
      body: JSON.stringify({ action: "reset" }),
    });
    renderPortfolio(data);
    announce("Portfolio session reset.");
  });

  document.getElementById("cycle-slider").addEventListener("input", (ev) => {
    if (portfolioState) {
      renderCycleSelection(portfolioState, Number(ev.target.value));
    }
  });
}

/* ---------------- Tab 2: L2 Order Book (IncrMap) ---------------- */

function renderOrderBook(data) {
  const kpis = [
    ["Best Bid / Ask", `$${data.best_bid.toFixed(2)} / $${data.best_ask.toFixed(2)}`, "accent-cobalt"],
    ["Spread", `$${data.spread.toFixed(2)}`, ""],
    ["Near-Touch Bid $", `$${data.near_bid_notional.toLocaleString()}`, "accent-emerald"],
    ["Near-Touch Ask $", `$${data.near_ask_notional.toLocaleString()}`, "accent-crimson"],
    ["Imbalance", `${data.imbalance >= 0 ? "+" : ""}${data.imbalance.toFixed(4)}`, data.imbalance >= 0 ? "accent-emerald" : "accent-crimson"],
    ["Last Tick map_values", `${data.last_tick_map_evals} / ${data.total_levels} lvls`, "accent-amber"],
  ];
  document.getElementById("book-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("book-note").textContent =
    `${data.note} (Total cycles: ${data.stabilizations}, cumulative map_values calls: ${data.total_map_evals})`;

  const renderRows = (rows) =>
    rows
      .map(
        (r) =>
          `<tr><td class="mono">$${r.price.toFixed(2)}</td><td class="mono">${r.qty.toFixed(0)}</td>` +
          `<td>${r.in_band ? '<span class="badge badge-band">subrange</span>' : '<span class="muted">outer</span>'}</td></tr>`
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
    announce(data.note);
  });

  document.querySelectorAll("[data-book-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const action = btn.getAttribute("data-book-action");
      const data = await apiFetch("/api/orderbook", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      renderOrderBook(data);
      announce(data.note);
    });
  });
}

/* ---------------- Tab 3: Hierarchical Timing Wheel ---------------- */

function renderWheel(data) {
  const kpis = [
    ["Current Tick", String(data.now_tick), "accent-cobalt"],
    ["Scheduled Alarms", String(data.scheduled_count), ""],
    ["Next Alarm Tick", data.next_alarm_tick === null ? "None" : String(data.next_alarm_tick), "accent-amber"],
    ["Overflow Queue", String(data.overflow_alarms), ""],
  ];
  document.getElementById("wheel-kpis").innerHTML = kpis
    .map(
      ([label, val, cls]) =>
        `<div class="kpi-cell"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-val ${cls}">${escapeHtml(val)}</div></div>`
    )
    .join("");

  document.getElementById("wheel-note").textContent = data.note;

  document.getElementById("wheel-levels").innerHTML = data.levels
    .map((lvl) => {
      const pct = Math.min(100, Math.round((lvl.occupied_slots / Math.max(1, lvl.num_slots)) * 100));
      return (
        `<div class="wheel-level-row"><div class="wheel-level-head">` +
        `<strong>Level ${lvl.level} (${lvl.num_slots} slots · span ${lvl.span_ticks}t)</strong>` +
        `<span class="mono">${lvl.live_alarms} alarm(s)</span></div>` +
        `<div class="progress-track"><div class="progress-fill" style="width:${Math.max(lvl.live_alarms ? 6 : 0, pct)}%"></div></div></div>`
      );
    })
    .join("");

  const tbody = document.getElementById("wheel-scheduled-body");
  if (!data.scheduled.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No scheduled alarms remaining.</td></tr>`;
  } else {
    tbody.innerHTML = data.scheduled
      .map(
        (al) =>
          `<tr><td class="mono">#${al.id}</td><td>${escapeHtml(al.label)}</td>` +
          `<td class="mono">${al.at_tick} (+${al.delta})</td>` +
          `<td class="mono">L${al.level}[${al.slot}]</td>` +
          `<td><button type="button" class="btn-danger-sm" data-cancel-alarm="${al.id}">Cancel</button></td></tr>`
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
        announce(next.note);
      });
    });
  }

  const firedEl = document.getElementById("wheel-fired-log");
  if (!data.fired_log.length) {
    firedEl.innerHTML = `<div class="muted">Advance the wheel clock to trigger scheduled alarms.</div>`;
  } else {
    firedEl.innerHTML = data.fired_log
      .map((f) => `<div class="fired-row">[tick ${f.at_tick}] FIRED ${escapeHtml(f.value)}</div>`)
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
    announce(data.note);
  });

  document.querySelectorAll("[data-wheel-step]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const step = Number(btn.getAttribute("data-wheel-step"));
      const data = await apiFetch("/api/wheel", {
        method: "POST",
        body: JSON.stringify({ action: "advance", step }),
      });
      renderWheel(data);
      announce(data.note);
    });
  });

  document.getElementById("wheel-reset-btn").addEventListener("click", async () => {
    const data = await apiFetch("/api/wheel", {
      method: "POST",
      body: JSON.stringify({ action: "reset" }),
    });
    renderWheel(data);
    announce("Timing wheel reset.");
  });
}

/* ---------------- Tab 4: Patience Diff ---------------- */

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

async function runPatdiff() {
  const old_text = document.getElementById("diff-old").value;
  const new_text = document.getElementById("diff-new").value;
  const res = await apiFetch("/api/patdiff", {
    method: "POST",
    body: JSON.stringify({ old_text, new_text }),
  });

  document.getElementById("diff-summary").textContent =
    `${res.summary.equal} equal · -${res.summary.deleted} deleted · +${res.summary.inserted} inserted`;

  const container = document.getElementById("diff-output");
  if (!res.rows.length) {
    container.innerHTML = `<div class="muted" style="padding:12px">Inputs are empty.</div>`;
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
    announce("Patience Diff computed.");
  });
}

/* ---------------- Tab 5: Live Benchmarks ---------------- */

function initBenchTab() {
  const form = document.getElementById("bench-form");
  const btn = document.getElementById("bench-run-btn");
  const statusEl = document.getElementById("bench-status");
  const outEl = document.getElementById("bench-results");

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    btn.disabled = true;
    statusEl.textContent = "Running live Python benchmarks…";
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
      const pg = res.portfolio_greeks;
      const im = res.incr_map_orderbook;
      const tw = res.timing_wheel;

      const pgPct = Math.max(4, Math.round((pg.incremental_ms / Math.max(1, pg.naive_ms)) * 100));
      const imPct = Math.max(4, Math.round((im.incremental_ms / Math.max(1, im.naive_ms)) * 100));

      outEl.innerHTML = `
        <article class="bench-card">
          <h3>Option Portfolio Greeks DAG</h3>
          <p class="muted">${pg.options} options · ${pg.underlyings} underlyings · ${pg.ticks} ticks</p>
          <div class="bench-speedup">${pg.speedup_x}x faster</div>
          <div class="bench-bar-row">
            <div class="bench-bar-meta"><span>Incremental (${pg.node_evals_incremental.toLocaleString()} evals)</span><span class="mono">${pg.incremental_ms} ms</span></div>
            <div class="progress-track"><div class="bench-bar-fill-incr" style="width:${pgPct}%"></div></div>
          </div>
          <div class="bench-bar-row">
            <div class="bench-bar-meta"><span>Naive Full (${pg.node_evals_naive.toLocaleString()} evals)</span><span class="mono">${pg.naive_ms} ms</span></div>
            <div class="progress-track"><div class="bench-bar-fill-naive" style="width:100%"></div></div>
          </div>
          <p class="muted mono">PV drift: ${pg.max_pv_error.toExponential(2)} · Delta drift: ${pg.max_delta_error.toExponential(2)}</p>
        </article>

        <article class="bench-card">
          <h3>IncrMap L2 Order Book</h3>
          <p class="muted">${im.levels.toLocaleString()} price levels · ${im.ticks} quote updates</p>
          <div class="bench-speedup">${im.speedup_x}x faster</div>
          <div class="bench-bar-row">
            <div class="bench-bar-meta"><span>IncrMap O(|delta|)</span><span class="mono">${im.incremental_ms} ms</span></div>
            <div class="progress-track"><div class="bench-bar-fill-incr" style="width:${imPct}%"></div></div>
          </div>
          <div class="bench-bar-row">
            <div class="bench-bar-meta"><span>Naive Full Rescan</span><span class="mono">${im.naive_ms} ms</span></div>
            <div class="progress-track"><div class="bench-bar-fill-naive" style="width:100%"></div></div>
          </div>
          <p class="muted mono">Numerical drift: ${im.max_error.toExponential(2)}</p>
        </article>

        <article class="bench-card">
          <h3>Hierarchical TimingWheel</h3>
          <p class="muted">${tw.alarms.toLocaleString()} alarms scheduled &amp; cascaded</p>
          <div class="bench-speedup">${tw.ops_per_sec.toLocaleString()} /s</div>
          <p class="muted mono">Schedule: ${tw.schedule_ms} ms · Advance &amp; Fire: ${tw.advance_fire_ms} ms</p>
          <p class="muted mono">Alarms fired in exact tick order: ${tw.fired.toLocaleString()}</p>
        </article>
      `;
      statusEl.textContent = "Benchmarks completed live on the server.";
      announce(`Benchmarks complete. Portfolio DAG speedup ${pg.speedup_x}x.`);
    } catch (err) {
      statusEl.textContent = `Benchmark error: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });
}

/* ---------------- Bootstrap ---------------- */

async function bootstrap() {
  initThemeToggle();
  initTabs();
  initPortfolioTab();
  initOrderBookTab();
  initWheelTab();
  initDiffTab();
  initBenchTab();

  try {
    const [pData, bData, wData] = await Promise.all([
      apiFetch("/api/portfolio"),
      apiFetch("/api/orderbook"),
      apiFetch("/api/wheel"),
    ]);
    renderPortfolio(pData);
    renderOrderBook(bData);
    renderWheel(wData);
    await runPatdiff();
    updateExportLinks();
  } catch (err) {
    document.getElementById("dag-note").textContent = `Failed to connect to engine: ${err.message}`;
  }
}

document.addEventListener("DOMContentLoaded", bootstrap);
