const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const userLink = (u) => `<a class="user" href="https://www.instagram.com/${encodeURIComponent(u)}/" target="_blank" rel="noopener">@${esc(u)}</a>`;
const fmtDate = (iso) => new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z").toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail?.[0]?.msg || body.detail || res.statusText);
  return body;
}

const stat = (label, value, sub = "") =>
  `<div class="stat"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div><div class="sub">${esc(sub)}</div></div>`;

// ------------------------------------------------------------------ tabs
document.querySelectorAll(".tab").forEach((btn) =>
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab, .panel").forEach((el) => el.classList.remove("active"));
    btn.classList.add("active");
    $(`#tab-${btn.dataset.tab}`).classList.add("active");
  })
);

// ------------------------------------------------------------- snapshots
let snapshots = [];

async function loadSnapshots() {
  snapshots = await api("/api/snapshots");
  $("#snapshots tbody").innerHTML = snapshots.length
    ? snapshots.map((s) => `<tr>
        <td>${fmtDate(s.taken_at)}</td><td>${esc(s.label)}</td>
        <td>${s.followers.toLocaleString()}</td><td>${s.following.toLocaleString()}</td>
        <td><button class="link" data-del-snap="${s.id}" title="Delete">✕</button></td></tr>`).join("")
    : `<tr><td colspan="5" class="hint">No exports uploaded yet.</td></tr>`;

  const opts = snapshots.map((s) => `<option value="${s.id}">${fmtDate(s.taken_at)} (${s.followers})</option>`).join("");
  $("#newer").innerHTML = opts;
  $("#older").innerHTML = opts;
  if (snapshots.length > 1) $("#older").value = snapshots[1].id;

  const [latest, prev] = snapshots;
  $("#snapshot-stats").innerHTML = latest
    ? stat("Followers", latest.followers.toLocaleString(), prev ? `${latest.followers - prev.followers >= 0 ? "+" : ""}${latest.followers - prev.followers} since previous` : "first snapshot") +
      stat("Following", latest.following.toLocaleString()) +
      stat("Ratio", (latest.followers / Math.max(latest.following, 1)).toFixed(2), "followers per following")
    : "";
  exportReminder();
  await loadChanges();
}

