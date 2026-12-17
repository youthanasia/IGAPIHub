// Live Instagram tabs: Overview, Content, Comments, Publish, Settings.
// Reuses $, esc, api, stat, userLink, fmtDate from app.js.

let igStatus = { connected: false };
const n = (v) => (v == null ? "—" : Number(v).toLocaleString());
const ago = (iso) => (iso ? fmtDate(iso) : "never");

async function loadStatus() {
  igStatus = await api("/api/ig/status");
  document.querySelectorAll("[data-needs-connection]").forEach((el) => (el.hidden = igStatus.connected));
  return igStatus;
}

// Load a tab's data when it's opened (charts need a visible container to size themselves).
const loaders = { overview: loadOverview, content: loadContent, comments: loadComments, publish: loadPublish, settings: loadSettings };
const loaded = new Set();
function openTab(name, force = false) {
  if (loaders[name] && (force || !loaded.has(name))) {
    loaded.add(name);
    loaders[name]().catch((e) => console.error(e));
  }
}
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => openTab(b.dataset.tab)));
document.addEventListener("click", (e) => {
  const to = e.target.dataset?.goto;
  if (to) { e.preventDefault(); document.querySelector(`.tab[data-tab="${to}"]`).click(); }
});

// ================================================================ Overview
let igHistory = null;

async function loadOverview() {
  await loadStatus();
  if (!igStatus.connected) { $("#ov-stats").innerHTML = ""; return; }
  igHistory = await api("/api/ig/history?days=90");
  if (!igHistory.days.length) {
    $("#ov-synced").textContent = "Syncing…";
    await syncNow();
    return;
  }
  renderOverview();
}

function withEstimatedFollowers(days) {
  // Walk back from the newest real follower count using daily net change (or follows − unfollows).
  const rows = days.map((d) => ({ ...d }));
  let current = null;
  for (let i = rows.length - 1; i >= 0; i--) {
    const r = rows[i];
    if (r.followers != null) current = r.followers;
    else if (current != null) { r.followers = current; r.estimated = true; }
    if (current != null) {
      // Prefer follows − unfollows: Meta's follower_count insight counts followers gained, not net change.
      const net = r.new_follows != null ? r.new_follows - (r.unfollows || 0) : r.net_change;
      current = net == null ? current : Math.max(0, current - net);
    }
  }
  return rows;
}

function renderOverview() {
  const range = +$("#ov-range").value;
  const cutoff = new Date(Date.now() - range * 86400000).toISOString().slice(0, 10);
  const all = withEstimatedFollowers(igHistory.days);
  const rows = all.filter((r) => r.day >= cutoff);
  const past = rows.filter((r) => r.day < new Date().toISOString().slice(0, 10)); // complete days only
  const sum = (k) => past.reduce((a, r) => a + (r[k] || 0), 0);
  const latest = [...all].reverse().find((r) => r.followers != null && !r.estimated);
  const follows = sum("new_follows"), unfollows = sum("unfollows");
  $("#ov-stats").innerHTML =
    stat("Followers", n(latest?.followers), `@${igStatus.username || ""}`) +
    stat(`Follows (${range}d)`, n(follows)) +
    stat(`Unfollows (${range}d)`, n(unfollows)) +
    stat(`Net (${range}d)`, (follows - unfollows >= 0 ? "+" : "") + n(follows - unfollows)) +
    stat(`Reach (${range}d)`, n(sum("reach")), "sum of daily reach");
  $("#ov-synced").textContent = `Last sync: ${ago(igHistory.last_sync)}`;
  const errs = Object.entries(igHistory.errors || {});
  $("#ov-errors").textContent = igHistory.errors?.insights || (errs.length ? "Some metrics unavailable: " + errs.map(([k, v]) => `${k} (${v})`).join("; ") : "");

  Charts.line($("#chart-followers"), rows, { key: "followers", label: "Followers", estimatedKey: "estimated" });
  Charts.diverging($("#chart-follows"), past, { upKey: "new_follows", upLabel: "Follows", downKey: "unfollows", downLabel: "Unfollows" });
  Charts.bars($("#chart-reach"), past, { key: "reach", label: "Accounts reached" });
}

