// Experiments tab: posting-time and hashtag tests, hashtags used by bigger pages, hashtag research.
// Reuses $, esc, api, n, fmtDate, userLink, loaders, openTab, loadStatus, median from app.js / ig.js.

const EX_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const EX_DEFAULT_SLOTS = [{ weekday: 4, hour: 18 }, { weekday: 6, hour: 13 }, { weekday: 2, hour: 10 }, { weekday: 1, hour: 19 }];
const EX_DEFAULT_SETS = [{ label: "Set A", tags: "" }, { label: "Set B", tags: "" }, { label: "No hashtags", tags: "" }];
const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const json = (body) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
let exList = [];

async function loadExperiments() {
  await loadStatus();
  // your own reels' likes, to compare hashtags' top posts against (served from cache)
  if (igStatus.connected && !media.length) api("/api/ig/media?limit=50").then((d) => { media = d.media; renderResearched(); }).catch(() => {});
  exList = await api("/api/experiments");
  await Promise.all([renderExperiment("time"), renderExperiment("hashtags")]);
  loadResearched().catch((e) => console.error(e));
  loadPageLists().catch((e) => console.error(e));
}
loaders.experiments = loadExperiments;
if ($("#tab-experiments").classList.contains("active")) openTab("experiments");

// ------------------------------------------------------------------ experiments
async function renderExperiment(kind, viewId = null) {
  const box = $(kind === "time" ? "#ex-time" : "#ex-tags");
  const mine = exList.filter((e) => e.kind === kind);
  const running = mine.find((e) => !e.ended_on);
  const past = mine.filter((e) => e.ended_on);
  const show = viewId ? mine.find((e) => e.id === viewId) : running;
  const pastHtml = past.length ? `<details class="chart-table" style="margin-top:12px"><summary>Past tests (${past.length})</summary>
    ${past.map((e) => `<div class="row small" style="margin-top:6px">${fmtDate(e.started_on)} – ${fmtDate(e.ended_on)}:
      ${e.config.arms.map((a) => esc(a.label)).join(" · ")}
      <button data-ex-view="${e.id}" data-ex-kind="${kind}">View</button><button class="link" data-ex-del="${e.id}" title="Delete">✕</button></div>`).join("")}</details>` : "";
  if (!show) { box.innerHTML = setupForm(kind) + pastHtml; return; }
  box.innerHTML = `<p class="hint">Loading results…</p>`;
  let r;
  try { r = await api(`/api/experiments/${show.id}`); }
  catch (e) { box.innerHTML = `<p class="msg error">${esc(e.message)}</p>` + pastHtml; return; }
  box.innerHTML = resultsHtml(r) + pastHtml;
}

function setupForm(kind) {
  if (kind === "time") {
    const slot = (s = { weekday: 4, hour: 18 }) => `<div class="row small ex-slot">
      <select data-f="weekday">${EX_DAYS.map((d, i) => `<option value="${i}" ${i === s.weekday ? "selected" : ""}>${d}</option>`).join("")}</select>
      <input type="time" data-f="time" value="${String(s.hour).padStart(2, "0")}:00" step="900">
      <button type="button" class="link" data-ex-remove title="Remove">✕</button></div>`;
    return `<form class="stack ex-setup" data-kind="time">
      <div class="ex-rows">${EX_DEFAULT_SLOTS.map(slot).join("")}</div>
      <div class="row small"><button type="button" data-ex-add="time">Add a slot</button>
        <span class="hint">Times are in your time zone (${esc(timeZone)}). 3–4 slots is plenty: more slots take longer to settle.</span></div>
      <div><button type="submit">Start the test</button></div><p class="msg"></p></form>`;
  }
  const set = (s) => `<div class="row small ex-set">
    <input data-f="label" value="${esc(s.label)}" style="width:9em">
    <input data-f="tags" value="${esc(s.tags)}" placeholder="${s.label === "No hashtags" ? "(leave empty for no hashtags)" : "#mustang #v8 #carsofinstagram"}" style="flex:1">
    <button type="button" class="link" data-ex-remove title="Remove">✕</button></div>`;
  return `<form class="stack ex-setup" data-kind="hashtags">
    <label class="stack">Tags you always use (left out of the comparison)<input data-f="ignore" value="#redlinejohn"></label>
    <div class="ex-rows">${EX_DEFAULT_SETS.map(set).join("")}</div>
    <div class="row small"><button type="button" data-ex-add="hashtags">Add a set</button>
      <span class="hint">Tip: fill the sets from <b>Hashtags used by bigger pages</b> below. Keep the rest of the caption style the same.</span></div>
    <div><button type="submit">Start the test</button></div><p class="msg"></p></form>`;
}