// A second export is what shows who left: nudge after a week.
const EXPORT_EVERY_DAYS = 7;
function exportReminder() {
  const box = $("#export-reminder");
  const latest = snapshots[0];
  const days = latest ? Math.floor((Date.now() - new Date(fmtIso(latest.taken_at))) / 86400000) : null;
  if (latest && days < EXPORT_EVERY_DAYS) { box.hidden = true; return; }
  box.hidden = false;
  box.innerHTML = latest
    ? `Your last export is <b>${days} days old</b>. Request a new one (Followers and following, All time) and upload it here to see who unfollowed and who stayed.`
    : "No export uploaded yet. Upload one below to see who doesn't follow you back.";
}
const fmtIso = (iso) => (iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");

function listBox(title, items, render = userLink, note = "") {
  return `<div class="list"><h3>${esc(title)} <span class="count">${items.length}</span></h3>
    ${note ? `<p class="hint" style="margin:0 0 6px">${esc(note)}</p>` : ""}
    ${items.length ? `<ul>${items.map((i) => `<li>${render(i)}</li>`).join("")}</ul>` : `<p class="empty">None</p>`}</div>`;
}

async function loadChanges() {
  if (!snapshots.length) { $("#changes").innerHTML = `<p class="hint">Upload an export to see your followers.</p>`; return; }
  const older = $("#older").value, newer = $("#newer").value;
  const q = new URLSearchParams({ newer });
  if (older && older !== newer) q.set("older", older);
  const c = await api(`/api/changes?${q}`);

  let html = "";
  if (c.unfollowed) {
    html += listBox("Unfollowed you", c.unfollowed,
      (u) => `${userLink(u.username)}${u.from_outreach ? ' <span class="tag warn">outreach</span>' : ""}`);
    html += listBox("New followers", c.new_followers);
  } else {
    html += `<div class="list"><h3>Unfollowed / new</h3><p class="empty">Upload a second export later to see who unfollowed and who's new.</p></div>`;
  }
  $("#changes").innerHTML = html;
  nfb = c.not_following_back || [];
  nfbFresh = c.freshness || null;
  nfbMarked = c.marked_follows_me || [];
  renderStale();
  await Promise.all([loadLookups(), loadAnalysis(), loadUnfollow()]);
}

// ------------------------------------------- not following back (+ follower counts)
let nfb = [];
let nfbFresh = null;     // how old the export behind these lists is
let nfbMarked = [];      // marked "follows me" since that export
let lookups = {};
const DAY = 86400;

// The lists come from the last export, not live data: say so when it is getting old.
function renderStale() {
  const box = $("#nfb-stale"), f = nfbFresh;
  if (!f || !f.stale) { box.hidden = true; return; }
  const days = Math.floor(f.age_days);
  const gained = f.gained_since > 0
    ? ` You've gained <b>${f.gained_since} followers</b> since then (${f.export_followers} → ${f.live_followers}), and anyone you follow among them still shows here as not following back.`
    : "";
  box.hidden = false;
  box.innerHTML = `These lists come from your export of ${fmtDate(f.export_at)}, <b>${days} day${days === 1 ? "" : "s"} old</b>.${gained}
    Check a profile before unfollowing and press <b>Follows me</b> if they do, or upload a new export.`;
}

async function markFollowsMe(username, follows) {
  await api(`/api/follows-me/${encodeURIComponent(username)}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ follows }),
  });
  await loadChanges();
}

async function loadLookups() {
  lookups = {};
  for (let i = 0; i < nfb.length; i += 150) {
    const chunk = nfb.slice(i, i + 150).map((r) => r.username).join(",");
    Object.assign(lookups, await api(`/api/ig/lookup?usernames=${encodeURIComponent(chunk)}`));
  }
  renderNfb();
}

function renderNfb() {
  const now = Date.now() / 1000;
  const filter = $("#nfb-filter").value, sort = $("#nfb-sort").value;
  const cutoff = nfbFresh ? nfbFresh.grace_cutoff : now - 2 * DAY;
  const rows = nfb.map((r) => ({ ...r, ...(lookups[r.username] || {}), username: r.username })).filter((r) =>
    filter === "big" ? (r.followers || 0) >= 10000
    : filter === "old" ? r.since && r.since <= cutoff
    : filter === "recent" ? r.since && r.since > cutoff : true);
  rows.sort((a, b) => sort === "followers" ? (b.followers ?? -1) - (a.followers ?? -1)
    : sort === "oldest" ? (a.since || Infinity) - (b.since || Infinity) : (b.since || 0) - (a.since || 0));
  const looked = nfb.filter((r) => lookups[r.username]).length;
  $("#nfb-count").textContent = `${rows.length} of ${nfb.length}` + (nfb.length ? ` · ${looked} looked up` : "");
  const fmtSince = (t) => t ? new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "—";
  $("#nfb-table tbody").innerHTML = rows.map((r) => `<tr data-fm="${esc(r.username)}">
    <td>${userLink(r.username)}${(r.followers || 0) >= 10000 ? ' <span class="tag warn">big page</span>' : ""}</td>
    <td>${fmtSince(r.since)}</td>
    <td class="num">${r.status === "personal" ? '<span class="hint">personal</span>' : r.followers == null ? "—" : r.followers.toLocaleString()}</td>
    <td class="num">${r.follows == null ? "—" : r.follows.toLocaleString()}</td>
    <td>${esc(r.name || "")}</td>
    <td class="row small" style="justify-content:flex-end"><button data-fm-act="on" title="They follow you: hide until the next export">Follows me</button></td></tr>`).join("")
    || `<tr><td colspan="6" class="hint">${nfb.length ? "None match this filter." : "Upload an export to see this list."}</td></tr>`;
  $("#nfb-marked summary").textContent = `Marked as following you (${nfbMarked.length})`;
  $("#nfb-marked-list").innerHTML = nfbMarked.length
    ? `<div class="chips" style="margin-top:8px">${nfbMarked.map((u) => `<span class="chip" data-fm="${esc(u)}">@${esc(u)}<button class="link x" data-fm-act="off" title="Show as not following back again">✕</button></span>`).join("")}</div>`
    : '<p class="hint">None. Press Follows me on an account whose profile shows it follows you; the mark lasts until your next export.</p>';
}

document.addEventListener("click", async (e) => {
  const act = e.target.dataset.fmAct;
  if (!act) return;
  e.target.disabled = true;
  try { await markFollowsMe(e.target.closest("[data-fm]").dataset.fm, act === "on"); }
  catch (err) { $("#nfb-msg").className = "msg error"; $("#nfb-msg").textContent = err.message; e.target.disabled = false; }
});

$("#nfb-filter").addEventListener("change", renderNfb);
$("#nfb-sort").addEventListener("change", renderNfb);
$("#nfb-lookup").addEventListener("click", async () => {
  const btn = $("#nfb-lookup"), msg = $("#nfb-msg");
  const todo = nfb.map((r) => r.username).filter((u) => !lookups[u] || lookups[u].status === "error");
  if (!todo.length) { msg.className = "msg ok"; msg.textContent = "All accounts already looked up (refreshed weekly)."; return; }
  btn.disabled = true;
  try {
    for (let i = 0; i < todo.length; i += 25) {
      msg.className = "msg"; msg.textContent = `Looking up ${Math.min(i + 25, todo.length)} of ${todo.length}…`;
      Object.assign(lookups, await api("/api/ig/lookup", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ usernames: todo.slice(i, i + 25) }),
      }));
      renderNfb();
    }
    msg.className = "msg ok"; msg.textContent = "Done.";
  } catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
  finally { btn.disabled = false; loadUnfollow(); }
});

// ------------------------------------------------------- daily unfollow list
let unfollow = null;
const fmtDay = (t) => t ? new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "—";

async function loadUnfollow() {
  unfollow = await api("/api/unfollow");
  renderUnfollow();
}

function renderUnfollow() {
  const u = unfollow;
  if (document.activeElement !== $("#uf-per-day")) $("#uf-per-day").value = u.per_day;
  if (!u.available) {
    $("#uf-count").textContent = "";
    $("#uf-table tbody").innerHTML = `<tr><td colspan="5" class="hint">Upload an export to get a daily list.</td></tr>`;
    return;
  }
  $("#uf-count").textContent = `${u.done_today} of ${u.items.length} done today · ${u.left_after_today} more after today · ${u.done_total} done in total`
    + (u.returned ? ` · ${u.returned} back on the list, still followed after Done` : "")
    + (u.waiting ? ` · ${u.waiting} followed too close to the export to judge` : "");
  const followers = (r) => r.personal ? '<span class="hint">personal</span>' : r.followers == null ? "—" : r.followers.toLocaleString();
  const doneBefore = (r) => !r.done_before ? "" : r.followed_again
    ? ` <span class="tag" title="You marked this Done on ${esc(r.done_before)} and followed them again later">followed again</span>`
    : ` <span class="tag warn" title="You marked this Done on ${esc(r.done_before)}, but your latest export shows you still follow them">still followed</span>`;
  $("#uf-table tbody").innerHTML = u.items.map((r) => `<tr class="${r.status === "done" ? "done" : ""}" data-uf="${esc(r.username)}" data-fm="${esc(r.username)}">
    <td>${userLink(r.username)}${(r.followers || 0) >= 10000 ? ' <span class="tag warn">big page</span>' : ""}${doneBefore(r)}</td>
    <td>${fmtDay(r.since)}</td><td class="num">${followers(r)}</td><td>${esc(r.name || "")}</td>
    <td class="row small" style="justify-content:flex-end">${r.status === "done"
      ? '<button data-uf-act="undo">Undo</button>'
      : '<button data-uf-act="done">Done</button><button data-uf-act="keep" title="Never suggest this account">Keep</button><button data-fm-act="on" title="They follow you: the export is out of date. Hidden until the next export">Follows me</button>'}</td></tr>`).join("")
    || `<tr><td colspan="5" class="hint">Nothing left to unfollow. Everyone you followed 2+ days ago follows you back, or is kept.</td></tr>`;
  $("#uf-kept summary").textContent = `Kept accounts (${u.kept.length})`;
  $("#uf-kept-list").innerHTML = u.kept.length
    ? `<div class="chips" style="margin-top:8px">${u.kept.map((r) => `<span class="chip" data-uf="${esc(r.username)}">@${esc(r.username)}<button class="link x" data-uf-act="undo" title="Suggest again">✕</button></span>`).join("")}</div>`
    : '<p class="hint">None. Press Keep on an account to stop it being suggested.</p>';
}

document.addEventListener("click", async (e) => {
  const act = e.target.dataset.ufAct;
  if (!act) return;
  const username = e.target.closest("[data-uf]").dataset.uf;
  e.target.disabled = true;
  try {
    await api(`/api/unfollow/${encodeURIComponent(username)}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: act === "undo" ? null : act }),
    });
    await loadUnfollow();
  } catch (err) { $("#uf-msg").className = "msg error"; $("#uf-msg").textContent = err.message; e.target.disabled = false; }
});
$("#uf-per-day").addEventListener("change", async (e) => {
  try {
    await api("/api/unfollow-settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ per_day: +e.target.value }) });
    await loadUnfollow();
  } catch (err) { $("#uf-msg").className = "msg error"; $("#uf-msg").textContent = err.message; }
});

$("#older").addEventListener("change", loadChanges);
$("#newer").addEventListener("change", loadChanges);

$("#upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#upload-msg");
  const fd = new FormData();
  fd.append("file", $("#upload-file").files[0]);
  fd.append("label", $("#upload-label").value);
  msg.className = "msg"; msg.textContent = "Uploading…";
  try {
    const r = await api("/api/snapshots", { method: "POST", body: fd });
    msg.className = "msg ok";
    msg.textContent = `Imported ${r.followers} followers and ${r.following} following ` +
      `(follow dates found for ${r.following_with_dates} of ${r.following}).` +
      (r.outreach_updated ? ` Updated ${r.outreach_updated} outreach statuses.` : "");
    e.target.reset();
    await Promise.all([loadSnapshots(), loadOutreach()]);
  } catch (err) {
    msg.className = "msg error"; msg.textContent = err.message;
  }
});