async function syncNow() {
  const btn = $("#ov-sync");
  btn.disabled = true; $("#ov-synced").textContent = "Syncing…";
  try {
    await api("/api/ig/sync?days=30", { method: "POST" });
    igHistory = await api("/api/ig/history?days=90");
    renderOverview();
  } catch (e) {
    $("#ov-errors").textContent = e.message;
    $("#ov-synced").textContent = "";
  } finally { btn.disabled = false; }
}
$("#ov-sync").addEventListener("click", syncNow);
$("#ov-range").addEventListener("change", () => igHistory && renderOverview());
let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => igHistory && $("#tab-overview").classList.contains("active") && renderOverview(), 200);
});

// ================================================================ Content
let media = [];

// "updated 12 min ago" for data the server served from its cache
function updatedAgo(iso) {
  if (!iso) return "";
  const min = Math.round((Date.now() - new Date(iso)) / 60000);
  return min < 1 ? "updated just now" : min < 60 ? `updated ${min} min ago` : `updated ${Math.round(min / 60)} h ago`;
}

async function loadContent(refresh = false) {
  await loadStatus();
  if (!igStatus.connected) return;
  $("#ct-msg").textContent = refresh ? "Fetching fresh insights…" : "Loading…";
  try {
    const data = await api(`/api/ig/media?limit=50${refresh ? "&refresh=true" : ""}`);
    media = data.media;
    $("#ct-msg").textContent = `${media.length} posts · ${updatedAgo(data.fetched_at)}`;
    const errs = Object.values(data.errors || {});
    $("#ct-errors").textContent = data.errors?.insights || (errs.length ? "Some metrics unavailable: " + [...new Set(errs)].slice(0, 3).join("; ") : "");
    renderContent();
  } catch (e) { $("#ct-msg").textContent = e.message; }
}

function metric(m, key) {
  if (key.startsWith("reach_") && key !== "reach") return m.reach_at?.[key.slice(6)] ?? null;
  if (key === "engagement_rate" || key === "follows_per_1k") return m[key];
  if (key === "timestamp") return m.timestamp;
  return m.insights?.[key];
}

function renderContent() {
  const type = $("#ct-type").value, sort = $("#ct-sort").value;
  const showExcluded = $("#ct-show-excluded").checked;
  const rows = media.filter((m) => (!type || m.media_product_type === type) && (showExcluded || !m.excluded));
  rows.sort((a, b) => {
    if (a.excluded !== b.excluded) return a.excluded ? 1 : -1;  // left-out posts go last
    const va = metric(a, sort), vb = metric(b, sort);
    if (va == null && vb == null) return 0;
    if (va == null) return 1;
    if (vb == null) return -1;
    return va < vb ? 1 : va > vb ? -1 : 0;
  });
  const i = (m, k) => n(m.insights?.[k]);
  const at = (m, k) => n(m.reach_at?.[k]);
  $("#ct-table tbody").innerHTML = rows.map((m) => `<tr class="${m.excluded ? "excluded" : ""}">
    <td><input type="checkbox" data-rank="${esc(m.id)}" ${m.excluded ? "" : "checked"} title="Include in ranking"></td>
    <td><a href="${esc(m.permalink)}" target="_blank" rel="noopener"><img class="thumb" loading="lazy" src="${esc(m.thumbnail_url || m.media_url || "")}" alt=""></a></td>
    <td><div class="caption" title="${esc(m.caption)}">${esc(m.caption || "(no caption)")}</div>
      <div class="hint">${m.media_product_type === "REELS" ? "Reel" : m.media_type === "CAROUSEL_ALBUM" ? "Carousel" : "Post"} · ${fmtDate(m.timestamp.replace("+0000", "Z"))}</div></td>
    <td class="num">${at(m, "24h")}</td><td class="num">${at(m, "3d")}</td><td class="num">${at(m, "7d")}</td>
    <td class="num">${i(m, "reach")}</td><td class="num">${i(m, "views")}</td><td class="num">${i(m, "likes")}</td>
    <td class="num">${i(m, "comments")}</td><td class="num">${i(m, "shares")}</td><td class="num">${i(m, "saved")}</td>
    <td class="num">${i(m, "follows")}</td>
    <td class="num">${m.engagement_rate == null ? "—" : m.engagement_rate + "%"}</td>
    <td class="num">${m.insights?.ig_reels_avg_watch_time == null ? "—" : (m.insights.ig_reels_avg_watch_time / 1000).toFixed(1) + "s"}</td>
  </tr>`).join("") || `<tr><td colspan="15" class="hint">No posts found.</td></tr>`;
}
$("#ct-type").addEventListener("change", renderContent);
$("#ct-show-excluded").addEventListener("change", renderContent);
$("#ct-table").addEventListener("change", async (e) => {
  const id = e.target.dataset.rank;
  if (!id) return;
  const m = media.find((x) => x.id === id);
  m.excluded = !e.target.checked;
  try { await api(`/api/ig/media/${encodeURIComponent(id)}/exclude?excluded=${m.excluded}`, { method: "POST" }); }
  catch (err) { alert(err.message); m.excluded = !m.excluded; }
  renderContent();
});
$("#ct-sort").addEventListener("change", renderContent);
$("#ct-refresh").addEventListener("click", () => loadContent(true));