function resultsHtml(r) {
  const arms = r.arms;
  const maxHigh = Math.max(1, ...arms.map((a) => a.high ?? a.expected ?? 0));
  const best = r.verdict.best;
  const nextHtml = r.next ? `<div class="notice" style="margin:0 0 12px">Next reel: ${r.kind === "time"
      ? `post on <b>${esc(r.next.label)}</b> (${new Date(r.next.at).toLocaleString(undefined, { weekday: "long", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })})`
      : `use <b>${esc(r.next.label)}</b>: ${r.next.tags.length ? r.next.tags.map(esc).join(" ") : "no hashtags"}${r.config.ignore?.length ? ` <span class="hint">(plus ${r.config.ignore.map(esc).join(" ")})</span>` : ""}`}</div>` : "";
  const verdictClass = r.verdict.state === "clear" ? "msg ok" : "msg";
  const range = (a) => a.low == null ? "" : `<span class="ex-range" title="likely range ${n(a.low)}–${n(a.high)}">
      <span class="ex-range-bar" style="left:${(100 * a.low) / maxHigh}%;width:${Math.max(1, (100 * (a.high - a.low)) / maxHigh)}%"></span>
      <span class="ex-range-dot" style="left:${(100 * a.expected) / maxHigh}%"></span></span>`;
  const armOpts = (p) => `<select data-ex-assign="${esc(p.id)}" data-ex-id="${r.id}" ${r.ended_on ? "disabled" : ""}>
      <option value="auto" ${!p.manual ? "selected" : ""}>Automatic${p.auto_arm != null ? ` (${esc(arms[p.auto_arm].label)})` : " (none)"}</option>
      ${arms.map((a, i) => `<option value="${i}" ${p.manual && p.arm === i ? "selected" : ""}>${esc(a.label)}</option>`).join("")}
      <option value="-1" ${p.manual && p.arm === -1 ? "selected" : ""}>Leave out</option></select>`;
  const waiting = (arm) => r.posts.filter((p) => p.arm === arm && p.state === "waiting").length;
  const STATE = { counted: "counted", waiting: "waiting for 24h", outside: "not in a test slot", missed: "no 24h figure", "left out": "left out" };
  return `${nextHtml}
    <p class="${verdictClass}" style="margin-top:0">${esc(r.verdict.text)}</p>
    <table class="ex-arms"><thead><tr><th>${r.kind === "time" ? "Slot" : "Hashtag set"}</th><th class="num">Reels counted</th>
      <th class="num">Expected reach after 24h</th><th class="num">Likely range</th><th style="width:30%"></th></tr></thead><tbody>
      ${arms.map((a) => `<tr><td>${a.arm === best ? "<b>" : ""}${esc(a.label)}${a.arm === best ? "</b>" : ""}
        ${r.kind === "hashtags" ? `<div class="hint" style="margin:0">${r.config.arms[a.arm].tags.map(esc).join(" ") || "no hashtags"}</div>` : ""}</td>
        <td class="num">${a.posts}${waiting(a.arm) ? ` <span class="hint" title="Posted, but its 24-hour reach isn't in yet">+ ${waiting(a.arm)} waiting</span>` : ""}</td><td class="num">${n(a.expected)}</td>
        <td class="num">${a.low == null ? "—" : `${n(a.low)}–${n(a.high)}`}</td><td>${range(a)}</td></tr>`).join("")}
    </tbody></table>
    <p class="hint">Expected reach is the typical 24-hour reach for that ${r.kind === "time" ? "slot" : "set"} (geometric mean, so one viral reel can't decide it).
      The likely range is where the true figure probably sits (90%); ranges that overlap a lot mean it's too early to call.</p>
    <details class="chart-table"><summary>Reels since the test started (${r.posts.length})</summary>
      <table><thead><tr><th></th><th>Reel</th><th>Posted</th>${r.kind === "hashtags" ? "<th>Hashtags</th>" : ""}<th>Counts for</th><th>Status</th><th class="num">Reach 24h</th></tr></thead><tbody>
      ${r.posts.map((p) => `<tr><td><a href="${esc(p.permalink)}" target="_blank" rel="noopener"><img class="thumb" loading="lazy" src="${esc(p.thumbnail_url || "")}" alt=""></a></td>
        <td><div class="caption">${esc(p.caption || "(no caption)")}</div></td><td>${fmtDate(p.timestamp.replace("+0000", "Z"))}</td>
        ${r.kind === "hashtags" ? `<td class="hint">${p.tags.map(esc).join(" ") || "none"}</td>` : ""}
        <td>${armOpts(p)}</td><td class="hint">${STATE[p.state] || p.state}</td><td class="num">${n(p.reach_24h)}</td></tr>`).join("")
        || `<tr><td colspan="7" class="hint">No reels since ${fmtDate(r.started_on)} yet.</td></tr>`}
      </tbody></table></details>
    <div class="row small" style="margin-top:10px">${r.ended_on
      ? `<span class="hint">Ended ${fmtDate(r.ended_on)}.</span><button data-ex-close="${r.kind}">Close</button>`
      : `<span class="hint">Started ${fmtDate(r.started_on)}.</span><button data-ex-end="${r.id}">End this test</button>`}</div>`;
}