document.addEventListener("click", async (e) => {
  const snap = e.target.dataset.delSnap;
  if (snap && confirm("Delete this snapshot?")) {
    await api(`/api/snapshots/${snap}`, { method: "DELETE" });
    loadSnapshots();
  }
  const out = e.target.dataset.delOut;
  if (out && confirm("Delete this outreach entry?")) {
    await api(`/api/outreach/${out}`, { method: "DELETE" });
    loadOutreach();
  }
});

// -------------------------------------------------------------- outreach
let outreach = [];
const STATUS_LABELS = { pending: "Pending", followed_back: "Followed back", no_response: "No response", unfollowed: "Unfollowed" };

async function loadOutreach() {
  const data = await api("/api/outreach");
  outreach = data.items;
  const s = data.stats;
  $("#outreach-stats").innerHTML =
    stat("Contacted", s.total) +
    stat("Followed back", s.followed_back + s.unfollowed, `${s.follow_back_rate}% follow-back rate`) +
    stat("Still following", s.followed_back, `${s.retention_rate}% kept`) +
    stat("Pending", s.pending) +
    stat("Unfollowed later", s.unfollowed);
  renderOutreach();
}

function renderOutreach() {
  const text = $("#o-filter").value.trim().toLowerCase();
  const status = $("#o-status-filter").value;
  const rows = outreach.filter((o) =>
    (!status || o.status === status) &&
    (!text || [o.username, o.source, o.notes].some((f) => (f || "").toLowerCase().includes(text))));
  $("#outreach tbody").innerHTML = rows.length
    ? rows.map((o) => `<tr>
        <td>${esc(o.contacted_on)}</td><td>${userLink(o.username)}</td><td>${esc(o.action)}</td>
        <td>${/^https?:/.test(o.source || "") ? `<a href="${esc(o.source)}" target="_blank" rel="noopener">link</a>` : esc(o.source)}</td>
        <td>${esc(o.notes)}</td>
        <td><select class="status-${o.status}" data-status="${o.id}">
          ${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}" ${k === o.status ? "selected" : ""}>${v}</option>`).join("")}
        </select></td>
        <td><button class="link" data-del-out="${o.id}" title="Delete">✕</button></td></tr>`).join("")
    : `<tr><td colspan="7" class="hint">Nothing logged yet.</td></tr>`;
}

$("#o-filter").addEventListener("input", renderOutreach);
$("#o-status-filter").addEventListener("change", renderOutreach);

document.addEventListener("change", async (e) => {
  const id = e.target.dataset.status;
  if (!id) return;
  await api(`/api/outreach/${id}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status: e.target.value }),
  });
  loadOutreach();
});

