// Minimal SVG charts: line (one series), bars (one series), diverging bars (up/down), labelled horizontal bars.
// Each chart has a hover tooltip and a "Show table" view so values never rely on the chart alone.

const Charts = (() => {
  const NS = "http://www.w3.org/2000/svg";
  const M = { top: 14, right: 16, bottom: 26, left: 44 };
  const H = 220;
  const escH = (v) => String(v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const fmt = (v) => (v == null ? "—" : Number(v).toLocaleString());
  const fmtDay = (d) => new Date(d + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });

  function el(tag, attrs = {}, parent) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  }

  function niceTicks(min, max, count = 4) {
    if (min === max) { min -= 2; max += 2; }
    const span = max - min;
    const step0 = span / count;
    const mag = 10 ** Math.floor(Math.log10(step0));
    // Counts are whole numbers: never use fractional steps.
    const step = Math.max(1, [1, 2, 2.5, 5, 10].map((m) => m * mag).filter((s) => s < 1 || Number.isInteger(s))
      .find((s) => span / s <= count) || 10 * mag);
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
    const ticks = [];
    for (let t = lo; t <= hi + step / 2; t += step) ticks.push(Math.round(t * 1e6) / 1e6);
    return ticks;
  }

  function frame(container, rows, legend, empty) {
    container.innerHTML = "";
    if (!rows.length) {
      container.innerHTML = `<p class="hint">${empty || "No data yet. It appears after the first sync."}</p>`;
      return null;
    }
    if (legend) {
      const lg = document.createElement("div");
      lg.className = "legend";
      lg.innerHTML = legend.map((l) => `<span><i style="background:var(${l.color})"></i>${l.label}</span>`).join("");
      container.appendChild(lg);
    }
    const wrap = document.createElement("div");
    wrap.className = "chart-wrap";
    container.appendChild(wrap);
    const W = Math.max(wrap.clientWidth || container.clientWidth || 600, 300);
    const svg = el("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img" }, wrap);
    const tip = document.createElement("div");
    tip.className = "chart-tip";
    tip.hidden = true;
    wrap.appendChild(tip);
    return { svg, tip, W, wrap, iw: W - M.left - M.right, ih: H - M.top - M.bottom, labelOf: (r) => fmtDay(r.day) };
  }

  function axes(f, rows, y, ticks, abs = false) {
    const g = el("g", {}, f.svg);
    for (const t of ticks) {
      const yy = y(t);
      el("line", { x1: M.left, x2: f.W - M.right, y1: yy, y2: yy, class: t === 0 ? "axis-zero" : "grid" }, g);
      el("text", { x: M.left - 6, y: yy + 4, "text-anchor": "end", class: "tick" }, g).textContent = fmt(abs ? Math.abs(t) : t);
    }
    // ~6 date labels (category charts with few bars label every bar)
    const every = Math.max(1, Math.ceil(rows.length / (f.category ? 8 : 6)));
    rows.forEach((r, i) => {
      if (i % every) return;
      el("text", { x: f.x(i), y: H - 6, "text-anchor": "middle", class: "tick" }, g).textContent = f.labelOf(r);
    });
  }

  function tableToggle(container, rows, cols, f = null) {
    const d = document.createElement("details");
    d.className = "chart-table";
    const labelOf = f?.labelOf || ((r) => fmtDay(r.day));
    const ordered = f?.category ? rows : rows.slice().reverse();   // days newest first; categories in order
    d.innerHTML = `<summary>Show table</summary><table><thead><tr><th>${f?.category || "Day"}</th>${cols.map((c) => `<th class="num">${c.label}</th>`).join("")}</tr></thead>
      <tbody>${ordered.map((r) => `<tr><td>${labelOf(r)}</td>${cols.map((c) => `<td class="num">${fmt(r[c.key])}${c.note && c.note(r) ? " *" : ""}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    container.appendChild(d);
  }

  function hover(f, rows, html, guide) {
    const hit = el("rect", { x: M.left, y: M.top, width: f.iw, height: f.ih, fill: "transparent" }, f.svg);
    const line = guide ? el("line", { y1: M.top, y2: M.top + f.ih, class: "crosshair", visibility: "hidden" }, f.svg) : null;
    const step = f.iw / Math.max(rows.length, 1);
    hit.addEventListener("mousemove", (e) => {
      const box = f.svg.getBoundingClientRect();
      const px = e.clientX - box.left;
      const i = Math.min(rows.length - 1, Math.max(0, guide ? Math.round((px - M.left) / (f.iw / Math.max(rows.length - 1, 1))) : Math.floor((px - M.left) / step)));
      const xx = f.x(i);
      if (line) { line.setAttribute("x1", xx); line.setAttribute("x2", xx); line.setAttribute("visibility", "visible"); }
      f.tip.innerHTML = `<b>${f.labelOf(rows[i])}</b>${html(rows[i])}`;
      f.tip.hidden = false;
      const tw = f.tip.offsetWidth;
      f.tip.style.left = `${Math.min(Math.max(xx - tw / 2, 0), f.W - tw)}px`;
      f.tip.style.top = `0px`;
    });
    hit.addEventListener("mouseleave", () => { f.tip.hidden = true; if (line) line.setAttribute("visibility", "hidden"); });
  }

  function line(container, rows, { key, label, estimatedKey }) {
    rows = rows.filter((r) => r[key] != null);
    const f = frame(container, rows);
    if (!f) return;
    const vals = rows.map((r) => r[key]);
    const ticks = niceTicks(Math.min(...vals), Math.max(...vals));
    const y0 = ticks[0], y1 = ticks[ticks.length - 1];
    const y = (v) => M.top + f.ih - ((v - y0) / (y1 - y0 || 1)) * f.ih;
    f.x = (i) => M.left + (rows.length === 1 ? f.iw / 2 : (i / (rows.length - 1)) * f.iw);
    axes(f, rows, y, ticks);
    el("path", { d: rows.map((r, i) => `${i ? "L" : "M"}${f.x(i)},${y(r[key])}`).join(""), class: "series-line" }, f.svg);
    const last = rows.length - 1;
    el("circle", { cx: f.x(last), cy: y(rows[last][key]), r: 4, class: "series-dot" }, f.svg);
    hover(f, rows, (r) => `<div>${label}: ${fmt(r[key])}${estimatedKey && r[estimatedKey] ? ' <span class="hint">(estimated)</span>' : ""}</div>`, true);
    tableToggle(container, rows, [{ key, label, note: estimatedKey ? (r) => r[estimatedKey] : null }]);
    if (estimatedKey && rows.some((r) => r[estimatedKey])) {
      const n = document.createElement("p");
      n.className = "hint";
      n.textContent = "* Earlier days are estimated by working back from today's count using daily follows minus unfollows.";
      container.appendChild(n);
    }
  }

  // Vertical bars over days, or over categories: pass `category` (table heading) and `labelOf`.
  function bars(container, rows, { key, label, category, labelOf, tip, empty }) {
    if (!rows.some((r) => r[key] != null)) rows = [];
    const f = frame(container, rows, null, empty);
    if (!f) return;
    if (category) Object.assign(f, { category, labelOf });
    const ticks = niceTicks(0, Math.max(...rows.map((r) => r[key] || 0), 1));
    const y1 = ticks[ticks.length - 1];
    const y = (v) => M.top + f.ih - (v / y1) * f.ih;
    const step = f.iw / rows.length;
    const bw = Math.max(2, Math.min(24, step - 2));
    f.x = (i) => M.left + step * i + step / 2;
    axes(f, rows, y, ticks);
    rows.forEach((r, i) => {
      const h = Math.max(0, y(0) - y(r[key] || 0));
      if (h > 0) el("path", { d: roundedBar(f.x(i) - bw / 2, y(r[key]), bw, h, "up"), class: "bar-1" }, f.svg);
    });
    hover(f, rows, tip || ((r) => `<div>${label}: ${fmt(r[key])}</div>`), false);
    tableToggle(container, rows, [{ key, label }], f);
  }

  // Horizontal bars with the label and value written out (top-N lists: countries, hashtags).
  function hbars(container, items, { label, format = fmt, empty = "No data yet." }) {
    const max = Math.max(...items.map((x) => x.value), 1);
    container.innerHTML = items.length ? `<div class="hbars" role="list" aria-label="${escH(label)}">${items.map((it) => {
      return `<div class="hbar" role="listitem" title="${escH(it.label)}: ${format(it.value)}"><span class="hbar-label">${escH(it.label)}</span>
        <span class="hbar-track"><span class="hbar-fill" style="width:${Math.max(1, (100 * it.value) / max)}%"></span></span>
        <span class="hbar-value">${format(it.value)}</span></div>`;
    }).join("")}</div>` : `<p class="hint">${empty}</p>`;
  }

  function diverging(container, rows, { upKey, upLabel, downKey, downLabel }) {
    if (!rows.some((r) => r[upKey] != null || r[downKey] != null)) rows = [];
    const f = frame(container, rows, [{ label: upLabel, color: "--series-up" }, { label: downLabel, color: "--series-down" }]);
    if (!f) return;
    const maxUp = Math.max(1, ...rows.map((r) => r[upKey] || 0));
    const maxDown = Math.max(1, ...rows.map((r) => r[downKey] || 0));
    const ticks = niceTicks(-maxDown, maxUp);
    const y0 = ticks[0], y1 = ticks[ticks.length - 1];
    const y = (v) => M.top + f.ih - ((v - y0) / (y1 - y0)) * f.ih;
    const step = f.iw / rows.length;
    const bw = Math.max(2, Math.min(24, step - 2));
    f.x = (i) => M.left + step * i + step / 2;
    axes(f, rows, y, ticks, true);
    rows.forEach((r, i) => {
      const up = r[upKey] || 0, down = r[downKey] || 0;
      // 1px surface gap either side of the zero line
      if (up > 0) el("path", { d: roundedBar(f.x(i) - bw / 2, y(up), bw, Math.max(0, y(0) - y(up) - 1), "up"), class: "bar-up" }, f.svg);
      if (down > 0) el("path", { d: roundedBar(f.x(i) - bw / 2, y(0) + 1, bw, Math.max(0, y(-down) - y(0) - 1), "down"), class: "bar-down" }, f.svg);
    });
    hover(f, rows, (r) => `<div>${upLabel}: ${fmt(r[upKey])}</div><div>${downLabel}: ${fmt(r[downKey])}</div>
      <div>Net: ${fmt((r[upKey] || 0) - (r[downKey] || 0))}</div>`, false);
    tableToggle(container, rows, [{ key: upKey, label: upLabel }, { key: downKey, label: downLabel }]);
  }

  // Bar with 4px rounded data-end, square at the baseline.
  function roundedBar(x, y, w, h, dir) {
    const r = Math.min(4, w / 2, h);
    if (dir === "up") {
      return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
    }
    return `M${x},${y}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w - r}Q${x + w},${y + h} ${x + w},${y + h - r}V${y}Z`;
  }

  return { line, bars, diverging, hbars };
})();
