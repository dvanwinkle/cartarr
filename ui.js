"use strict";
const $ = (s) => document.querySelector(s);
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const date = (t) => new Date(t * 1000).toLocaleString();
const icons = {
  Wanted: "M5 3h14v18l-7-5-7 5z",
  Queue: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  History: "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v6l4 2",
  Archives: "M3 4h18v5H3zM5 9v11h14V9M10 13h4",
  Settings: "M3 7h6m4 0h8M3 17h10m4 0h4M9 4h4v6H9zM13 14h4v6h-4z",
};
let state,
  page,
  selected,
  filter = "",
  term = "",
  pending = false;
const waiting = (j) => !j.removed && j.state === "waiting";
const active = (j) => waiting(j) && j.phase !== "search";
const transferring = (j) =>
  waiting(j) && ["submitting", "queued", "tracking"].includes(j.phase);
const done = (j) => !j.removed && ["arrived", "sent"].includes(j.state);
const groups = {
  "All wants": (j) => !j.removed,
  "Needs approval": (j) => waiting(j) && !j.approved,
  "In queue": active,
  Confirmed: done,
};
const button = (title, action, id = "", hash = "", cls = "") =>
  `<button class="${cls}" data-op="${action}" data-id="${id}" data-hash="${esc(hash)}">${title}</button>`;