$("#o-date").valueAsDate = new Date();
$("#outreach-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/outreach", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: $("#o-username").value,
        contacted_on: $("#o-date").value || null,
        action: $("#o-action").value,
        source: $("#o-source").value || null,
        notes: $("#o-notes").value || null,
      }),
    });
    $("#o-username").value = ""; $("#o-notes").value = "";
    $("#o-username").focus();
    loadOutreach();
  } catch (err) { alert(err.message); }
});

loadSnapshots();
loadOutreach();


// ------------------------------------------------ outreach analysis + true fans
let fans = [];

async function lookupMissing(usernames, msgEl, onProgress) {
  const todo = usernames.filter((u) => !lookups[u] || lookups[u].status === "error");
  if (!todo.length) { msgEl.className = "msg ok"; msgEl.textContent = "All accounts already looked up (refreshed weekly)."; return; }
  for (let i = 0; i < todo.length; i += 25) {
    msgEl.className = "msg"; msgEl.textContent = `Looking up ${Math.min(i + 25, todo.length)} of ${todo.length}…`;
    Object.assign(lookups, await api("/api/ig/lookup", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ usernames: todo.slice(i, i + 25) }),
    }));
    onProgress();
  }
  msgEl.className = "msg ok"; msgEl.textContent = "Done.";
}