// ================================================================ Comments
let comments = [];

let commentsFetchedAt = null;
async function loadComments(refresh = false) {
  await loadStatus();
  if (!igStatus.connected) return;
  $("#cm-msg").textContent = refresh ? "Fetching comments…" : "Loading…";
  try {
    const data = await api(`/api/ig/comments${refresh ? "?refresh=true" : ""}`);
    comments = data.comments; commentsFetchedAt = data.fetched_at;
    renderComments();
  } catch (e) { $("#cm-msg").textContent = e.message; }
}

function renderComments() {
  const todo = $("#cm-filter").value === "todo";
  const rows = comments.filter((c) => !todo || (!c.answered && !c.handled && !c.hidden));
  $("#cm-msg").textContent = `${comments.filter((c) => !c.answered && !c.handled && !c.hidden).length} need a reply · ${comments.length} total · ${updatedAgo(commentsFetchedAt)}`;
  $("#cm-list").innerHTML = rows.map((c) => `
    <div class="comment ${c.hidden ? "hidden-comment" : ""}" data-cid="${esc(c.id)}">
      <a href="${esc(c.media.permalink)}" target="_blank" rel="noopener"><img class="thumb" src="${esc(c.media.thumbnail_url || c.media.media_url || "")}" alt=""></a>
      <div>
        <div class="meta">${userLink(c.username)} · ${fmtDate(c.timestamp.replace("+0000", "Z"))} · on “${esc(c.media.caption)}”
          ${c.answered ? '<span class="tag">replied</span>' : ""}${c.handled ? '<span class="tag">done</span>' : ""}${c.hidden ? '<span class="tag">hidden</span>' : ""}</div>
        <div class="text">${esc(c.text)}</div>
        ${c.replies.length ? `<div class="replies">${c.replies.map((r) => `<div><b>@${esc(r.username)}</b> ${esc(r.text)}</div>`).join("")}</div>` : ""}
        <div class="actions">
          <input placeholder="Reply…" data-reply-input>
          <button data-act="reply">Reply</button>
          <button data-act="handled">${c.handled ? "Mark not done" : "Mark done"}</button>
          <button data-act="hide">${c.hidden ? "Unhide" : "Hide"}</button>
          <button class="link" data-act="delete" title="Delete comment">Delete</button>
        </div>
      </div>
    </div>`).join("") || `<p class="hint">${todo ? "Nothing waiting for a reply." : "No comments on your recent posts."}</p>`;
}
$("#cm-filter").addEventListener("change", renderComments);
$("#cm-refresh").addEventListener("click", () => loadComments(true));

$("#cm-list").addEventListener("click", async (e) => {
  const act = e.target.dataset.act;
  if (!act) return;
  const box = e.target.closest("[data-cid]");
  const cid = box.dataset.cid;
  const c = comments.find((x) => x.id === cid);
  try {
    if (act === "reply") {
      const input = box.querySelector("[data-reply-input]");
      if (!input.value.trim()) return input.focus();
      e.target.disabled = true;
      await api(`/api/ig/comments/${encodeURIComponent(cid)}/reply`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: input.value }),
      });
      c.replies.push({ username: igStatus.username, text: input.value });
      c.answered = true; c.handled = true;
    } else if (act === "handled") {
      await api(`/api/ig/comments/${encodeURIComponent(cid)}/handled?handled=${!c.handled}`, { method: "POST" });
      c.handled = !c.handled;
    } else if (act === "hide") {
      await api(`/api/ig/comments/${encodeURIComponent(cid)}/hide?hide=${!c.hidden}`, { method: "POST" });
      c.hidden = !c.hidden;
    } else if (act === "delete") {
      if (!confirm(`Delete this comment from @${c.username}? This can't be undone.`)) return;
      await api(`/api/ig/comments/${encodeURIComponent(cid)}`, { method: "DELETE" });
      comments = comments.filter((x) => x.id !== cid);
    }
    renderComments();
  } catch (err) { alert(err.message); e.target.disabled = false; }
});
$("#cm-list").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.matches("[data-reply-input]")) e.target.closest("[data-cid]").querySelector('[data-act="reply"]').click();
});