document.addEventListener("click", async (e) => {
  const t = e.target;
  if (t.dataset.exAdd) {
    const rows = t.closest("form").querySelector(".ex-rows");
    const last = rows.lastElementChild;
    if (last) rows.appendChild(last.cloneNode(true)); else renderExperiment(t.dataset.exAdd);
    if (t.dataset.exAdd === "hashtags") { const r = rows.lastElementChild; r.querySelector('[data-f="label"]').value = `Set ${String.fromCharCode(64 + rows.children.length)}`; r.querySelector('[data-f="tags"]').value = ""; }
  } else if (t.matches("[data-ex-remove]")) {
    const rows = t.closest(".ex-rows");
    if (rows.children.length > 2) t.parentElement.remove();
  } else if (t.dataset.exEnd) {
    if (!confirm("End this test? Its results are kept under Past tests.")) return;
    await api(`/api/experiments/${t.dataset.exEnd}/end`, { method: "POST" });
    loadExperiments();
  } else if (t.dataset.exView) {
    renderExperiment(t.dataset.exKind, +t.dataset.exView);
  } else if (t.dataset.exClose) {
    renderExperiment(t.dataset.exClose);
  } else if (t.dataset.exDel) {
    if (!confirm("Delete this past test?")) return;
    await api(`/api/experiments/${t.dataset.exDel}`, { method: "DELETE" });
    loadExperiments();
  }
});

document.addEventListener("submit", async (e) => {
  const form = e.target.closest(".ex-setup");
  if (!form) return;
  e.preventDefault();
  const kind = form.dataset.kind, msg = form.querySelector(".msg");
  let config;
  if (kind === "time") {
    config = { timezone: timeZone, arms: [...form.querySelectorAll(".ex-slot")].map((r) => {
      const [h, m] = (r.querySelector('[data-f="time"]').value || "18:00").split(":").map(Number);
      return { weekday: +r.querySelector('[data-f="weekday"]').value, hour: h, minute: m };
    }) };
  } else {
    config = { ignore: [form.querySelector('[data-f="ignore"]').value],
      arms: [...form.querySelectorAll(".ex-set")].map((r) => ({ label: r.querySelector('[data-f="label"]').value, tags: [r.querySelector('[data-f="tags"]').value] })) };
  }
  try {
    await api("/api/experiments", json({ kind, config }));
    loadExperiments();
  } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
});

document.addEventListener("change", async (e) => {
  const mid = e.target.dataset.exAssign;
  if (!mid) return;
  const v = e.target.value;
  await api(`/api/experiments/${e.target.dataset.exId}/assign`, json({ media_id: mid, arm: v === "auto" ? null : +v }));
  const kind = exList.find((x) => x.id === +e.target.dataset.exId)?.kind;
  renderExperiment(kind);
});

