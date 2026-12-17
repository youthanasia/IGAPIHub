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
  await loadChanges();
}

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
  html += listBox("You follow, they don't follow back", c.not_following_back);
  html += listBox("Follow you, you don't follow back", c.fans);
  $("#changes").innerHTML = html;
}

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
    msg.textContent = `Imported ${r.followers} followers and ${r.following} following.` +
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
