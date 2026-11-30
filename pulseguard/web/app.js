(() => {
  "use strict";

  const STATE = {
    activeTab: "live",
    paused: false,
    liveSeriesVisible: new Set(["total_pkg_gpu_w", "cpu_pkg_w", "gpu_w", "cpu_pkg_c", "gpu_edge_c"]),
    liveBuffer: [],
    sessions: [],
    sessionFilter: "ALL",
    selectedBootId: null,
    forensicWindow: "precrash",
    forensicMode: "power_thermal",
    forensicDetail: null,
    eventSource: null,
    pollTimer: null,
  };

  const SERIES_COLORS = {
    total_pkg_gpu_w: "#38bdf8",
    cpu_pkg_w: "#a78bfa",
    gpu_w: "#22c55e",
    cpu_pkg_c: "#f59e0b",
    gpu_edge_c: "#ff3b30",
    gpu_junc_c: "#fb7185",
    cpu_mhz_avg: "#38bdf8",
    gpu_sclk_mhz: "#22c55e",
    gpu_vdd_mv: "#f59e0b",
  };

  const RAIL_PALETTE = ["#38bdf8", "#22c55e", "#f59e0b", "#a78bfa", "#fb7185", "#94a3b8"];

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function numFmt(val, digits = 1, fallback = "--") {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return fallback;
    return Number(val).toFixed(digits);
  }

  function formatDuration(sec) {
    if (sec === null || sec === undefined) return "--";
    const s = Math.floor(Number(sec));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) return `${h}h ${m}m`;
    if (m > 0) return `${m}m ${rem}s`;
    return `${rem}s`;
  }

  function shortTime(ts) {
    if (!ts) return "--";
    const tIdx = ts.indexOf("T");
    if (tIdx !== -1) return ts.slice(tIdx + 1, tIdx + 9);
    return ts;
  }

  async function apiJson(url) {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  /* ---- Tab Switching ---- */
  function switchTab(tabId) {
    STATE.activeTab = tabId;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const isActive = btn.dataset.tab === tabId;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabId}`);
    });
    requestAnimationFrame(() => {
      if (tabId === "live") drawLiveChart();
      if (tabId === "forensics") drawForensicChart();
    });
  }

  /* ---- Canvas Oscilloscope Renderer ---- */
  function renderMultiSeriesChart(canvas, tooltipEl, rows, seriesSpecs, options = {}) {
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;

    const dpr = window.devicePixelRatio || 1;
    const width = Math.floor(rect.width);
    const height = Math.floor(rect.height);
    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const pad = { top: 20, right: 56, bottom: 26, left: 52 };
    const plotW = Math.max(10, width - pad.left - pad.right);
    const plotH = Math.max(10, height - pad.top - pad.bottom);

    // Subtle blueprint grid
    ctx.strokeStyle = "#1c212b";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (plotH * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, Math.round(y) + 0.5);
      ctx.lineTo(pad.left + plotW, Math.round(y) + 0.5);
      ctx.stroke();
    }
    for (let i = 0; i <= 6; i++) {
      const x = pad.left + (plotW * i) / 6;
      ctx.beginPath();
      ctx.moveTo(Math.round(x) + 0.5, pad.top);
      ctx.lineTo(Math.round(x) + 0.5, pad.top + plotH);
      ctx.stroke();
    }

    if (!rows || rows.length === 0 || seriesSpecs.length === 0) {
      ctx.fillStyle = "#5b6577";
      ctx.font = "12px monospace";
      ctx.fillText("NO TELEMETRY SAMPLES IN WINDOW", pad.left + 12, pad.top + 28);
      return;
    }

    // Separate left axis (primary) and right axis (secondary)
    const leftSpecs = seriesSpecs.filter((s) => s.axis !== "right");
    const rightSpecs = seriesSpecs.filter((s) => s.axis === "right");

    function computeBounds(specs) {
      const vals = [];
      for (const s of specs) {
        for (const r of rows) {
          const v = s.getter(r);
          if (v !== null && v !== undefined && Number.isFinite(v)) vals.push(v);
        }
      }
      if (!vals.length) return [0, 100];
      let mn = Math.min(...vals);
      let mx = Math.max(...vals);
      if (mn === mx) {
        mn = Math.max(0, mn - 10);
        mx = mx + 10;
      } else {
        const span = mx - mn;
        mn = Math.max(0, mn - span * 0.08);
        mx = mx + span * 0.1;
      }
      return [mn, mx];
    }

    const leftBounds = computeBounds(leftSpecs.length ? leftSpecs : seriesSpecs);
    const rightBounds = computeBounds(rightSpecs.length ? rightSpecs : leftSpecs);

    // Axis labels
    ctx.font = "10px monospace";
    ctx.fillStyle = "#8a94a6";
    for (let i = 0; i <= 4; i++) {
      const frac = 1 - i / 4;
      const y = pad.top + (plotH * i) / 4;
      const lVal = leftBounds[0] + (leftBounds[1] - leftBounds[0]) * frac;
      ctx.textAlign = "right";
      ctx.fillText(`${Math.round(lVal)}${options.leftUnit || ""}`, pad.left - 6, y + 3);

      if (rightSpecs.length) {
        const rVal = rightBounds[0] + (rightBounds[1] - rightBounds[0]) * frac;
        ctx.textAlign = "left";
        ctx.fillText(`${Math.round(rVal)}${options.rightUnit || ""}`, pad.left + plotW + 6, y + 3);
      }
    }

    // X-axis timestamps
    ctx.textAlign = "center";
    const xCount = Math.min(6, rows.length);
    for (let i = 0; i < xCount; i++) {
      const idx = xCount === 1 ? 0 : Math.round((i * (rows.length - 1)) / (xCount - 1));
      const x = pad.left + (rows.length === 1 ? plotW / 2 : (idx / (rows.length - 1)) * plotW);
      ctx.fillText(shortTime(rows[idx].timestamp), x, height - 7);
    }

    // Crash cutoff marker on right edge if CRASH session
    if (options.markCutoff) {
      const xCut = pad.left + plotW;
      ctx.strokeStyle = "#ff3b30";
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(xCut - 0.5, pad.top);
      ctx.lineTo(xCut - 0.5, pad.top + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#ff3b30";
      ctx.textAlign = "right";
      ctx.fillText("CUTOFF T-0s", xCut - 4, pad.top + 11);
    }

    // Plot lines
    for (const s of seriesSpecs) {
      const [mn, mx] = s.axis === "right" ? rightBounds : leftBounds;
      const span = mx - mn || 1;
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.width || 1.7;
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < rows.length; i++) {
        const v = s.getter(rows[i]);
        if (v === null || v === undefined || !Number.isFinite(v)) {
          started = false;
          continue;
        }
        const x = pad.left + (rows.length === 1 ? plotW / 2 : (i / (rows.length - 1)) * plotW);
        const y = pad.top + plotH - ((v - mn) / span) * plotH;
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      ctx.stroke();
    }

    // Legend top-left inside plot
    let lx = pad.left + 8;
    ctx.textAlign = "left";
    ctx.font = "10px monospace";
    for (const s of seriesSpecs) {
      ctx.fillStyle = s.color;
      ctx.fillRect(lx, 6, 8, 8);
      ctx.fillStyle = "#eaecef";
      ctx.fillText(s.label, lx + 12, 13);
      lx += ctx.measureText(s.label).width + 26;
      if (lx > width - 80) break;
    }

    // Crosshair hover handling
    canvas._chartMeta = { rows, seriesSpecs, pad, plotW, plotH, tooltipEl };
    if (!canvas._hoverBound) {
      canvas._hoverBound = true;
      canvas.addEventListener("mousemove", (ev) => {
        const meta = canvas._chartMeta;
        if (!meta || !meta.rows.length) return;
        const box = canvas.getBoundingClientRect();
        const mx = ev.clientX - box.left;
        const rel = Math.max(0, Math.min(1, (mx - meta.pad.left) / meta.plotW));
        const idx = Math.round(rel * (meta.rows.length - 1));
        const row = meta.rows[idx];
        if (!row || !meta.tooltipEl) return;
        const lines = [`<strong>${esc(row.timestamp)}</strong>`];
        for (const s of meta.seriesSpecs) {
          const val = s.getter(row);
          lines.push(
            `<span style="color:${esc(s.color)}">■</span> ${esc(s.label)}: <strong>${val !== null && val !== undefined ? numFmt(val, s.decimals ?? 1) : "NA"}</strong>`
          );
        }
        meta.tooltipEl.innerHTML = lines.join("<br>");
        meta.tooltipEl.hidden = false;
      });
      canvas.addEventListener("mouseleave", () => {
        const meta = canvas._chartMeta;
        if (meta?.tooltipEl) meta.tooltipEl.hidden = true;
      });
    }
  }

  /* ---- Live Tab ---- */
  function updateLiveUI(frame) {
    if (!frame) return;
    document.getElementById("live-total-w").textContent = numFmt(frame.total_pkg_gpu_w, 1);
    document.getElementById("live-power-split").textContent =
      `CPU ${numFmt(frame.cpu_pkg_w, 1)} W + GPU ${numFmt(frame.gpu_w, 1)} W`;

    document.getElementById("live-cpu-w").textContent = `${numFmt(frame.cpu_pkg_w, 1)} W`;
    document.getElementById("live-cpu-meta").textContent =
      `UTIL ${numFmt(frame.cpu_pct, 1)}% · ${numFmt(frame.cpu_mhz_avg, 0)} MHz`;

    document.getElementById("live-gpu-w").textContent = `${numFmt(frame.gpu_w, 1)} W`;
    document.getElementById("live-gpu-meta").textContent =
      `BUSY ${numFmt(frame.gpu_busy_pct, 0)}% · VDD ${numFmt(frame.gpu_vdd_mv, 0)} mV`;

    document.getElementById("live-cpu-c").textContent = `${numFmt(frame.cpu_pkg_c, 1)}°C`;
    document.getElementById("live-cpu-core-c").textContent =
      `MAX CORE ${numFmt(frame.cpu_max_core_c, 1)}°C · ACPI ${numFmt(frame.board_acpi_c, 1)}°C`;

    document.getElementById("live-gpu-c").textContent = `${numFmt(frame.gpu_edge_c, 1)}°C`;
    document.getElementById("live-gpu-junc").textContent =
      `JUNC ${numFmt(frame.gpu_junc_c, 1)}°C · FAN ${numFmt(frame.gpu_fan_rpm, 0)} RPM`;

    document.getElementById("live-timestamp").textContent = frame.timestamp || "--";
    document.getElementById("live-source").textContent = (frame.source || "live").toUpperCase();
    document.getElementById("live-uptime").textContent = formatDuration(frame.uptime_s);
    document.getElementById("live-load").textContent = numFmt(frame.load_1m, 2);
    document.getElementById("live-clocks").textContent =
      `${frame.gpu_sclk_mhz ?? "--"} / ${frame.gpu_mclk_mhz ?? "--"} MHz`;

    const turboPill = document.getElementById("turbo-pill");
    if (frame.no_turbo === "1") {
      turboPill.textContent = "TURBO: CAPPED (SAFE)";
      turboPill.style.color = "var(--green-signal)";
    } else if (frame.no_turbo === "0") {
      turboPill.textContent = "TURBO: BOOST ACTIVE";
      turboPill.style.color = "var(--amber-warn)";
    } else {
      turboPill.textContent = "TURBO: NA";
    }

    renderLiveRails(frame.mobo_rails_map || {});
  }

  function renderLiveRails(railMap) {
    const container = document.getElementById("live-rails-list");
    const keys = Object.keys(railMap);
    if (!keys.length) {
      container.innerHTML = `<div class="empty-note">No Super I/O voltage rails detected on this frame.</div>`;
      return;
    }
    container.innerHTML = keys
      .map((k) => {
        const mv = Number(railMap[k]);
        const pct = Math.max(4, Math.min(100, (mv / 5200) * 100));
        return `
          <div class="rail-row">
            <span class="rail-name">${esc(k)}</span>
            <div class="rail-bar-track"><div class="rail-bar-fill" style="width:${pct.toFixed(1)}%"></div></div>
            <span class="rail-mv">${mv} mV</span>
          </div>
        `;
      })
      .join("");
  }

  function drawLiveChart() {
    const canvas = document.getElementById("live-canvas");
    const tooltip = document.getElementById("live-tooltip");
    const specs = [];
    if (STATE.liveSeriesVisible.has("total_pkg_gpu_w")) {
      specs.push({ label: "TOTAL W", color: SERIES_COLORS.total_pkg_gpu_w, axis: "left", getter: (r) => r.total_pkg_gpu_w, decimals: 1 });
    }
    if (STATE.liveSeriesVisible.has("cpu_pkg_w")) {
      specs.push({ label: "CPU W", color: SERIES_COLORS.cpu_pkg_w, axis: "left", getter: (r) => r.cpu_pkg_w, decimals: 2 });
    }
    if (STATE.liveSeriesVisible.has("gpu_w")) {
      specs.push({ label: "GPU W", color: SERIES_COLORS.gpu_w, axis: "left", getter: (r) => r.gpu_w, decimals: 1 });
    }
    if (STATE.liveSeriesVisible.has("cpu_pkg_c")) {
      specs.push({ label: "CPU °C", color: SERIES_COLORS.cpu_pkg_c, axis: "right", getter: (r) => r.cpu_pkg_c, decimals: 1 });
    }
    if (STATE.liveSeriesVisible.has("gpu_edge_c")) {
      specs.push({ label: "GPU °C", color: SERIES_COLORS.gpu_edge_c, axis: "right", getter: (r) => r.gpu_edge_c, decimals: 1 });
    }
    renderMultiSeriesChart(canvas, tooltip, STATE.liveBuffer, specs, {
      leftUnit: "W",
      rightUnit: "°C",
    });
  }

  function pushLiveSample(frame) {
    if (!frame || STATE.paused) return;
    const last = STATE.liveBuffer[STATE.liveBuffer.length - 1];
    if (!last || last.timestamp !== frame.timestamp) {
      STATE.liveBuffer.push(frame);
      if (STATE.liveBuffer.length > 120) {
        STATE.liveBuffer.shift();
      }
    }
    updateLiveUI(frame);
    if (STATE.activeTab === "live") {
      drawLiveChart();
    }
  }

  function setStreamBadge(state, text) {
    const dot = document.getElementById("stream-dot");
    dot.className = `pulse-dot ${state}`;
    document.getElementById("stream-label").textContent = text;
  }

  function startStream() {
    if (STATE.eventSource) {
      STATE.eventSource.close();
      STATE.eventSource = null;
    }
    try {
      const es = new EventSource("/api/stream");
      STATE.eventSource = es;
      es.onopen = () => {
        if (!STATE.paused) setStreamBadge("online", "STREAMING 1Hz");
      };
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data);
          pushLiveSample(data);
        } catch {
          // ignore malformed event
        }
      };
      es.onerror = () => {
        setStreamBadge("error", "POLL FALLBACK");
        es.close();
        if (!STATE.pollTimer) {
          STATE.pollTimer = setInterval(async () => {
            if (STATE.paused) return;
            try {
              const live = await apiJson("/api/live");
              setStreamBadge("online", "POLLING 1Hz");
              pushLiveSample(live);
            } catch {
              setStreamBadge("error", "OFFLINE");
            }
          }, 1000);
        }
      };
    } catch {
      setStreamBadge("error", "STREAM UNAVAILABLE");
    }
  }

  /* ---- Forensics Tab ---- */
  function renderSessionList() {
    const container = document.getElementById("session-list");
    const filtered = STATE.sessions.filter((s) =>
      STATE.sessionFilter === "ALL" ? true : s.status === STATE.sessionFilter
    );
    if (!filtered.length) {
      container.innerHTML = `<div class="empty-note">No boot sessions match filter "${esc(STATE.sessionFilter)}".</div>`;
      return;
    }
    container.innerHTML = filtered
      .map((s) => {
        const selected = s.boot_id === STATE.selectedBootId ? "selected" : "";
        const peakW = s.stats?.total_w?.max;
        const peakCpu = s.stats?.cpu_pkg_c?.max;
        const peakGpu = s.stats?.gpu_edge_c?.max;
        return `
          <button class="session-card status-${esc(s.status)} ${selected}" data-boot-id="${esc(s.boot_id)}">
            <div class="session-card-top">
              <strong>BOOT ${esc(s.boot_id)}</strong>
              <span class="status-tag ${esc(s.status)}">${esc(s.status)}</span>
            </div>
            <div class="session-card-time">${esc(s.start_ts || "--")} → ${esc(shortTime(s.end_ts) || "--")}</div>
            <div class="session-card-meta">
              ${esc(s.sample_count)} samples · ${esc(formatDuration(s.duration_s))}
              ${peakW !== undefined && peakW !== null ? ` · MAX ${numFmt(peakW, 1)}W` : ""}
              ${peakCpu !== undefined && peakCpu !== null ? ` · CPU ${numFmt(peakCpu, 0)}°C` : ""}
              ${peakGpu !== undefined && peakGpu !== null ? ` · GPU ${numFmt(peakGpu, 0)}°C` : ""}
            </div>
          </button>
        `;
      })
      .join("");

    container.querySelectorAll(".session-card").forEach((card) => {
      card.addEventListener("click", () => loadSessionDetail(card.dataset.bootId));
    });
  }

  async function loadSessionDetail(bootId) {
    if (!bootId) return;
    STATE.selectedBootId = bootId;
    renderSessionList();
    try {
      const detail = await apiJson(
        `/api/session/${encodeURIComponent(bootId)}?window=${encodeURIComponent(STATE.forensicWindow)}&max_points=500`
      );
      STATE.forensicDetail = detail;
      renderForensicDetail(detail);
    } catch (err) {
      document.getElementById("forensic-verdict-summary").textContent = `Failed to load boot ${bootId}: ${err.message}`;
    }
  }

  function renderForensicDetail(detail) {
    const verdictPanel = document.getElementById("verdict-panel");
    verdictPanel.className = `panel verdict-panel ${detail.status}`;

    document.getElementById("forensic-boot-title").innerHTML =
      `<span class="status-tag ${esc(detail.status)}">${esc(detail.status)}</span> &nbsp; BOOT ${esc(detail.boot_id)} · ${esc(detail.verdict?.category || "UNKNOWN")} · ${esc(detail.sample_count)} SAMPLES`;
    document.getElementById("forensic-verdict-summary").textContent =
      detail.verdict?.summary || detail.status_reason || "";

    document.getElementById("btn-export-md").href =
      `/api/session/${encodeURIComponent(detail.boot_id)}/export?format=md`;
    document.getElementById("btn-export-json").href =
      `/api/session/${encodeURIComponent(detail.boot_id)}/export?format=json`;

    const anomalyEl = document.getElementById("forensic-anomalies");
    if (detail.anomalies && detail.anomalies.length) {
      anomalyEl.innerHTML = detail.anomalies
        .map((a) => `<span class="anomaly-pill ${esc(a.severity)}">[${esc(a.severity.toUpperCase())}] ${esc(a.message)}</span>`)
        .join("");
    } else {
      anomalyEl.innerHTML = `<span class="anomaly-pill">No hardware or journal anomalies flagged in this boot</span>`;
    }

    // Mini stats grid
    const statsGrid = document.getElementById("forensic-stats-grid");
    const statDefs = [
      ["CPU PKG POWER", detail.stats?.cpu_pkg_w, "W"],
      ["GPU POWER", detail.stats?.gpu_w, "W"],
      ["COMBINED POWER", detail.stats?.total_w, "W"],
      ["CPU TEMP", detail.stats?.cpu_pkg_c, "°C"],
      ["GPU EDGE TEMP", detail.stats?.gpu_edge_c, "°C"],
      ["GPU JUNCTION", detail.stats?.gpu_junc_c, "°C"],
    ];
    statsGrid.innerHTML = statDefs
      .map(([label, st, unit]) => {
        if (!st) {
          return `<div class="stat-mini"><div class="stat-mini-label">${esc(label)}</div><div class="stat-mini-val">NA</div><div class="stat-mini-sub">No data</div></div>`;
        }
        return `
          <div class="stat-mini">
            <div class="stat-mini-label">${esc(label)}</div>
            <div class="stat-mini-val">MAX ${esc(st.max)} ${esc(unit)}</div>
            <div class="stat-mini-sub">MED ${esc(st.median)} · LAST ${esc(st.last)}</div>
          </div>
        `;
      })
      .join("");

    // Final 30s table
    const tbody = document.getElementById("precrash-tbody");
    const lastRows = (detail.pre_crash_rows || []).slice(-30).reverse();
    if (!lastRows.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="muted">No CSV samples captured during this boot session.</td></tr>`;
    } else {
      tbody.innerHTML = lastRows
        .map((r, idx) => {
          const cls = idx === 0 && detail.status === "CRASH" ? "final-row" : "";
          return `
            <tr class="${cls}">
              <td>${esc(r.timestamp)}</td>
              <td>${numFmt(r.cpu_pct, 1)}</td>
              <td>${numFmt(r.cpu_pkg_w, 2)}</td>
              <td>${numFmt(r.cpu_pkg_c, 1)}</td>
              <td>${numFmt(r.gpu_w, 1)}</td>
              <td>${numFmt(r.gpu_edge_c, 1)}</td>
              <td>${numFmt(r.gpu_vdd_mv, 0)}</td>
              <td>${esc(r.no_turbo)}</td>
              <td>${esc(r.mobo_rails)}</td>
            </tr>
          `;
        })
        .join("");
    }

    // Journal tail
    const journalBox = document.getElementById("journal-box");
    document.getElementById("journal-boot-label").textContent =
      `journalctl -b ${detail.full_boot_id ? detail.full_boot_id.slice(0, 12) : detail.boot_id}`;
    const errSet = new Set(detail.journal_errors || []);
    const allJournal = [];
    if (detail.journal_errors && detail.journal_errors.length) {
      allJournal.push("--- HIGH PRIORITY (EMERG..WARN) ---");
      allJournal.push(...detail.journal_errors);
    }
    if (detail.journal_tail && detail.journal_tail.length) {
      allJournal.push("--- FINAL LINES BEFORE END ---");
      allJournal.push(...detail.journal_tail);
    }
    if (!allJournal.length) {
      journalBox.innerHTML = `<div class="empty-note">No systemd journal entries available for boot ${esc(detail.boot_id)}.</div>`;
    } else {
      journalBox.innerHTML = allJournal
        .map((line) => {
          const lower = line.toLowerCase();
          let cls = "";
          if (errSet.has(line) || /error|panic|fail|disconnect|throttled|killed/.test(lower)) cls = "err";
          else if (/poweroff|systemd-shutdown|journal stopped/.test(lower)) cls = "clean";
          return `<div class="journal-line ${cls}">${esc(line)}</div>`;
        })
        .join("");
    }

    // Update rail stability matrix in Doctor tab for this selected boot
    renderRailMatrix(detail.rail_matrix || [], detail.boot_id);
    drawForensicChart();
  }

  function drawForensicChart() {
    const detail = STATE.forensicDetail;
    const canvas = document.getElementById("forensic-canvas");
    const tooltip = document.getElementById("forensic-tooltip");
    if (!detail) return;
    const rows = detail.chart_rows || [];
    let specs = [];
    let opts = { markCutoff: detail.status === "CRASH" };

    if (STATE.forensicMode === "power_thermal") {
      specs = [
        { label: "TOTAL W", color: SERIES_COLORS.total_pkg_gpu_w, axis: "left", getter: (r) => r.total_pkg_gpu_w, decimals: 1 },
        { label: "CPU W", color: SERIES_COLORS.cpu_pkg_w, axis: "left", getter: (r) => r.cpu_pkg_w, decimals: 2 },
        { label: "GPU W", color: SERIES_COLORS.gpu_w, axis: "left", getter: (r) => r.gpu_w, decimals: 1 },
        { label: "CPU °C", color: SERIES_COLORS.cpu_pkg_c, axis: "right", getter: (r) => r.cpu_pkg_c, decimals: 1 },
        { label: "GPU JUNC °C", color: SERIES_COLORS.gpu_junc_c, axis: "right", getter: (r) => r.gpu_junc_c ?? r.gpu_edge_c, decimals: 1 },
      ];
      opts.leftUnit = "W";
      opts.rightUnit = "°C";
    } else if (STATE.forensicMode === "rails") {
      const railKeys = (detail.rail_matrix || []).slice(0, 6).map((x) => x.rail);
      specs = railKeys.map((rk, i) => ({
        label: rk,
        color: RAIL_PALETTE[i % RAIL_PALETTE.length],
        axis: "left",
        getter: (r) => r.mobo_rails_map?.[rk] ?? null,
        decimals: 0,
      }));
      opts.leftUnit = "mV";
    } else {
      specs = [
        { label: "CPU MHz", color: SERIES_COLORS.cpu_mhz_avg, axis: "left", getter: (r) => r.cpu_mhz_avg, decimals: 0 },
        { label: "GPU SCLK", color: SERIES_COLORS.gpu_sclk_mhz, axis: "left", getter: (r) => r.gpu_sclk_mhz, decimals: 0 },
        { label: "GPU VDD mV", color: SERIES_COLORS.gpu_vdd_mv, axis: "right", getter: (r) => r.gpu_vdd_mv, decimals: 0 },
      ];
      opts.leftUnit = "MHz";
      opts.rightUnit = "mV";
    }

    renderMultiSeriesChart(canvas, tooltip, rows, specs, opts);
  }

  /* ---- Doctor & Rails Tab ---- */
  function renderDoctor(doc) {
    if (!doc) return;
    const list = document.getElementById("doctor-list");
    list.innerHTML = (doc.checks || [])
      .map(
        (chk) => `
          <div class="doctor-item">
            <div>
              <strong>${esc(chk.label)}</strong>
              <div class="muted" style="margin-top:3px">${esc(chk.detail)}</div>
            </div>
            <span class="doc-badge ${esc(chk.status)}">${esc(chk.status.toUpperCase())}</span>
          </div>
        `
      )
      .join("");
    document.getElementById("doctor-log-paths").innerHTML =
      `<span>LOG FILES: <strong>${esc((doc.log_files || []).join(", ") || "none")}</strong></span>`;
  }

  function renderRailMatrix(matrix, bootId) {
    document.getElementById("doctor-session-label").textContent = `BOOT ${bootId || "--"}`;
    const tbody = document.getElementById("rail-matrix-tbody");
    if (!matrix || !matrix.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted">No Super I/O voltage rails recorded in this session.</td></tr>`;
      return;
    }
    tbody.innerHTML = matrix
      .map(
        (r) => `
          <tr>
            <td><strong>${esc(r.rail)}</strong></td>
            <td>${esc(r.min_mv)}</td>
            <td>${esc(r.avg_mv)}</td>
            <td>${esc(r.max_mv)}</td>
            <td>${esc(r.last_mv)}</td>
            <td style="color:${r.spread_pct >= 12 ? "var(--amber-warn)" : "var(--green-signal)"}">${esc(r.spread_pct)}%</td>
            <td>${esc(r.samples)}</td>
          </tr>
        `
      )
      .join("");
  }

  /* ---- Bootstrapping ---- */
  async function bootstrap() {
    try {
      const [overview, sessPayload] = await Promise.all([
        apiJson("/api/overview"),
        apiJson("/api/sessions"),
      ]);

      document.getElementById("host-meta").textContent =
        `${overview.hostname} · KERNEL ${overview.kernel} · ${(overview.cpu_vendor || "linux").toUpperCase()}`;
      document.getElementById("boot-pill").textContent = `BOOT: ${overview.current_boot_id || "----"}`;
      document.getElementById("overview-crash-count").textContent =
        `${overview.crash_count} CRASH / ${overview.total_sessions}`;
      document.getElementById("overview-samples").textContent =
        `${Number(overview.total_samples || 0).toLocaleString()} SAMPLES RECORDED`;

      const quickBox = document.getElementById("quick-incident-box");
      if (overview.latest_crash_boot_id) {
        quickBox.innerHTML = `
          <div><span class="status-tag CRASH">CRASH</span> &nbsp; <strong>BOOT ${esc(overview.latest_crash_boot_id)}</strong></div>
          <div style="margin-top:6px;color:var(--text-dim)">CUTOFF: ${esc(overview.latest_crash_ts)}</div>
          <button class="btn-outline" style="margin-top:10px" id="btn-jump-crash">INSPECT CRASH BLACKBOX →</button>
        `;
        document.getElementById("btn-jump-crash").addEventListener("click", () => {
          switchTab("forensics");
          loadSessionDetail(overview.latest_crash_boot_id);
        });
      } else {
        quickBox.innerHTML = `<div style="color:var(--green-signal)">Zero unexpected crashes recorded in indexed sessions.</div>`;
      }

      if (overview.live) pushLiveSample(overview.live);
      renderDoctor(overview.doctor);

      STATE.sessions = sessPayload.sessions || [];
      if (STATE.sessions.length) {
        // Pre-seed live buffer with recent frames from active boot so oscilloscope has immediate history
        const activeBoot = STATE.sessions.find((s) => s.status === "ACTIVE") || STATE.sessions[0];
        const recentDetail = await apiJson(
          `/api/session/${encodeURIComponent(activeBoot.boot_id)}?window=precrash`
        );
        if (recentDetail.chart_rows?.length) {
          STATE.liveBuffer = recentDetail.chart_rows.slice(-120);
          drawLiveChart();
        }
        const initialFocus =
          STATE.sessions.find((s) => s.status === "CRASH" && s.sample_count > 0) ||
          STATE.sessions[0];
        await loadSessionDetail(initialFocus.boot_id);
      } else {
        renderSessionList();
      }
    } catch (err) {
      setStreamBadge("error", `INIT ERROR: ${err.message}`);
    }

    startStream();
  }

  function bindEvents() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.getElementById("btn-pause-stream").addEventListener("click", (ev) => {
      STATE.paused = !STATE.paused;
      ev.currentTarget.textContent = STATE.paused ? "RESUME" : "PAUSE";
      if (STATE.paused) setStreamBadge("paused", "PAUSED");
      else setStreamBadge("online", "STREAMING 1Hz");
    });

    document.querySelectorAll("#live-series-toggles .chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.series;
        if (STATE.liveSeriesVisible.has(key)) STATE.liveSeriesVisible.delete(key);
        else STATE.liveSeriesVisible.add(key);
        btn.classList.toggle("active", STATE.liveSeriesVisible.has(key));
        drawLiveChart();
      });
    });

    document.querySelectorAll("#session-filter-bar .chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        STATE.sessionFilter = btn.dataset.filter;
        document.querySelectorAll("#session-filter-bar .chip").forEach((c) =>
          c.classList.toggle("active", c === btn)
        );
        renderSessionList();
      });
    });

    document.querySelectorAll("#forensic-window-group .chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        STATE.forensicWindow = btn.dataset.window;
        document.querySelectorAll("#forensic-window-group .chip").forEach((c) =>
          c.classList.toggle("active", c === btn)
        );
        if (STATE.selectedBootId) loadSessionDetail(STATE.selectedBootId);
      });
    });

    document.querySelectorAll("#forensic-mode-group .chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        STATE.forensicMode = btn.dataset.mode;
        document.querySelectorAll("#forensic-mode-group .chip").forEach((c) =>
          c.classList.toggle("active", c === btn)
        );
        drawForensicChart();
      });
    });

    document.getElementById("btn-refresh-sessions").addEventListener("click", async () => {
      const payload = await apiJson("/api/sessions?refresh=1");
      STATE.sessions = payload.sessions || [];
      renderSessionList();
      if (STATE.selectedBootId) await loadSessionDetail(STATE.selectedBootId);
    });

    document.getElementById("btn-refresh-doctor").addEventListener("click", async () => {
      const doc = await apiJson("/api/doctor");
      renderDoctor(doc);
    });

    const ro = new ResizeObserver(() => {
      if (STATE.activeTab === "live") drawLiveChart();
      if (STATE.activeTab === "forensics") drawForensicChart();
    });
    ro.observe(document.body);
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    bootstrap();
  });
})();