// ------------------------------------------------------------ hashtags used by bigger pages
// saved lists ("Car pages", "AI music creators")
let pageLists = {};
async function loadPageLists(select = $("#ph-lists").value) {
  pageLists = await api("/api/page-lists");
  $("#ph-lists").innerHTML = `<option value="">—</option>` + Object.keys(pageLists).map((k) =>
    `<option ${k === select ? "selected" : ""}>${esc(k)}</option>`).join("");
}
$("#ph-lists").addEventListener("change", (e) => {
  const users = pageLists[e.target.value];
  if (users) { $("#ph-users").value = users.join("\n"); $("#ph-list-name").value = e.target.value; $("#ph-results").innerHTML = ""; }
});
$("#ph-list-save").addEventListener("click", async () => {
  const name = $("#ph-list-name").value.trim();
  const usernames = $("#ph-users").value.split(/[\s,]+/).filter(Boolean);
  try { await api("/api/page-lists", json({ name, usernames })); await loadPageLists(name); $("#ph-msg").className = "msg ok"; $("#ph-msg").textContent = `Saved "${name}".`; }
  catch (e) { $("#ph-msg").className = "msg error"; $("#ph-msg").textContent = e.message; }
});
$("#ph-list-del").addEventListener("click", async () => {
  const name = $("#ph-lists").value;
  if (!name || !confirm(`Delete the list "${name}"?`)) return;
  await api(`/api/page-lists/${encodeURIComponent(name)}`, { method: "DELETE" });
  await loadPageLists("");
});

$("#ph-suggest").addEventListener("click", async () => {
  const list = await api(`/api/page-suggestions?min_followers=${Math.max(0, +$("#ph-min").value || 0)}`);
  $("#ph-suggestions").innerHTML = list.length
    ? `<p class="hint">Pages you follow (from your export and follower lookups), biggest first. Tick the ones to read:</p>
       <div class="chips">${list.map((p) => `<label class="chip"><input type="checkbox" value="${esc(p.username)}"> @${esc(p.username)}
         <span class="hint">${n(p.followers)}</span></label>`).join("")}</div>
       <button id="ph-use" type="button" style="margin-top:8px">Add ticked pages</button>`
    : `<p class="hint">No pages that size found. Lower the minimum, run <b>Look up follower counts</b> on the Not following back tab first, or type usernames above.</p>`;
});
document.addEventListener("click", (e) => {
  if (e.target.id !== "ph-use") return;
  const ticked = [...document.querySelectorAll("#ph-suggestions input:checked")].map((i) => i.value);
  const have = $("#ph-users").value.split(/[\s,]+/).filter(Boolean);
  $("#ph-users").value = [...new Set([...have, ...ticked])].join("\n");
  $("#ph-suggestions").innerHTML = "";
});