let analysisData = null;   // also used by the Post insights tab (when people followed)
async function loadAnalysis() {
  const a = await api("/api/analysis");
  analysisData = a;
  if (!a.available) {
    $("#an-stats").innerHTML = "";
    $("#an-note").textContent = a.reason || "Upload an export to see this.";
    fans = []; renderFans();
    return;
  }
  $("#an-note").textContent = "";
  const c = a.counts, fb = a.follow_back_hours;
  $("#an-stats").innerHTML =
    stat("Followed you first", c.they_followed_first + c.fans, `${Math.round(100 * (c.they_followed_first + c.fans) / c.followers)}% of followers`) +
    stat("Followed back after you", c.you_followed_first, `${Math.round(100 * c.you_followed_first / c.followers)}% of followers`) +
    stat("Time to follow back", fb.median == null ? "—" : fb.median < 1 ? `${Math.round(fb.median * 60)} min` : `${fb.median} h`,
         fb.within_24h == null ? "" : `median · ${fb.within_24h}% within 24h`) +
    stat("Won't follow back", a.no_follow_back_48h.length, "followed 2+ days ago, no follow back") +
    stat("True fans", c.fans, "follow you, you don't follow");
  const w = a.weeks.filter((x) => x.followed >= 5);
  const last = w[w.length - 1], best = w.reduce((m, x) => (x.rate > (m?.rate ?? -1) ? x : m), null);
  $("#an-insight").textContent = last && best && best !== last
    ? `Best week for follow-backs: ${best.rate}% (week of ${new Date(best.day).toLocaleDateString(undefined, { day: "numeric", month: "short" })}). Latest week: ${last.rate}%.`
    : "";
  Charts.bars($("#chart-fbrate"), a.weeks, { key: "rate", label: "Followed back (%)" });
  Charts.bars($("#chart-newf"), a.new_followers_per_week, { key: "new_followers", label: "New followers" });
  const r = a.retention;
  $("#an-retention").innerHTML = r ? `<h3 class="sub" style="margin-top:14px">Who stayed since the previous export</h3><div class="stats">${[
      ["You followed first", r.you_followed_first], ["They followed first", r.they_followed_first], ["You don't follow them", r.you_dont_follow]]
      .map(([label, g]) => stat(label, g.was ? `${Math.round(100 * g.still / g.was)}%` : "—", `${g.still} of ${g.was} still follow`)).join("")}</div>`
    : `<p class="hint">Upload another export in a week or so to see who stayed and who left, by group.</p>`;
  fans = a.fans;
  const missing = fans.map((f) => f.username).filter((u) => !lookups[u]);
  for (let i = 0; i < missing.length; i += 150) {
    Object.assign(lookups, await api(`/api/ig/lookup?usernames=${encodeURIComponent(missing.slice(i, i + 150).join(","))}`));
  }
  renderFans();
}

function renderFans() {
  const sort = $("#fans-sort").value;
  const rows = fans.map((f) => ({ ...(lookups[f.username] || {}), ...f }));
  rows.sort((a, b) => sort === "followers" ? (b.followers ?? -1) - (a.followers ?? -1)
    : sort === "oldest" ? (a.since || Infinity) - (b.since || Infinity) : (b.since || 0) - (a.since || 0));
  $("#fans-count").textContent = fans.length ? `${fans.length}` : "";
  const fmtSince = (t) => t ? new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "—";
  $("#fans-table tbody").innerHTML = rows.map((r) => `<tr>
    <td>${userLink(r.username)}</td><td>${fmtSince(r.since)}</td>
    <td class="num">${r.status === "personal" ? '<span class="hint">personal</span>' : r.followers == null ? "—" : r.followers.toLocaleString()}</td>
    <td class="num">${r.follows == null ? "—" : r.follows.toLocaleString()}</td>
    <td>${esc(r.name || "")}</td></tr>`).join("") || `<tr><td colspan="5" class="hint">Upload an export to see this list.</td></tr>`;
}

$("#fans-sort").addEventListener("change", renderFans);
$("#fans-lookup").addEventListener("click", async () => {
  const btn = $("#fans-lookup"); btn.disabled = true;
  try { await lookupMissing(fans.map((f) => f.username), $("#fans-msg"), renderFans); }
  catch (e) { $("#fans-msg").className = "msg error"; $("#fans-msg").textContent = e.message; }
  finally { btn.disabled = false; }
});