function navigate(name) {
  page = name;
  filter = term = "";
  selected = null;
  $("dialog").close();
  draw();
}
function archiveView() {
  const cards = state.archives.map(s => `<article class="card pad archive">
    <div class="pair"><h2>${esc(s.id)}</h2><span class="tag ${s.status==="Healthy"?"good":"warn"}">${esc(s.status)}</span></div>
    <p>${s.dryRun || state.config.MODE==="preview" ? "Dry run" : "Live for allowed wants"} · Last complete scan ${s.last ? date(s.last)+" ("+s.seconds+"s)" : "pending"}</p>
    <div class="pair">${Object.entries(s.counts).map(([code,count])=>`<b>${esc(code.toUpperCase())} · ${count}</b>`).join("")}</div>
    ${s.totalIssues ? `<details><summary>${s.totalIssues} issues · first 50</summary>${s.issues.map(([name,why])=>`<p><code>${esc(name)}</code> · ${esc(why)}</p>`).join("")}</details>` : ""}
    ${s.status.startsWith("Large drop") ? button("Accept smaller inventory","acceptDrop","",s.id):""}
  </article>`).join("");
  $("#content").innerHTML = cards ? `<div class="pair">${button("Rescan","rescan","","","primary")} ${button("Force refresh","forceScan")} <button id="cancelScan">Cancel scan</button></div>${cards}<p>Open a waiting title in Wanted to review ranked cartridges.</p>` :
    '<div class="card pad"><h2>No local sources</h2><p>Mount your archive read-only and set ARCHIVE_CONFIG to the path of your source configuration. See docs/ARCHIVES.md.</p></div>';
}
function localReview(j) {
  const a=j.local;
  if (!a || !waiting(j) || j.phase!=="search") return "";
  return `<section class="archive"><h2>Local archive · ${esc(a.status)}</h2>
    <p>${esc(a.reason)}</p>
    ${a.choices.map(c=>`<div class="card pad"><b>${esc(c.system.toUpperCase())} · ${esc(c.source)}</b>
      ${a.pick?.fingerprint===c.fingerprint ? '<span class="tag good">Selected</span>' : ""}
      <p><code>${esc(c.path)}</code></p><p>${esc(c.reason)}</p>
      ${c.issue ? "" : `<div class="pair">${button("Choose once","choose","",c.fingerprint)}${button("Remember","remember","",c.fingerprint)}</div>`}
      </div>`).join("")}
    <div class="pair">${a.selection!=null ? button("Clear decision","forget") : ""}${button("Skip request","skip")}</div></section>`;
}
function draw() {
  $("nav").innerHTML = Object.entries(icons)
    .map(
      ([key, path]) =>
        `<button data-page="${key}" class="${key === page ? "active" : ""}"><svg viewBox="0 0 24 24"><path d="${path}"/></svg>${key}</button>`,
    )
    .join("");
  $("h1").textContent = page;
  $("#mode").textContent = "●  " + state.config.MODE + " mode";
  $("#status").textContent = state.busy
    ? "Working…"
    : state.status +
      (state.last
        ? " · " + new Date(state.last * 1000).toLocaleTimeString()
        : "");
  $("#sync").hidden = page === "Settings";
  if (page === "Archives") return archiveView();
  if (page === "Settings") {
    settings();
    return;
  }
  $("#content").innerHTML =
    (page === "Wanted"
      ? `<div class="stats">${Object.entries(groups)
          .map(
            ([name, fn]) =>
              `<button data-filter="${name}" class="${(filter || "All wants") === name ? "selected" : ""}">${name}<strong>${state.jobs.filter(fn).length}</strong></button>`,
          )
          .join("")}</div>`
      : "") +
    `<div class="card"><div class="bar"><h2>${page === "History" ? "Recent activity" : page === "Queue" ? "Download queue" : "RetroHarbor wants"}</h2><input id="filter" type="search" aria-label="Filter records" placeholder="Filter records…" value="${esc(term)}"></div><div id="rows"></div></div>`;
  $("#filter").oninput = (e) => {
    term = e.target.value;
    rows();
  };
  rows();
}
function rows() {
  const match = (s) => s.toLowerCase().includes(term.toLowerCase());
  const list =
    page === "History"
      ? state.events.map(([t, id, n]) => {
          const name = state.jobs.find((j) => j.id === id)?.name || "";
          return match(name + id + n)
            ? `<div class="row"><div><b>${esc(name)}</b> · #${id}<br><small>${date(t)}</small></div><div>${esc(n)}</div></div>`
            : "";
        })
      : state.jobs
          .filter(page === "Queue" ? active : groups[filter || "All wants"])
          .filter((j) =>
            match(
              j.name + j.id + j.systems.join(" ") + j.note + j.phase + j.state,
            ),
          )
          .map(
            (j) =>
              `<div class="row"><div class="title"><span class="mark">${esc(j.name.slice(0, 2).toUpperCase())}</span><div><b>${esc(j.name)}</b><div class="sub">#${j.id} · ${esc(j.systems.join(", "))}</div></div></div>
 <div class="state"><span class="tag ${done(j) ? "good" : j.paused || j.failures ? "warn" : ""}">${esc(done(j) ? j.state : j.paused ? "Paused" : j.phase === "search" ? (j.approved ? "Approved" : "Review") : j.phase)}</span><div class="sub">${esc(j.note)}</div>${active(j) && j.progress != null ? `<progress max="1" value="${Number(j.progress)}"></progress>` : ""}</div>
 ${button(waiting(j) && j.phase === "search" ? j.local ? "Review archive" : "Releases (" + (j.matches || []).length + ")" : "Details", "open", j.id)}</div>`,
          );
  $("#rows").innerHTML =
    list.join("") ||
    `<div class="empty"><h2>${term || filter ? "No matching records" : page === "Queue" ? "Queue is clear" : page === "History" ? "No activity yet" : "No wants yet"}</h2>${page === "Wanted" && !term ? "Add a want in RetroHarbor, then sync here." : ""}</div>`;
}
function bindCartridge(form, job) {
  const system = form.elements.system;
  const area = form.querySelector(".cartridge");
  const manual = '<label>Cartridge SHA-256<input required name="sha256" pattern="[0-9a-fA-F]{64}"></label>';
  function render() {
    area.innerHTML = "";
    if (!system.value) return;
    const rows = job.datMatches?.[system.value] || [];
    if (!rows.length) {
      area.innerHTML = '<p>No matching DAT checksum. Enter the developer’s SHA-256 for the uncompressed cartridge.</p>' + manual;
      return;
    }
    area.innerHTML = `<label>Cartridge from local DAT<select name="dat" required>
      ${rows.length > 1 ? '<option value="">Choose edition</option>' : ""}
      ${rows.map(row => `<option value="${esc(row.sha256)}">${esc(row.name)}${rows.filter(r => r.name === row.name).length > 1 ? " · " + esc(row.sha256.slice(0, 10)) : ""}</option>`).join("")}
      </select></label><p>Cartarr will verify the cartridge automatically.</p>
      <label><input type="checkbox"> Enter a different checksum manually</label><div></div>`;
    const toggle = area.querySelector("input");
    toggle.onchange = () => {
      form.elements.dat.disabled = toggle.checked;
      area.lastElementChild.innerHTML = toggle.checked ? manual : "";
    };
  }
  system.onchange = render;
  render();
}
function review() {
  const j = state.jobs.find((x) => x.id === selected);
  if (!j) return;
  const can = waiting(j) && j.phase === "search";
  const blocked = j.blocked || [];
  const systems = [...new Set(j.systems.filter(s => state.formats.includes(s)))];
  const choices = systems.map(s => `<option>${esc(s)}</option>`).join("");
  const reason = j.systems.length
    ? `Cartarr cannot import this system yet (${esc(j.systems.join(", "))}).`
    : "RetroHarbor did not specify a system. Choose one in RetroHarbor, then sync Cartarr.";
  $("#review").innerHTML =
    `<div class="bar"><h2>${esc(j.name)} · #${j.id}</h2>${button("Close", "close")}</div>
 <div class="pad"><b>${esc(j.note)}</b><p>${esc(j.detail)} ${esc(j.incident)}</p>${esc(j.filename)}
 ${waiting(j) ? `<div class="pair">${button(j.paused ? "Resume" : "Pause", j.paused ? "resume" : "pause")}${button("Recheck", "recheck")}</div>` : ""}
 ${transferring(j) ? `<p>Stop tracking this download and start over${state.archives.length ? " with the local archive" : ""}. The release is blocked so it is not picked again. Anything already in RDTClient stays there.</p>${button("Cancel transfer and retry", "cancelTransfer")}` : ""}
 ${j.retryLocal && waiting(j) ? button("Reset failed extraction and pause","retryLocal") : ""}
 ${localReview(j)}
 ${j.approved ? `<div class="hint">Approved · ${esc(j.approved.system)}<br><code>${esc(j.approved.btih)}</code><br>${can ? button("Revoke", "revoke") : ""}</div>` : ""}
 ${
   can && (!state.localOnly || j.local?.fallback)
     ? `<form id="search" class="pair"><input name="query" aria-label="Release query" maxlength="150" value="${esc(j.query || j.name)}"><button class="primary">Search</button></form>
 <p>Only approve developer-authorized homebrew. Verify the torrent hash and choose the matching cartridge edition. A DAT match does not grant permission.</p>
 ${blocked.map((h) => `<div class="pair"><code>${esc(h)}</code>${button("Unblock", "unblock", "", h)}</div>`).join("")}
 ${
   (j.matches || [])
     .filter((m) => !blocked.includes(m.hash))
     .map(
       (
         m,
       ) => `<div class="card pad"><b>${esc(m.title)}</b> · Indexer ${esc(m.indexer)}<br><code>${esc(m.hash)}</code><div class="pair">${button("Block", "block", "", m.hash)}</div>
 ${systems.length ? `<details><summary>Approve this release</summary><form class="approval" data-hash="${esc(m.hash)}"><label>System<select required name="system">${systems.length > 1 ? '<option value="">Select system</option>' : ""}${choices}</select></label><div class="cartridge"></div><label><input required type="checkbox" name="authorized"> I have permission to download this release.</label><button class="primary">Approve for automatic matching</button></form></details>` : `<p class="hint">${reason}</p>`}</div>`,
     )
     .join("") || "<p>No eligible candidates cached.</p>"
 }`
     : ""
 }</div>`;
  document.querySelectorAll("#review .approval").forEach(form => bindCartridge(form, j));
  if (!$("dialog").open) $("dialog").showModal();
}
function settings() {
  const field = (key, label, placeholder = "", type = "text") =>
    `<label>${label}<input name="${key}" ${state.managed.includes(key) ? "disabled" : ""} type="${type}" autocomplete="${type === "password" ? "new-password" : "off"}" placeholder="${state.managed.includes(key) ? "Mounted secret" : state.stored.includes(key) ? "Saved · leave blank to retain" : placeholder}" value="${esc(state.config[key])}"></label>`;
  const panel = (title, desc, fields) =>
    `<div class="card pad"><h2>${title}</h2><p>${desc}</p><div class="grid">${fields}</div></div>`;
  $("#content").innerHTML =
    `${state.config.MODE !== "preview" ? button("Switch to preview now", "preview") : ""}<form id="settings"><div class="hint">${state.live ? "Live delivery is available. Saving a live mode starts automatic matching." : "Preview only. Local scans never deliver files. External searches share titles with configured indexers."}</div>
 ${panel("RetroHarbor", "Use the web origin without /api/v1. A read token works in preview. " + state.datFiles + " local DAT files contain supported cartridge checksums.", field("RH_URL", "HTTPS origin", "https://games.example.org", "url") + field("RH_TOKEN", "API token", "", "password"))}
 ${panel("Prowlarr", "Optional. Local fallback also requires explicit host configuration.", field("PROWLARR_URL", "Server URL", "http://prowlarr:9696", "url") + field("PROWLARR_KEY", "API key", "", "password") + field("INDEXER_IDS", "Allowed indexer IDs", "1,2"))}
 ${panel("RDTClient", "Optional in preview. Use a dedicated completed directory and the cartarr category.", field("RDT_URL", "Server URL", "http://rdtclient:6500", "url") + field("REMOTE_ROOT", "Remote download root") + field("RDT_USER", "Username") + field("RDT_PASSWORD", "Password", "", "password"))}
 ${panel("Automation", "Intervals are in seconds. Live modes require ENABLE_LIVE=true on the host.", field("POLL_SECONDS", "Sync interval", "", "number") + field("SEARCH_SECONDS", "Search interval per title", "", "number") + `<label>Delivery mode<select name="MODE">${(state.live ? (state.folderOnly ? ["preview","folder"] : ["preview", "folder", "upload"]) : ["preview"]).map((m) => `<option ${state.config.MODE === m ? "selected" : ""}>${m}</option>`).join("")}</select></label>`)}
 <div class="pair"><button value="test">Test connections</button><button class="primary" value="save">Save & sync</button></div></form>`;
}
async function refresh(force = false) {
  const r = await fetch("/state");
  if (!r.ok) throw Error("Sign in again to continue.");
  state = await r.json();
  if (!page) navigate(state.config.RH_URL ? "Wanted" : "Settings");
  else if (
    force ||
    (page !== "Settings" &&
      !$("dialog").open &&
      document.activeElement !== $("#filter"))
  )
    draw();
  if (force && $("dialog").open) review();
}
async function send(data) {
  if (pending) return;
  pending = true;
  const notice = $("#notice");
  const show = (msg) => {
    notice.textContent = msg;
    ($("dialog").open ? $("dialog") : $("main")).insertBefore(
      notice,
      $("dialog").open ? $("#review") : $("#content"),
    );
    notice.scrollIntoView({ block: "nearest" });
  };
  show("Working…");
  try {
    const r = await fetch("/action", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Cartarr": "1" },
      body: JSON.stringify(data),
    });
    if (!r.ok)
      throw Error(
        r.status === 409
          ? "Worker is busy. Try again after sync."
          : "Request rejected.",
      );
    const { previous } = await r.json();
    do {
      await new Promise((resolve) => setTimeout(resolve, 400));
      await refresh(false);
    } while (state.completed <= previous);
    if (data.action === "preview") draw();
    else if (data.action === "save" && state.result === "Settings saved")
      navigate("Wanted");
    else if (page !== "Settings") await refresh(true);
    show(state.result);
  } catch (e) {
    show(e.message);
  } finally {
    pending = false;
  }
}
$("dialog").onclose = () => {
  const notice = $("#notice");
  notice.textContent = "";
  $("main").insertBefore(notice, $("#content"));
};
document.onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const { op, id, hash, filter: f, page: p } = b.dataset;
  if (b.id==="cancelScan") {
    fetch("/action",{method:"POST",headers:{"Content-Type":"application/json","X-Cartarr":"1"},body:JSON.stringify({action:"cancelScan"})}).then(()=>$("#notice").textContent="Cancellation requested");
    return;
  }
  if (op==="acceptDrop" && !confirm("Replace the saved inventory with the smaller scan after checking the mount?")) return;
  if (op==="cancelTransfer" && !confirm(state.config.MODE==="preview" ? "Cancel this transfer and start over?" : "Cancel this transfer and start over? A matching local cartridge can be imported immediately.")) return;
  if (["choose","remember","forget"].includes(op) && state.config.MODE!=="preview" && !confirm("Changing this decision can immediately import an allowed cartridge. Continue?")) return;
  if (p) navigate(p);
  else if (f) {
    filter = f;
    draw();
  } else if (op === "open") {
    selected = Number(id);
    review();
  } else if (op === "close") $("dialog").close();
  else if (op) send({ action: op, id: selected, hash });
  else if (b.id === "sync") send({ action: "sync" });
};
document.onsubmit = (e) => {
  e.preventDefault();
  const form = e.target,
    values = Object.fromEntries(new FormData(form));
  if (form.id === "settings") {
    const action = e.submitter.value;
    if (
      action === "save" &&
      values.MODE !== "preview" &&
      !confirm(
        "Enable automatic submissions and delivery of approved releases?",
      )
    )
      return;
    send({ action, config: values });
  } else if (form.id === "search")
    send({ action: "search", id: selected, ...values });
  else
    send({
      action: "approve",
      id: selected,
      hash: form.dataset.hash,
      ...values,
      authorized: values.authorized === "on",
    });
};
refresh().catch((e) => ($("#notice").textContent = e.message));
setInterval(() => {
  if (!pending)
    refresh().catch(() => ($("#status").textContent = "Disconnected"));
}, 15000);