$("#ph-run").addEventListener("click", async () => {
  const usernames = $("#ph-users").value.split(/[\s,]+/).map((u) => u.replace(/^@/, "")).filter(Boolean);
  const msg = $("#ph-msg");
  if (!usernames.length) { msg.className = "msg error"; msg.textContent = "Add some usernames first."; return; }
  msg.className = "msg"; msg.textContent = `Reading ${Math.min(usernames.length, 30)} pages…`;
  $("#ph-run").disabled = true;
  try {
    const r = await api("/api/ig/page-hashtags", json({ usernames }));
    const errs = Object.entries(r.errors);
    msg.className = errs.length ? "msg error" : "msg ok";
    msg.textContent = errs.length ? `Couldn't read: ${errs.map(([u, m]) => (u === "_rate_limit" ? m : `@${u} (${m})`)).join("; ")}` : `Read ${r.pages.length} pages.`;
    const lift = (v) => (v == null ? "—" : `${v.toFixed(1)}×`);
    $("#ph-results").innerHTML = `
      <table><thead><tr><th>Page</th><th class="num">Followers</th><th class="num">Posts read</th><th class="num">Posts with hashtags</th><th class="num">Hashtags per post</th></tr></thead><tbody>
      ${r.pages.map((p) => `<tr><td>${userLink(p.username)}</td><td class="num">${n(p.followers)}</td><td class="num">${p.posts}</td>
        <td class="num">${p.with_tags}</td><td class="num">${n(p.median_tags)}</td></tr>`).join("")}</tbody></table>
      <h3 class="sub" style="margin-top:14px">Hashtags they use (most pages first)</h3>
      <table><thead><tr><th>Hashtag</th><th class="num">Pages using it</th><th class="num">Posts</th><th class="num">Likes vs usual</th><th></th></tr></thead><tbody>
      ${r.tags.slice(0, 60).map((t) => `<tr><td>${esc(t.tag)}</td><td class="num" title="${t.page_names.map((u) => "@" + u).join(", ")}">${t.pages}</td>
        <td class="num">${t.posts}</td><td class="num">${lift(t.lift)}</td>
        <td><button data-hr-tag="${esc(t.tag)}" title="Look this tag up (uses 1 of your 30 a week)">Research</button></td></tr>`).join("")
        || '<tr><td colspan="5" class="hint">None of these pages use hashtags in their recent posts.</td></tr>'}</tbody></table>
      <p class="hint">Hover the page count to see which pages. A tag used by many pages is common in your niche; a high <b>likes vs usual</b> on 3+ posts is worth testing.</p>`;
  } catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
  finally { $("#ph-run").disabled = false; }
});

// ------------------------------------------------------------ hashtag research
let researched = [];

async function loadResearched() {
  const r = await api("/api/ig/hashtags");
  researched = r.items;
  $("#hr-quota").textContent = `${r.quota_used} of ${r.quota} hashtag lookups used this week`;
  if (r.blocked && !$("#hr-msg").textContent) { $("#hr-msg").className = "msg error"; $("#hr-msg").textContent = r.blocked; }
  renderResearched();
}

function yourMedianLikes() {
  return median(media.filter((m) => m.media_product_type === "REELS").map((m) => m.like_count));
}

function meaning(h) {
  const mine = yourMedianLikes();
  const bits = [];
  if (h.posts_per_hour >= 60) bits.push("very busy: a new post is buried within minutes");
  else if (h.posts_per_hour >= 10) bits.push("busy: new posts slide down within the hour");
  else bits.push("quiet: new posts stay visible for hours");
  const top = h.top.median_likes;
  if (top != null && mine) {
    bits.push(top > mine * 20 ? `top posts have ~${Math.round(top / mine)}× your likes, so you won't reach the top`
      : top > mine * 3 ? `top posts have ~${Math.round(top / mine)}× your likes: a stretch`
      : "top posts are within reach of your usual likes");
  }
  return bits.join("; ");
}

function renderResearched() {
  $("#hr-table tbody").innerHTML = researched.map((h) => `<tr>
    <td><a href="https://www.instagram.com/explore/tags/${encodeURIComponent(h.tag)}/" target="_blank" rel="noopener">#${esc(h.tag)}</a></td>
    <td class="num">${n(h.posts_per_hour)}</td><td class="num">${n(h.top.median_likes)}</td>
    <td class="num">${h.top.video_share == null ? "—" : h.top.video_share + "%"}</td>
    <td class="num">${h.top.median_age_days == null ? "—" : h.top.median_age_days + " days"}</td>
    <td class="hint" style="margin:0">${esc(meaning(h))}</td></tr>`).join("")
    || '<tr><td colspan="6" class="hint">No hashtags researched yet.</td></tr>';
}

async function researchTag(tag) {
  const msg = $("#hr-msg");
  msg.className = "msg"; msg.textContent = `Looking up ${tag}…`;
  try {
    await api("/api/ig/hashtags", json({ tag }));
    msg.textContent = "";
    await loadResearched();
    $("#hr-card").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) { msg.className = "msg error"; msg.textContent = e.message; }
}
$("#hr-form").addEventListener("submit", (e) => { e.preventDefault(); researchTag($("#hr-tag").value); $("#hr-tag").value = ""; });
document.addEventListener("click", (e) => { if (e.target.dataset.hrTag) researchTag(e.target.dataset.hrTag); });