// ================================================================ Publish
function syncPublishForm() {
  const kind = $("#pb-kind").value, reel = kind === "REELS";
  $("#pb-trial-wrap").hidden = !reel;
  $("#pb-feed-wrap").hidden = !reel || $("#pb-trial").checked;
  $("#pb-grad-wrap").hidden = !reel || !$("#pb-trial").checked;
  $("#pb-caption").disabled = kind === "STORIES";
  $("#pb-at").disabled = document.querySelector('input[name="pb-when"]:checked').value === "now";
}
["#pb-kind", "#pb-trial"].forEach((s) => $(s).addEventListener("change", syncPublishForm));
document.querySelectorAll('input[name="pb-when"]').forEach((r) => r.addEventListener("change", syncPublishForm));

async function loadPublish() {
  await loadStatus();
  syncPublishForm();
  await loadQueue();
  if (igStatus.connected) {
    api("/api/ig/publishing-limit").then((l) => {
      $("#pb-limit").textContent = l.total ? `API posts in last 24h: ${l.used ?? 0} of ${l.total}` : "";
    }).catch(() => {});
  }
}

async function loadQueue() {
  const posts = await api("/api/ig/posts");
  $("#pb-table tbody").innerHTML = posts.map((p) => `<tr>
    <td>${fmtDate(p.publish_at)}</td>
    <td>${esc(p.kind === "REELS" ? (p.trial ? "Trial reel" : "Reel") : p.kind.toLowerCase())}</td>
    <td><div class="caption" title="${esc(p.caption)}">${esc(p.caption || "")}</div></td>
    <td><span class="pill ${p.status}">${p.status}</span>${p.error ? `<div class="msg error">${esc(p.error)}</div>` : ""}
      ${p.permalink ? ` <a href="${esc(p.permalink)}" target="_blank" rel="noopener">view</a>` : ""}</td>
    <td>${p.status === "scheduled" ? `<button class="link" data-cancel="${p.id}">Cancel</button>` : ""}
        ${p.status === "failed" ? `<button class="link" data-retry="${p.id}">Retry</button>` : ""}</td>
  </tr>`).join("") || `<tr><td colspan="5" class="hint">Nothing scheduled or published from here yet.</td></tr>`;
  if (posts.some((p) => p.status === "publishing" || (p.status === "scheduled" && new Date(p.publish_at) <= new Date()))) {
    setTimeout(loadQueue, 5000); // watch posts that are going out
  }
}

$("#pb-table").addEventListener("click", async (e) => {
  const { cancel, retry } = e.target.dataset;
  try {
    if (cancel) await api(`/api/ig/posts/${cancel}/cancel`, { method: "POST" });
    if (retry) await api(`/api/ig/posts/${retry}/retry`, { method: "POST" });
    if (cancel || retry) loadQueue();
  } catch (err) { alert(err.message); }
});

$("#pb-upload").addEventListener("click", async () => {
  const f = $("#pb-file").files[0];
  if (!f) return $("#pb-file").click();
  const fd = new FormData(); fd.append("file", f);
  $("#pb-upload-msg").textContent = "Uploading…";
  try {
    const r = await api("/api/ig/uploads", { method: "POST", body: fd });
    $("#pb-urls").value = ($("#pb-urls").value.trim() + "\n" + r.url).trim();
    $("#pb-upload-msg").textContent = "Added.";
    $("#pb-file").value = "";
  } catch (err) { $("#pb-upload-msg").textContent = err.message; }
});

$("#pb-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#pb-msg");
  const later = document.querySelector('input[name="pb-when"]:checked').value === "later";
  if (later && !$("#pb-at").value) { msg.className = "msg error"; msg.textContent = "Pick a date and time."; return; }
  const body = {
    kind: $("#pb-kind").value,
    media_urls: $("#pb-urls").value.split(/\s+/).filter(Boolean),
    caption: $("#pb-caption").value,
    trial: $("#pb-kind").value === "REELS" && $("#pb-trial").checked,
    graduation: $("#pb-grad").value,
    share_to_feed: $("#pb-feed").checked,
    publish_at: later ? new Date($("#pb-at").value).toISOString() : null,
  };
  if (!later && !confirm("Publish this to Instagram now?")) return;
  try {
    await api("/api/ig/posts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    msg.className = "msg ok";
    msg.textContent = later ? "Scheduled." : "Publishing… videos can take a minute or two to process.";
    e.target.reset(); syncPublishForm();
    loadQueue();
  } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
});

// ================================================================ Settings
async function loadSettings() {
  const s = await loadStatus();
  $("#st-oauth").hidden = !s.oauth_available;
  if (!s.connected) {
    $("#st-status").innerHTML = `<p>Not connected.</p>`;
    return;
  }
  const days = s.expires_at ? Math.round((new Date(s.expires_at) - Date.now()) / 86400000) : null;
  const expiry = s.never_expires ? "The token never expires."
    : s.expires_at ? `Token expires ${fmtDate(s.expires_at)} (${days} days); refreshed automatically when under 10 days.`
    : "Token expiry unknown.";
  $("#st-status").innerHTML = `
    <p>Connected as <b>@${esc(s.username)}</b> (${esc(s.account_type || "")}) via the ${esc(s.api)}. ${expiry}</p>
    ${s.last_refresh_error ? `<p class="msg error">Last refresh failed: ${esc(s.last_refresh_error)}</p>` : ""}
    ${!s.can_exchange ? `<p class="hint">Tip: set IG_APP_SECRET in .env so short-lived tokens are upgraded to 60-day tokens automatically.</p>` : ""}
    <div class="row">${s.never_expires ? "" : '<button id="st-refresh">Refresh token now</button>'}<button id="st-disconnect">Disconnect</button></div>`;
  api("/api/ig/token/info").then((t) => {
    if (!t.supported) return;
    const needed = ["instagram_basic", "instagram_manage_insights", "instagram_manage_comments", "instagram_content_publish"];
    const missing = needed.filter((p) => !t.scopes.includes(p));
    const box = document.createElement("div");
    box.className = "token-info";
    box.innerHTML = `<p class="hint">Permissions on this token: ${t.scopes.map(esc).join(", ") || "none reported"}</p>` +
      (missing.length ? `<p class="msg error">Missing: ${missing.join(", ")}. Generate a new token in the Meta app (after adding these) and paste it here.</p>` : "");
    if (t.app_credentials_error) {
      box.innerHTML += `<p class="msg error">The IG_APP_ID / IG_APP_SECRET in .env were rejected (${esc(t.app_credentials_error)}).
        Use the App ID and App secret from App settings → Basic in the Meta app, then restart.</p>`;
    }
    $("#st-status").appendChild(box);
  }).catch((e) => {
    const box = document.createElement("p");
    box.className = "msg error";
    box.textContent = `Couldn't check this token's permissions: ${e.message}`;
    $("#st-status").appendChild(box);
  });
  if ($("#st-refresh")) $("#st-refresh").onclick = async () => {
    try { await api("/api/ig/token/refresh", { method: "POST" }); loadSettings(); } catch (e) { alert(e.message); }
  };
  $("#st-disconnect").onclick = async () => {
    if (!confirm("Remove the stored token? You'll need to paste a new one to reconnect.")) return;
    await api("/api/ig/token", { method: "DELETE" });
    loaded.clear(); loadSettings();
  };
}

$("#st-token-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#st-msg");
  msg.className = "msg"; msg.textContent = "Checking with Instagram…";
  try {
    const r = await api("/api/ig/token", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: $("#st-token").value, account_id: $("#st-account").value.trim() }) });
    msg.className = "msg ok"; msg.textContent = `Connected as @${r.username}.`;
    $("#st-token").value = ""; $("#st-account").value = "";
    loaded.clear(); loaded.add("settings");
    loadSettings();
  } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
});

// Open the tab named in the URL (#content, #comments…), and keep the URL in step.
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => history.replaceState(null, "", "#" + b.dataset.tab)));
const startTab = document.querySelector(`.tab[data-tab="${location.hash.slice(1)}"]`);
if (startTab) startTab.click(); else openTab("overview");
