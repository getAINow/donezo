// Session Orchestrator dashboard — lightweight, no framework.
// Fetches state from the Control API, refreshes on SSE events.

const $ = (id) => document.getElementById(id);

// Cùng một file index.html chạy hai vai:
//   SHELL  (/)            — header, tab workspace, panel. Không có canvas.
//   PANE   (/?pane=1&ws=) — một workspace trong iframe: canvas + inspector + history.
// Nhờ vậy 2 workspace mở song song mà KHÔNG phải bóc mọi state toàn cục của canvas
// (cvTerms, selSid, currentWS…) thành object per-pane: mỗi pane là một document
// riêng nên các biến đó vốn đã tách sẵn.
//   MINI   (/?mini=1[&agent=]) — a status row and one agent's terminal, for a small window kept on top.
const PANE = new URLSearchParams(location.search).has("pane");
const MINI = !PANE && new URLSearchParams(location.search).has("mini");

// The agent last picked in the dashboard, shared with the mini view through the `storage` event.
const LAST_AGENT = "orch-last-agent";
function noteAgent(sid) { try { localStorage.setItem(LAST_AGENT, sid); } catch { /* private mode */ } }
const STATUS_BADGE = { running: "b-blue", paused: "b-amber", stopped: "b-red" };

// <svg class="ic"><use href="#i-play"/></svg> — sprite nằm cuối index.html.
const ic = (name, cls) => `<svg class="ic ${cls || ""}"><use href="#i-${name}"/></svg>`;

// ── Theme ───────────────────────────────────────────────────────────────────
// 'auto' bám prefers-color-scheme; light/dark ghim cứng. Giá trị ghi ra
// documentElement.dataset.theme — CSS chỉ cần một khối [data-theme="dark"].
const THEMES = ["auto", "light", "dark"];
function themePref() {
  try { return localStorage.getItem("orch-theme") || "auto"; } catch { return "auto"; }
}
function applyTheme(pref) {
  const dark = pref === "dark"
    || (pref === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  const btn = $("theme-btn");
  if (btn) btn.title = `Theme: ${pref} — click to change`;
  for (const b of document.querySelectorAll("[data-theme-pref]")) {
    b.classList.toggle("active", b.dataset.themePref === pref);
    b.setAttribute("aria-checked", b.dataset.themePref === pref);
  }
  // Pane đọc localStorage lúc boot, nhưng đang chạy thì không biết shell vừa đổi → báo xuống.
  for (const f of document.querySelectorAll("iframe.pane"))
    try { f.contentWindow.postMessage({ t: "theme", pref }, location.origin); } catch { /* chưa load */ }
}
function setTheme(pref) {
  try { localStorage.setItem("orch-theme", pref); } catch { /* private mode */ }
  applyTheme(pref);
}
function cycleTheme() { setTheme(THEMES[(THEMES.indexOf(themePref()) + 1) % THEMES.length]); }
window.cycleTheme = cycleTheme; window.setTheme = setTheme;

// Thu sidebar thành rail icon ở mọi bề rộng; class đã đặt từ localStorage ở script đầu index.html.
function syncSidebarToggle() {
  const collapsed = document.documentElement.classList.contains("sb-collapsed"), b = $("sb-toggle");
  const label = collapsed ? "Expand sidebar" : "Collapse sidebar";
  b.title = label; b.setAttribute("aria-label", label); b.setAttribute("aria-expanded", !collapsed);
}
function toggleSidebar() {
  const collapsed = document.documentElement.classList.toggle("sb-collapsed");
  try { localStorage.setItem("orch-sb-collapsed", collapsed ? "1" : "0"); } catch { /* private mode */ }
  syncSidebarToggle();
}
window.toggleSidebar = toggleSidebar;
syncSidebarToggle();

// Cột phải của tab Agents thu thành rail chấm trạng thái; class đặt từ localStorage ở script đầu index.html.
// Terminal đang hiện tự fit lại qua ResizeObserver (scheduleFit), không cần gọi gì thêm.
function syncSideToggle() {
  const collapsed = document.documentElement.classList.contains("side-collapsed"), b = $("side-toggle");
  const label = collapsed ? "Expand the window list" : "Collapse the window list";
  b.title = label; b.setAttribute("aria-label", label); b.setAttribute("aria-expanded", !collapsed);
}
function toggleSide() {
  const collapsed = document.documentElement.classList.toggle("side-collapsed");
  try { localStorage.setItem("orch-side-collapsed", collapsed ? "1" : "0"); } catch { /* private mode */ }
  syncSideToggle();
}
window.toggleSide = toggleSide;
syncSideToggle();

// ≤1000px cột phải là lớp phủ: nút Windows mở; Esc, bấm ra ngoài hoặc chọn một agent thì đóng.
function sideOpen(on) {
  $("ag-side").classList.toggle("open", on);
  $("ag-side-btn").setAttribute("aria-expanded", on);
}
window.sideOpen = sideOpen;
$("ag-side-btn").addEventListener("click", () => {
  sideOpen(!$("ag-side").classList.contains("open"));
  $("win-list").querySelector(".win-row.on")?.focus();
});
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest("#ag-side, #ag-side-btn, .drawer, .drawer-overlay, .modal-overlay")) sideOpen(false);
});
$("ag-side").addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !$("ag-side").classList.contains("open")) return;
  sideOpen(false);
  $("ag-side-btn").focus();
});

// Signal map gập/mở tại chỗ; class đặt từ localStorage ở script đầu index.html nên tải trang không chạy hoạt ảnh.
function smToggle() {
  const open = document.documentElement.classList.toggle("map-open");
  try { localStorage.setItem("orch-map-open", open ? "1" : "0"); } catch { /* private mode */ }
  $("sm-toggle").setAttribute("aria-expanded", open);
}
window.smToggle = smToggle;
$("sm-toggle").setAttribute("aria-expanded", document.documentElement.classList.contains("map-open"));

const SIGNAL_BADGE = { pending: "b-gray", approved: "b-blue", processing: "b-blue",
                       done: "b-green", failed: "b-red", denied: "b-red", blocked: "b-amber" };
const RUN_BADGE = { ok: "b-green", error: "b-red", running: "b-blue" };

const EV_ICON = { system: "⚙️", thinking: "🧠", text: "💬", tool_use: "🔧",
                  tool_result: "📄", result: "✅", error: "⚠️" };

// Effort: 1 thang chung, trần khác nhau theo engine/model. PHẢI khớp EFFORT_LADDER /
// CLAUDE_MAX_EFFORT / AGY_MAX_EFFORT bên service — lệch thì
// UI mời chọn mức mà service sẽ lặng lẽ hạ xuống.
const EFFORT_LADDER = ["low", "medium", "high", "xhigh", "max", "ultra"];
const CLAUDE_MAX_EFFORT = "max";
// `agy --help`: effort chỉ có low|medium|high, một trần chung cho mọi model của nó.
const AGY_MAX_EFFORT = "high";

// Mức cao nhất model này nhận (claude theo CLI, agy theo đuôi tên model).
function effortCeiling(model) {
  const eng = engineOfModel(model);
  if (eng === "claude") return CLAUDE_MAX_EFFORT;
  // Model của agy mang sẵn mức nghĩ ở đuôi ('…-flash-low') và service BỎ --effort khi thấy đuôi
  // đó — nên trần chính là đuôi, đừng mời chọn mức mà model đã quyết thay.
  if (eng === "agy") {
    const slug = (model || "").split(":")[1] || "";
    return EFFORT_LADDER.find((e) => slug.endsWith("-" + e)) || AGY_MAX_EFFORT;
  }
  return CLAUDE_MAX_EFFORT;     // card Codex cũ: engine đã bỏ, không chạy được — mức nào cũng vậy
}

// Các mức chọn được cho model này ("" = theo mặc định orchestrator).
function effortOptsFor(model) {
  return ["", ...EFFORT_LADDER.slice(0, EFFORT_LADDER.indexOf(effortCeiling(model)) + 1)];
}
let DAILY_STEP = 10;  // số run cộng thêm mỗi lần bấm Allow; đồng bộ từ /health lúc load.
let DEFAULT_EFFORT = "high";  // nhãn cho option "" ở picker effort; đồng bộ từ /health lúc load.
let PAIR_CAP = 4;        // trần ping-pong mỗi cặp agent; đồng bộ từ /health.
let PAIR_WINDOW_MIN = 60;  // cửa sổ đếm, phút; đồng bộ từ /health.

let openRunId = null;   // run đang mở trong drawer (null = đóng)
let drSeq = 0;          // tăng mỗi lần drawer đổi nội dung: câu trả lời về muộn không ghi đè cái mới
let drSt = null, drSc = "", drShow = false, drHtml = "";   // việc của đội đang mở trong drawer (teamDetails)
let currentWS = "";     // workspace đang lọc ("" = tất cả, admin view)
let WORKSPACES = [];    // cache danh sách workspace (đồng bộ mỗi refreshAll)
let GROUPS = [];        // cache danh sách group (shell; pane không dùng)
let CURGROUP = "";      // group đang mở ở màn Home ("" = đang xem danh sách group)

const PAGE = 10;        // số record mỗi lần "+"; hiển thị mới nhất trước
let sigShown = PAGE;    // signal queue: số record đang hiển thị (tăng dần khi bấm +)
let runsShown = PAGE;   // audit log: số record đang hiển thị
let sigHasMore = false, runsHasMore = false;  // còn record cũ hơn để bấm + không

// "Show older" ở tab Activity → nạp thêm PAGE record cũ của nguồn nào còn (load-more, nối tiếp).
function showMore(which) {
  if (which === "activity") {
    if (sigHasMore) sigShown += PAGE;
    if (runsHasMore) runsShown += PAGE;
  }
  refreshAll();
}
window.showMore = showMore;

function badge(text, cls, tip) {
  // tip (tùy chọn): lý do hiển thị khi hover (vd lý do signal bị blocked/failed).
  const t = tip ? ` has-tip" title="${esc(tip)}` : "";
  return `<span class="badge ${cls || "b-gray"}${t}">${text}</span>`;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

// "1 terminal", "2 terminals"
const pl = (x, w) => `${x} ${w}${x === 1 ? "" : "s"}`;

function shortTime(iso) {
  if (!iso) return "";
  return String(iso).slice(11, 19);
}

// Ngày + giờ (YYYY-MM-DD HH:MM:SS) — dùng ở compact drawer, nơi cần biết compact xảy ra hôm nào.
function shortDateTime(iso) {
  if (!iso) return "";
  const s = String(iso);
  return (s.slice(0, 10) + " " + s.slice(11, 19)).trim();
}

async function api(path, method = "GET", body) {
  const opt = { method, headers: {} };
  if (body) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  return r.ok ? r.json().catch(() => ({})) : Promise.reject(await r.text());
}

async function act(path, method = "POST") {
  try { await api(path, method); await refreshAll(); }
  catch (e) { console.error(e); }
}
window.act = act;

// Xem compact context MỚI NHẤT của 1 session (metadata + full summary) trong drawer.
async function viewCompact(id, name) {
  openRunId = null;  // rời chế độ xem run-transcript để live-event không chèn nhầm vào đây
  $("dr-title").textContent = `Compact context · ${name}`;
  $("dr-badge").innerHTML = "";
  $("dr-body").innerHTML = `<div class="empty">Reading transcript…</div>`;
  $("drawer").classList.add("open");
  $("drawer-overlay").classList.add("open");
  try {
    const c = await api(`/api/sessions/${id}/compact`);
    // SKILL của role (playbook nhồi mỗi signal) — luôn hiện, không phụ thuộc đã compact hay chưa.
    const skill = c.skill
      ? `<div class="ev text"><div class="k">🧩 SKILL (${c.skill.length.toLocaleString()} chars)</div>
          <div class="s">${esc(c.skill)}</div></div>`
      : `<div class="ev system"><div class="k">🧩 SKILL</div><div class="s">This session has no SKILL yet.</div></div>`;
    if (!c.found) {
      $("dr-badge").innerHTML = badge("never compacted", "b-gray");
      $("dr-body").innerHTML = skill +
        `<div class="empty">${esc(c.reason || "This session has never been compacted.")}</div>`;
      $("dr-body").scrollTop = 0;
      return;
    }
    const b = c.boundary || {};
    $("dr-badge").innerHTML = badge(b.trigger || "compact", b.trigger === "auto" ? "b-amber" : "b-blue");
    const meta = `<div class="ev system">
      <div class="k">⚙️ metadata</div>
      <div class="s">Last compact: <b>${esc(shortDateTime(b.timestamp) || "?")}</b> · trigger <b>${esc(b.trigger || "?")}</b>
        · pre-tokens <b>${b.pre_tokens != null ? b.pre_tokens.toLocaleString() : "?"}</b>
        · ${c.compact_count} compacts total
        · transcript updated ${esc(shortDateTime(c.mtime))}</div></div>`;
    const summary = `<div class="ev text"><div class="k">📄 summary (${c.summary.length.toLocaleString()} chars)</div>
      <div class="s">${esc(c.summary)}</div></div>`;
    $("dr-body").innerHTML = skill + meta + summary;
    $("dr-body").scrollTop = 0;
  } catch (e) {
    $("dr-body").innerHTML = `<div class="empty" style="color:var(--red)">Could not read compact state: ${esc(e)}</div>`;
  }
}
window.viewCompact = viewCompact;

// Xóa 1 signal đã kết thúc + audit log (runs/run_events) của nó. Có confirm vì phá hủy.
async function deleteSignal(id) {
  if (!confirm(`Delete signal #${id} and its entire audit log? This cannot be undone.`)) return;
  try {
    const r = await api(`/api/signals/${id}`, "DELETE");
    console.log("deleted signal", r);
    if (openRunId != null) closeDrawer();  // drawer có thể đang xem run vừa bị xóa
    await refreshAll();
  } catch (e) { console.error(e); alert("Could not delete signal: " + e); }
}
window.deleteSignal = deleteSignal;

// Đổi model 1 session ngay trên bảng (áp dụng cho các lượt sau).
// Chuyển agent sang workspace khác — để nó signal được với nhóm bên đó (routing resolve theo
// role + workspace). cwd không đổi, file của agent nằm nguyên chỗ cũ.
async function moveWorkspace(id, name, wid, label) {
  if (!wid) return;
  if (!confirm(`Move '${name}' to workspace '${label}'?\n\n`
             + `Its folder and files stay where they are. Past signals and runs stay in the old `
             + `workspace, so its history there does not follow it.`)) { renderInspector(); return; }
  let body = { workspace_id: wid };
  for (;;) {
    try {
      await api(`/api/sessions/${id}/workspace`, "POST", body);
      // Vị trí card cũ chỉ còn là rác trong store của workspace cũ — canvas bên kia không còn card này.
      try {
        const k = "orch-canvas." + currentWS, st = JSON.parse(localStorage.getItem(k)) || {};
        delete st[name]; delete st[body.name || name];
        localStorage.setItem(k, JSON.stringify(st));
      } catch { /* private mode */ }
      await refreshAll();
      return;
    } catch (e) {
      // Trùng tên vai bên đó: hai vai cùng tên trong một workspace là signal đi lúc bản này lúc
      // bản kia, im lặng. Backend chặn — hỏi tên mới rồi chuyển kèm đổi tên trong một nhịp.
      const msg = String(e);
      if (!msg.includes("already has a session named")) {
        alert("Could not move: " + msg); renderInspector(); return;
      }
      const alt = prompt(`Workspace '${label}' already has a role named '${body.name || name}'.\n`
                       + `New name for this agent there:`, (body.name || name) + "-2");
      if (!alt || !alt.trim()) { renderInspector(); return; }
      body = { ...body, name: alt.trim() };
    }
  }
}
window.moveWorkspace = moveWorkspace;

// Ô model của inspector. <select> chứ KHÔNG <input list>: datalist lọc option theo chữ đang có
// trong ô, nên card đang để 'agy' thì bấm mũi tên ra danh sách rỗng — muốn thấy gì phải xoá trắng
// ô, mà xoá trắng rồi rời ô là onchange bắn model rỗng và card lặng lẽ nhảy về claude.
// Nguồn là MODEL_TABS, chung với form spawn, để không phải sửa hai nơi khi thêm model.
function modelSel(s, id) {
  const cur = s.model || "";
  const known = MODEL_TABS.some((t) => t.models.some((m) => m.id === cur));
  return `<select onchange="pickModel('${id}', this)">
    <option value=""${cur ? "" : " selected"}>auto — claude CLI picks the model</option>
    ${cur && !known ? `<option value="${esc(cur)}" selected>${esc(LEGACY_MODELS[cur] || cur)} — ${LEGACY_MODELS[cur] ? "older" : "custom"}</option>` : ""}
    ${MODEL_TABS.map((t) => `<optgroup label="${esc(t.label)} · ${esc(t.engine)}">${
      t.models.map((m) => `<option value="${esc(m.id)}"${m.id === cur ? " selected" : ""}
        title="${esc(m.desc)}">${esc(m.name)}</option>`).join("")
    }</optgroup>`).join("")}
    <option value="__other__">Other model id…</option>
  </select>`;
}

// "Other…" = id không có trong danh sách (vd model litellm). Huỷ prompt thì vẽ lại inspector để ô
// quay về giá trị cũ, không mắc kẹt ở dòng "Other".
async function pickModel(id, el) {
  const sid = decodeURIComponent(id);
  if (el.value !== "__other__") return setModel(id, el.value);
  const s = (cvLast.sessions || []).find((x) => x.id === sid);
  const m = prompt("Model id (empty = let the claude CLI pick):", (s && s.model) || "");
  if (m === null) return renderInspector();
  await setModel(id, m.trim());
}
window.pickModel = pickModel;

async function setModel(id, model) {
  try { await api(`/api/sessions/${id}/model`, "POST", { model }); await refreshAll(); }
  catch (e) { console.error(e); alert("Could not change model: " + e); }
}
window.setModel = setModel;

// Đổi reasoning effort 1 session ngay trên bảng (áp dụng cho các lượt sau).
async function setEffort(id, effort) {
  try { await api(`/api/sessions/${id}/effort`, "POST", { effort }); await refreshAll(); }
  catch (e) { console.error(e); alert("Could not change effort: " + e); }
}
window.setEffort = setEffort;

// Nới hạn mức run/ngày cho 1 session (Allow +N). Backend tự đưa các signal đang blocked
// của session này về pending để chạy tiếp trong hạn mức mới.
async function allowMore(id, name) {
  try {
    const r = await api(`/api/sessions/${id}/allow`, "POST", {});
    const n = (r.requeued || []).length;
    console.log(`allow ${name}: daily limit = ${r.daily_limit}, re-queued ${n} signal(s)`);
    await refreshAll();
  } catch (e) { console.error(e); alert("Allow failed: " + e); }
}
window.allowMore = allowMore;

// ── Groups + workspaces (multi-tenant) ──────────────────────────────────────
// Màn Home có HAI tầng dùng CHUNG một grid: chưa chọn group thì grid là danh sách group, chọn
// rồi thì grid là workspace của group đó. Group chỉ là ngăn kéo — nó không đụng vào routing
// signal hay cô lập file, nên không có gì bên dưới phải biết nó tồn tại.

// Tạo group mới (ngăn kéo rỗng) rồi vào luôn để bỏ workspace vào.
async function newGroup() {
  const name = prompt("New group name (e.g. work, hobby):", "");
  if (name === null || !name.trim()) return;
  try {
    const g = await api("/api/groups", "POST", { name: name.trim() });
    await refreshAll();
    openGroup(g.id);
  } catch (e) { console.error(e); alert("Could not create group: " + e); }
}
window.newGroup = newGroup;

async function renameGroup(gid, cur) {
  const name = prompt("Rename group:", cur);
  if (name === null || !name.trim() || name.trim() === cur) return;
  try { await api(`/api/groups/${encodeURIComponent(gid)}`, "POST", { name: name.trim() }); }
  catch (e) { alert("Could not rename that group: " + (e.message || e)); return; }
  await refreshAll();
}
window.renameGroup = renameGroup;

// Xoá group = xoá cái NHÃN. Workspace bên trong về group mặc định, không mất gì — nói rõ điều
// đó trong lời hỏi, không thì người dùng tưởng mình sắp xoá cả đống agent.
async function deleteGroup(gid, name, n) {
  if (!confirm(`Delete group '${name}'?\n\n`
      + (n ? `Its ${n} workspace${n > 1 ? "s move" : " moves"} back to the default group. ` : "")
      + `No workspace, agent or folder is deleted.`)) return;
  try { await api(`/api/groups/${encodeURIComponent(gid)}`, "DELETE"); }
  catch (e) { alert("Could not delete that group: " + (e.message || e)); return; }
  if (CURGROUP === gid) CURGROUP = "";
  await refreshAll();
}
window.deleteGroup = deleteGroup;

// Chuyển workspace sang group khác. Không đụng gì ngoài cái nhãn.
async function moveWsGroup(wid, gid) {
  try { await api(`/api/workspaces/${encodeURIComponent(wid)}/group`, "POST", { group_id: gid }); }
  catch (e) { alert("Could not move that workspace: " + (e.message || e)); homeHtml = {}; }
  await refreshAll();
}
window.moveWsGroup = moveWsGroup;

// "" = quay về danh sách group. Đổi tầng thì phải rời pane, không thì bấm xong không thấy gì đổi.
function openGroup(gid) {
  CURGROUP = gid;
  ACTIVE = -1;
  pageLeave();
  shellSave(); renderHome(); renderShellTabs(); renderPanes();
}
window.openGroup = openGroup;

// Workspace của MỘT group. Chưa chọn group ("") thì rỗng — đang xem danh sách group thì thanh
// tab chỉ còn cái đang mở dở, chứ không phải toàn bộ máy (renderShellTabs cộng phần đó vào).
const wsOfGroup = (gid) => (gid ? WORKSPACES.filter((w) => w.group_id === gid) : []);

// Hỏi tên workspace, hỏi lại tới khi không trùng tên workspace KHÁC (so như server:
// trim + không phân biệt hoa thường). null = bấm Cancel. Server vẫn chặn lần nữa (409).
function askWsName(msg, cur = "", exceptId = "") {
  for (let name = cur; ;) {
    name = prompt(msg, name);
    if (name === null) return null;
    name = name.trim();
    const key = name.toLocaleLowerCase();
    if (!key || !WORKSPACES.some((w) => w.id !== exceptId && w.id !== "default"
        && (w.name || "").trim().toLocaleLowerCase() === key)) return name;
    msg = `A workspace named '${name}' already exists. Pick another name:`;
  }
}

// Tạo workspace mới (orchestrator sinh id + mkdir thư mục). Hỏi tên hiển thị.
async function newWorkspace(gid = CURGROUP) {
  const name = askWsName("New workspace name (display label):");
  if (name === null) return;
  try {
    const w = await api("/api/workspaces", "POST",
      { name, group_id: gid || undefined });
    await refreshAll();               // grid phải có card mới trước khi mở nó thành tab
    selectWorkspace(w.id);
    alert(`Created workspace '${w.name}'\nid: ${w.id}\nfolder: ${w.root_dir}`);
    return w;
  } catch (e) { console.error(e); alert("Could not create workspace: " + e); }
}
window.newWorkspace = newWorkspace;

// Đổi tên chỉ đổi nhãn: id, thư mục và agent bên trong giữ nguyên.
// Chỉ nhận id: tên có dấu ' mà nhét vào onclick='...' là vỡ JS.
async function renameWs(wid) {
  const cur = (WORKSPACES.find((w) => w.id === wid) || {}).name || wid;
  const name = askWsName("Rename workspace:", cur, wid);
  if (!name || name === cur) return;
  try { await api(`/api/workspaces/${encodeURIComponent(wid)}`, "POST", { name }); }
  catch (e) { alert("Could not rename that workspace: " + (e.message || e)); return; }
  await refreshAll();
}
window.renameWs = renameWs;

// Render: grid Home (shell) + dropdown workspace ở form spawn.
function renderWorkspaces(list) {
  WORKSPACES = list;
  if (PANE) { renderWsBanner(); return; }   // pane không có grid/form spawn
  renderHome();
  renderSpawnPickers();   // form spawn: card picker workspace đồng bộ theo list mới
  renderShellTabs();
  renderPanes();
}

// Writes a part of Home only when it changed, so a refresh never closes an open menu or moves the focus.
let homeHtml = {};
function homePaint(id, html) {
  if (homeHtml[id] === html) return;
  homeHtml[id] = html;
  keepOpen($(id), () => { $(id).innerHTML = html; });
}

// Home: chưa chọn group thì MỌI group (tiêu đề → card workspace), chọn rồi thì chỉ group đó.
// Only one group to show: its name is the section heading, no second row repeats it.
function renderHome() {
  const cur = GROUPS.length > 1 && GROUPS.find((g) => g.id === CURGROUP);
  const solo = cur || (GROUPS.length === 1 ? GROUPS[0] : null);
  const fresh = GROUPS.length === 1 && !WORKSPACES.length && !HOME.sessions.length;
  $("home-empty").hidden = !fresh;
  $("home-cols").hidden = fresh;
  homePaint("home-ws", `<div class="sec-head" data-st="home-head">
      ${cur ? `<button class="secondary" onclick="openGroup('')">${ic("back", "sm")} All groups</button>` : ""}
      <h2 class="home-h">${solo ? esc(solo.name) : "Workspaces"}</h2>
      <span class="grp-n">${solo ? wsOfGroup(solo.id).length : WORKSPACES.length}</span>
      <div class="spacer"></div>
      ${cur ? "" : `<button class="secondary" onclick="newGroup()">${ic("plus", "sm")} New group</button>`}
      ${solo ? groupActs(solo) : ""}
    </div>` + (solo ? groupGrid(solo) : GROUPS.map(groupHtml).join("")));
  renderInbox();
  renderWorking();
}

function groupHtml(g) {
  return `<div class="grp-sec">
    <div class="grp-h" data-st="${esc(g.id)}">
      <button class="grp-name" onclick="openGroup('${esc(g.id)}')" title="Show only this group"
        >${esc(g.name)}</button>
      <span class="grp-n">${wsOfGroup(g.id).length}</span>
      <div class="spacer"></div>
      ${groupActs(g)}
    </div>
    ${groupGrid(g)}
  </div>`;
}

const groupGrid = (g) => {
  const list = wsOfGroup(g.id);
  return list.length ? `<div class="ws-grid">${list.map(wsCardHtml).join("")}</div>`
    : `<div class="tb-empty">No workspaces yet</div>`;
};

// Đếm từ WORKSPACES chứ không dùng g.workspaces của server: server đếm MỌI hàng, còn
// /api/workspaces giấu workspace 'default' lúc nó rỗng.
const groupActs = (g) => `<button class="secondary" onclick="newWorkspace('${esc(g.id)}')">${ic("plus", "sm")} New workspace</button>`
  + moreMenu(g.name, `<button data-name="${esc(g.name)}" onclick="renameGroup('${esc(g.id)}',this.dataset.name)">${ic("edit", "sm")} Rename</button>
    ${g.id === "grp_default" ? "" : `<button class="danger" title="Delete the group — its workspaces move back to the default group"
      data-name="${esc(g.name)}" onclick="deleteGroup('${esc(g.id)}',this.dataset.name,${wsOfGroup(g.id).length})">${ic("trash", "sm")} Delete</button>`}`);

// The quiet "more" control: a native <details>, so Tab and Enter work. It sits on a clickable card,
// so its clicks must not reach the card. Clicking elsewhere, an action or Escape closes it.
const moreMenu = (name, items) => `<details class="more" onclick="event.stopPropagation()">
    <summary class="icon-btn" title="More" aria-label="More actions for ${esc(name)}">${ic("more")}</summary>
    <div class="more-pop">${items}</div></details>`;
document.addEventListener("click", (e) => {
  for (const m of document.querySelectorAll(".more[open]"))
    if (!m.contains(e.target) || e.target.closest(".more-pop button")) m.open = false;
}, { capture: true });
document.addEventListener("keydown", (e) => {
  const m = e.key === "Escape" && document.querySelector(".more[open]");
  if (m) { m.open = false; m.querySelector("summary").focus(); }
});

// Số agent đang chạy trong một workspace — card Home và luật thay pane dùng chung một định nghĩa.
const runningIn = (wsId) => HOME.sessions.filter((s) => s.workspace_id === wsId && s.status === "running").length;

// Folder names a person recognises: the workspace's folder and its agents' project folders. The folder
// Donezo makes itself is named after the internal id (ws_…), so that one is only in the tooltip.
const lastDir = (p) => p.split(/[\\/]/).filter(Boolean).pop() || p;
const wsFolders = (w, agents) => [...new Set([w.root_dir, ...agents.map((s) => s.cwd)])]
  .filter((p) => p && !lastDir(p).startsWith("ws_"));

// Card workspace: click = mở thành tab.
function wsCardHtml(w) {
  const open = OPEN.includes(w.id), name = w.name || w.id;
  // Chip = agent người dùng tạo; sub-agent/verifier của đội nằm ở tab Team, chen vào đây là rối.
  const agents = HOME.sessions.filter((s) => s.workspace_id === w.id && !s.team);
  const need = needsYou(HOME.signals);
  // A message waits until it is answered, whatever its day: the chips count it, so the card does too.
  const nNeed = homeRows().filter((r) => r.ws === w.id && (r.sg || isToday(rowTime(r), HOME.now))).length;
  const nRun = runningIn(w.id);
  const st = (w.status !== "active" ? badge(esc(w.status), "b-amber") : "")
    + (nNeed ? `<span class="ws-st need">needs you</span>` : "")
    + (nRun ? `<span class="ws-st run">${nRun} running</span>` : "");
  const chips = agents.map((s) => {
    const cls = need.has(s.id) ? " need" : s.status === "running" ? " run" : "";
    return `<span class="chip${cls}" title="${esc(s.name)} — ${esc(need.has(s.id) ? "needs you" : s.status)}"
      >${esc(s.name)}</span>`;
  }).join("") || `<span class="side-empty">No agents yet</span>`;
  const dirs = wsFolders(w, agents);
  const move = GROUPS.length < 2 ? "" : `<label>Move to <select class="mini"
      onchange="this.closest('details').open = false; moveWsGroup('${esc(w.id)}', this.value)">${
    GROUPS.map((g) => `<option value="${esc(g.id)}"${g.id === w.group_id ? " selected" : ""}
      >${esc(g.name)}</option>`).join("")}</select></label>`;
  return `<div class="ws-card${open ? " open" : ""}" data-st="${esc(w.id)}" onclick="selectWorkspace('${esc(w.id)}')"
      title="${esc(name)}${open ? " — open" : ""}${w.root_dir ? "\n" + esc(w.root_dir) : ""}">
    <div class="ws-top"><b>${esc(name)}</b>
      ${moreMenu(name, `<button onclick="renameWs('${esc(w.id)}')">${ic("edit", "sm")} Rename</button>
      ${move}
      ${w.id === "default" ? "" : `<button class="danger"
        title="Unregister every agent in this workspace, then delete the empty workspace"
        data-name="${esc(name)}" onclick="deleteWs('${esc(w.id)}',this.dataset.name,${w.sessions})">${ic("trash", "sm")} Delete</button>`}`)}</div>
    ${st || agents.length ? `<div class="ws-sts">${st || `<span class="ws-st">idle</span>`}</div>` : ""}
    ${dirs.length ? `<div class="ws-root" title="${esc(dirs.join("\n"))}">${ic("folder", "sm")} ${
      esc([...new Set(dirs.map(lastDir))].join(", "))}</div>` : ""}
    <div class="chips">${chips}</div>
  </div>`;
}

// Dữ liệu Home của MỌI workspace — refreshNow (shell) nạp, renderHome vẽ.
let HOME = { sessions: [], signals: [], subtasks: [], now: "" };

// Một danh sách cho cả hộp Needs you, badge sidebar và chữ "needs you" trên card: ba chỗ đếm
// từ ba nguồn là sớm muộn lệch nhau.
function homeRows() {
  return [
    ...waitingApproval(HOME.signals).map((sg) => ({ ws: sg.workspace_id, sg })),
    ...HOME.subtasks.filter((t) => !t.discarded && t.status === "failed").map((t) => ({ ws: t.workspace_id, t })),
  ];
}

// "Hôm nay" = ngày lịch của SERVER: timestamp là giờ local server không múi, nên so tiền tố ngày với
// 'now' của server, không so với đồng hồ trình duyệt. Server cũ chưa có 'now' → coi mọi hàng là hôm nay.
const isToday = (iso, now) => !now || (iso || "").slice(0, 10) === now.slice(0, 10);
const rowTime = (r) => r.sg ? r.sg.created_at : r.t.ended_at || r.t.updated_at;
let INBOX_OLDER = false;   // giữ khi render lại, mất khi tải lại trang

// Mặc định chỉ hôm nay; cũ hơn nằm sau "Show older".
function homeInbox() { return homeRows().filter((r) => isToday(rowTime(r), HOME.now)); }
function homeOlder() {
  return homeRows().filter((r) => !isToday(rowTime(r), HOME.now))
    .sort((a, b) => (rowTime(b) || "").localeCompare(rowTime(a) || ""));
}

const inboxTitle = (t) => t.kind === "reflect" ? "Reflect failed" : "Sub-agent failed";

const nameOf = (ref) => (HOME.sessions.find((x) => x.id === ref || x.name === ref) || {}).name || ref || "you";

window.toggleOlder = () => { INBOX_OLDER = !INBOX_OLDER; renderInbox(); };

// Rows whose long text the user opened; anything short is always shown in full.
const INBOX_OPEN = new Set();
window.inboxText = (id) => {
  if (!INBOX_OPEN.delete(id)) INBOX_OPEN.add(id);
  renderInbox();
  // The class lands on this one click only, so a refresh does not replay the motion.
  document.querySelector(`.inbox-item[data-st="${CSS.escape(id)}"] .inbox-msg`).classList.add("swap");
};

function inboxRow({ ws, sg, t }) {
  const id = sg ? "sig-" + sg.id : t.id;
  const [lead, text] = sg ? [`${nameOf(sg.from_session)} → ${nameOf(sg.to_session)}:`, sg.message || ""]
    : [(t.title || t.id) + (t.reason ? ":" : ""), t.reason || ""];
  // Over three lines on any window wider than a phone; shorter text is not cut at all.
  const long = text.length > 280 || text.split("\n").length > 4, open = INBOX_OPEN.has(id);
  const acts = sg ? `<button class="secondary" onclick="act('/api/signals/${sg.id}/deny')">Deny</button>
      <button class="primary" onclick="act('/api/signals/${sg.id}/approve')">Approve</button>`
    : (t.kind === "reflect" ? "" : `<button class="secondary" onclick="openTeam('${esc(ws)}')">Open in Team</button>`)
      // Có worktree thì discard xoá cả nhánh: việc đó chỉ làm từ card, nơi có Diff để xem trước.
      + (!t.worktree ? `<button class="secondary" onclick="act('/api/team/subtasks/${esc(t.id)}/discard')">Dismiss</button>` : "");
  return `<div class="inbox-item${sg ? "" : " fail"}" data-st="${esc(id)}">${ic(sg ? "bell" : "x")}
    <div class="inbox-txt"><div class="inbox-t">${sg ? "Approve a message" : inboxTitle(t)}
        <span class="inbox-m">${esc(wsLabel(ws))} · ${ago(rowTime({ sg, t }))}</span></div>
      <div class="inbox-msg${long && !open ? " cut" : ""}"><b>${esc(lead)}</b> ${esc(text)}</div>
      ${long ? `<div class="st-acts"><button class="st-sec" aria-expanded="${open}" onclick="inboxText('${esc(id)}')">${
        open ? "Show less" : "Show all"}</button></div>` : ""}</div>
    <div class="st-acts">${acts}</div></div>`;
}

function renderInbox() {
  const items = homeInbox(), older = homeOlder();
  const shown = INBOX_OLDER ? [...items, ...older] : items;
  homePaint("inbox", (shown.map(inboxRow).join("") || `<div class="tb-empty">Nothing needs you right now.</div>`)
    + (older.length ? `<button class="secondary" onclick="toggleOlder()">${
      INBOX_OLDER ? "Hide older" : `Show older (${older.length})`}</button>` : ""));

  const n = items.length;
  $("home-badge").hidden = !n;
  $("home-badge").textContent = n;
  const run = HOME.sessions.filter((s) => s.status === "running");
  const k = new Set(run.map((s) => s.workspace_id)).size;
  // Only what there is: the boxes below already say when there is nothing.
  $("home-sum").innerHTML = [n && `<span class="need">${pl(n, "thing")} need${n === 1 ? "s" : ""} you</span>`,
    run.length && `${pl(run.length, "agent")} working in ${pl(k, "workspace")}`].filter(Boolean).join(" · ");
}

// A team session is named sub-<hex>-…: show its task, as the Team tab does. A workflow role has no
// sub-task of its own, so it shows the role.
function workName(s) {
  if (!s.team) return s.name;
  const t = HOME.subtasks.find((x) => x.session_id === s.id || x.verifier_id === s.id);
  return (t && (t.title || t.brief.split("\n")[0])) || s.name.replace(/^sub-[0-9a-f]+-(\d+-)?/, "");
}

function renderWorking() {
  const run = HOME.sessions.filter((s) => s.status === "running");
  homePaint("home-working", run.map((s) =>
    `<button class="work-row" onclick="${s.team ? "openTeam" : "selectWorkspace"}('${esc(s.workspace_id)}')"
       title="Open ${esc(wsLabel(s.workspace_id))}"><span class="dot"></span>
       <span class="wr-txt"><b>${esc(workName(s))}</b><span class="wr-ws">${esc(wsLabel(s.workspace_id))}</span></span>
       ${s.last_active ? `<span class="wr-age" title="Last active">${ago(s.last_active)}</span>` : ""}</button>`).join("")
    || `<div class="side-empty">No agent is running.</div>`);
  // shortcut: "hôm nay" theo đồng hồ trình duyệt, coi như cùng máy với server; khác múi giờ thì
  // verified/failed lệch — khi đó lấy mốc 'now' của /api/team.
  const d = new Date(), day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const ended = (st) => HOME.subtasks.filter((t) => t.status === st && (t.ended_at || "").startsWith(day)).length;
  $("home-today-box").hidden = !HOME.sessions.length;
  $("home-today").innerHTML = [
    [HOME.sessions.reduce((a, s) => a + (s.used_today || 0), 0), "runs", ""],
    [ended("passed"), "verified", ""], [ended("failed"), "failed", " fail"],
  ].map(([v, l, c]) => `<div><div class="num${v ? c : ""}">${v}</div><div class="lbl">${l}</div></div>`).join("");
}

// Pane đọc tab đã lưu lúc boot; pane đang mở sẵn thì nhắn xuống để nó tự đổi tab.
function openTeam(wid, tab = "team") {
  try { localStorage.setItem("orch-tab." + wid, tab); } catch { /* private mode */ }
  selectWorkspace(wid);
  const f = [...$("panes").querySelectorAll("iframe.pane")].find((x) => x.dataset.ws === wid);
  if (f) f.contentWindow.postMessage({ t: "tab", tab }, location.origin);
}
window.openTeam = openTeam;

// Xoá workspace: backend gỡ mọi session của nó (soft — runs/signals giữ cho audit) rồi xoá cái
// vỏ rỗng. Trước đây muốn dọn một workspace là phải Unregister từng agent bằng tay, mà xong vẫn
// còn cái workspace nằm đó vì không có đường xoá.
async function deleteWs(id, name, n) {
  if (!confirm(`Delete workspace '${name}'?\n\n`
      + (n ? `Its ${n} agent${n > 1 ? "s are" : " is"} unregistered first. ` : "")
      + `Runs, signals and audit records are kept, and the workspace folder on disk is left alone.`))
    return;
  try { await api(`/api/workspaces/${encodeURIComponent(id)}`, "DELETE"); }
  catch (e) { alert("Could not delete that workspace: " + (e.message || e)); return; }
  closeWs(id);        // tab/pane của nó phải biến mất, không thì trỏ vào workspace đã chết
  await refreshAll();
}
window.deleteWs = deleteWs;

// ── Shell: tab workspace + pane cache ────────────────────────────────
// Tối đa 2 workspace mở cùng lúc. Mỗi cái là một <iframe> (?pane=1) — xem chú thích
// ở đầu file. iframe KHÔNG BAO GIỜ được di chuyển trong DOM: trình duyệt reload nó,
// terminal bên trong chết theo. Nên OPEN chỉ push cuối / remove, và thứ tự DOM luôn
// khớp OPEN; đầy chỗ thì thay tại chỗ một slot, không push.
const MAX_PANES = 2;
let OPEN = [];        // workspace id đang mở
let ACTIVE = -1;      // tab đang xem; -1 = màn Home
// Trang toàn màn của shell ("settings"), đè lên Home/pane; "" = không có. Workspace
// đang mở vẫn sống bên dưới (iframe chỉ bị ẩn) để quay lại không phải tải lại terminal.
let VIEW = "";
const SUBS = { settings: ["general", "connections", "tools", "performance", "removed"], librarian: ["librarian"] };
const SUB = { settings: "general", librarian: "librarian" };

function shellLoad() {
  try { return JSON.parse(localStorage.getItem("orch-shell")) || {}; } catch { return {}; }
}
function shellSave() {
  try {
    localStorage.setItem("orch-shell", JSON.stringify(
      { open: OPEN, active: ACTIVE, group: CURGROUP, view: VIEW, sub: SUB }));
  } catch { /* private mode */ }
  // Deep-link: F5 hoặc chia sẻ URL giữ nguyên tab đang mở + group đang đứng.
  const parts = [];
  if (OPEN.length) parts.push("ws=" + OPEN.map(encodeURIComponent).join(","));
  if (CURGROUP) parts.push("g=" + encodeURIComponent(CURGROUP));
  if (VIEW) parts.push("view=" + VIEW, "tab=" + SUB[VIEW]);
  history.replaceState(null, "", location.pathname + (parts.length ? "?" + parts.join("&") : ""));
}

// Group thu gọn trong sidebar: chỉ của trình duyệt này, không phải dữ liệu chung.
let SB_FOLD = new Set((() => { try { return JSON.parse(localStorage.getItem("orch-sb-fold")) || []; } catch { return []; } })());
function toggleGroupFold(id) {
  if (!SB_FOLD.delete(id)) SB_FOLD.add(id);
  try { localStorage.setItem("orch-sb-fold", JSON.stringify([...SB_FOLD])); } catch { /* private mode */ }
  renderShellTabs();
}
window.toggleGroupFold = toggleGroupFold;

// Sidebar liệt kê MỌI workspace của MỌI group, không chỉ cái đang mở: mở một workspace khác mà
// phải quay về màn Home rồi bấm card thì mất luôn chỗ đang đứng. Dòng ≠ pane — pane vẫn tối đa
// MAX_PANES vì mỗi pane là một iframe với terminal sống bên trong.
function renderShellTabs() {
  const nav = $("ws-tabs");
  if (!nav) return;
  const row = (id, name) => {
    const i = OPEN.indexOf(id);
    const open = i >= 0;
    const cls = "ws-tab" + (open ? " open" : "")
      + (open && !VIEW && i === ACTIVE ? " active" : "");
    const tip = open ? `${name} — open` : `${name} — click to open`;
    return `<button class="${cls}" onclick="selectWorkspace('${esc(id)}')" title="${esc(tip)}">
       <span class="dot"></span><span class="lbl">${esc(name)}</span>
       ${open ? `<span class="x" title="Close"
         onclick="event.stopPropagation();closeWs('${esc(id)}')">${ic("x", "sm")}</span>` : ""}
     </button>`;
  };
  // Workspace đang mở mà không còn thuộc group nào (vừa bị xoá) vẫn phải có dòng, không thì pane
  // của nó nằm đó mà không còn chỗ nào bấm đóng.
  const listed = new Set(GROUPS.flatMap((g) => wsOfGroup(g.id).map((w) => w.id)));
  const orphans = OPEN.filter((id) => !listed.has(id));
  nav.innerHTML = GROUPS.map((g) => {
    const all = wsOfGroup(g.id), fold = SB_FOLD.has(g.id);
    // Thu gọn = ẩn HẾT (giữ lại workspace đang mở thì group một workspace trông như bấm không ăn);
    // chấm trên tiêu đề nhắc rằng bên trong có workspace đang mở. Mở group trên Home: nút ở Home.
    const openIn = fold && all.some((w) => OPEN.includes(w.id));
    return `<button class="sb-grp" onclick="toggleGroupFold('${esc(g.id)}')" aria-expanded="${!fold}"
         title="${fold ? "Show" : "Hide"} this group's workspaces">${ic("chev", "sm")}<span class="sb-grp-name"
         >${esc(g.name)}</span>${fold && all.length ? `<span class="sb-hid">${all.length}</span>` : ""}${
         openIn ? `<span class="dot" title="Has an open workspace"></span>` : ""}</button>`
      + (fold ? "" : all.map((w) => row(w.id, w.name || w.id)).join(""));
  }).join("")
    + (orphans.length ? `<div class="sb-grp">Open</div>` : "")
    + orphans.map((id) => row(id, (WORKSPACES.find((w) => w.id === id) || {}).name || id)).join("");
}

// iframe của 1 workspace. Tạo một lần rồi giữ nguyên — đặt lại src (hoặc move node)
// là reload cả pane.
function paneFrame(id) {
  const box = $("panes");
  let f = [...box.querySelectorAll("iframe.pane")].find((x) => x.dataset.ws === id);
  if (!f) {
    f = document.createElement("iframe");
    f.className = "pane";
    f.dataset.ws = id;
    f.title = id;
    // ?nosse truyền xuống pane: EventSource giữ kết nối mãi nên trình duyệt headless
    // không bao giờ bắn 'load' — không có cờ này thì không test được shell tự động.
    // No agent → no terminal to wait for: the pane skips its loading screen from the first paint.
    const empty = !HOME.sessions.some((s) => s.workspace_id === id && !s.team);
    f.src = "/?pane=1&ws=" + encodeURIComponent(id) + (empty ? "&empty=1" : "")
          + (location.search.includes("nosse") ? "&nosse=1" : "");
    box.appendChild(f);
  }
  return f;
}

function renderPanes() {
  const box = $("panes");
  if (!box) return;
  if (ACTIVE >= OPEN.length) ACTIVE = OPEN.length - 1;
  const home = ACTIVE < 0 || !OPEN.length;
  $("ws-list-view").hidden = !home || !!VIEW;
  box.hidden = home || !!VIEW;
  for (const p of document.querySelectorAll(".page")) p.hidden = p.id !== VIEW + "-view";
  for (const b of document.querySelectorAll(".sb-item[data-view]")) {
    const on = b.dataset.view === (VIEW || (home ? "home" : ""));
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  // Workspace đã đóng → bỏ iframe (terminal bên trong bị huỷ, đúng ý người bấm ✕).
  for (const f of [...box.querySelectorAll("iframe.pane")])
    if (!OPEN.includes(f.dataset.ws)) f.remove();
  if (home || VIEW) return;

  const frames = OPEN.map(paneFrame);
  frames.forEach((f, i) => {
    const show = i === ACTIVE;
    f.hidden = !show;
    // display:none → xterm đo được 0×0. Bảo pane fit lại khi nó vừa hiện ra.
    if (show) try { f.contentWindow.postMessage({ t: "show" }, location.origin); } catch { /* chưa load */ }
  });
}

function focusWs(i) { pageLeave(); ACTIVE = i; shellSave(); renderShellTabs(); renderPanes(); }
window.focusWs = focusWs;

// Mở workspace thành tab. Đã mở → nhảy tới nó. Đầy chỗ → thay tại chỗ pane không có agent
// chạy (ưu tiên tab hiện hành); cả hai bận → không đổi gì, báo lý do.
function selectWorkspace(id) {
  const i = OPEN.indexOf(id);
  const a = Math.max(0, ACTIVE);
  // Đóng iframe là giết terminal của agent đang làm, nên chỉ pane rảnh mới được thay.
  const j = i < 0 && OPEN.length >= MAX_PANES ? [a, 1 - a].find((k) => !runningIn(OPEN[k])) : -1;
  if (j === undefined) return busyOpen(OPEN, id);
  // Mở một workspace = đang làm việc trong group của nó → thanh tab phải là group đó.
  const w = WORKSPACES.find((x) => x.id === id);
  if (w && w.group_id) CURGROUP = w.group_id;
  if (i >= 0) return focusWs(i);
  pageLeave();
  if (j >= 0) {
    ACTIVE = j;
    OPEN[j] = id;             // iframe cũ do renderPanes dọn
  } else {
    OPEN.push(id);
    ACTIVE = OPEN.length - 1;
  }
  shellSave(); renderHome(); renderShellTabs(); renderPanes();
}
window.selectWorkspace = selectWorkspace;

const wsName = (id) => (WORKSPACES.find((w) => w.id === id) || {}).name || id;
function busyOpen(busy, target) {
  const names = busy.map((id) => `<b>${esc(wsName(id))}</b>`).join(" and ");
  $("busy-title").textContent = busy.length > 1 ? "Both workspaces are busy" : "This workspace is busy";
  $("busy-msg").innerHTML = `${names} still ${busy.length > 1 ? "have" : "has"} agents running. Wait until `
    + `${busy.length > 1 ? "one of them is" : "it is"} idle, or stop its agents, then open <b>${esc(wsName(target))}</b>.`;
  $("busy-modal").hidden = false;
  $("busy-ok").focus();
}
function busyClose() { $("busy-modal").hidden = true; }
window.busyClose = busyClose;

// Update playbook: viết lại SKILL theo template HIỆN TẠI, giữ phần agent tự viết (xem
// _merge_playbook). Mở = xem trước (không ghi gì); heading là chữ agent viết → luôn qua esc.
let pbSid = null, pbName = "";
async function pbOpen(id, name) {
  pbSid = id; pbName = name;
  $("pb-title").textContent = `Update playbook · ${name}`;
  $("pb-modal").hidden = false;
  const r = await pbPreview("director");
  if (r && r.template_guess !== "director") await pbPreview(r.template_guess);
}
async function pbPreview(tpl) {
  $("pb-tpl").value = tpl;
  $("pb-ok").disabled = true;
  $("pb-body").innerHTML = "";
  $("pb-msg").textContent = "Reading…"; $("pb-msg").className = "form-msg";
  try {
    const r = await api(`/api/sessions/${pbSid}/playbook/update`, "POST", { template: tpl });
    if (!r.changed) { showMsg("pb-msg", "Already up to date — nothing would change.", true); return r; }
    const line = (k, label) => r.summary[k].length
      ? `<p><b>${label}:</b> ${r.summary[k].map(esc).join(" · ")}</p>` : "";
    $("pb-body").innerHTML = line("updated", "Updated from the template") + line("added", "Added")
      + line("kept", "Kept as the agent wrote it")
      + `<p class="hint">The previous version is saved as SKILL.md.bak. The change takes effect on the agent's next message.</p>`;
    $("pb-msg").textContent = "";
    $("pb-ok").disabled = false;
    return r;
  } catch (e) { console.error(e); showMsg("pb-msg", "Could not preview: " + e, false); }
}
async function pbApply() {
  $("pb-ok").disabled = true;
  try {
    const r = await api(`/api/sessions/${pbSid}/playbook/update`, "POST",
                        { template: $("pb-tpl").value, apply: true });
    pbClose();
    toast(r.changed ? "Playbook updated" : "Already up to date",
          r.changed ? `${pbName}: takes effect on its next message` : `${pbName}: nothing changed`);
    await refreshAll();   // the window list drops its "older playbook" mark
  } catch (e) { console.error(e); showMsg("pb-msg", "Could not update: " + e, false); }
}
function pbClose() { $("pb-modal").hidden = true; }
window.pbOpen = pbOpen; window.pbPreview = pbPreview; window.pbApply = pbApply; window.pbClose = pbClose;

function closeWs(id) {
  OPEN = OPEN.filter((x) => x !== id);
  if (!OPEN.length) ACTIVE = -1;
  else if (ACTIVE >= OPEN.length) ACTIVE = OPEN.length - 1;
  shellSave(); renderHome(); renderShellTabs(); renderPanes();
}
window.closeWs = closeWs;

function goHome() {
  if (PANE) return;         // trong pane, nút brand không tồn tại
  ACTIVE = -1;
  pageLeave();
  shellSave(); renderShellTabs(); renderPanes();
  refreshAll();
}
window.goHome = goHome;

// Mở tab/mục của từng trang: tải dữ liệu lúc nó hiện ra (như lúc modal cũ mở), không trước.
const PAGE_ENTER = {
  connections: () => {
    $("mcp-msg").textContent = "";
    $("mcp-list").innerHTML = `<div class="hint">Loading…</div>`;
    mcpLoad(true).catch((e) => showMsg("mcp-msg", "Error: " + e, false));
  },
  tools: () => {
    $("tools-msg").textContent = "";
    $("tools-list").innerHTML = `<div class="hint">Loading…</div>`;
    toolsLoad().catch((e) => showMsg("tools-msg", "Error: " + e, false));
  },
  performance: () => { showMsg("perf-msg", "Measuring…", true); perfLoad(); },
  removed: () => { showMsg("unreg-msg", "Looking…", true); unregLoad(); },
  general: () => notifySync(),   // permission may have changed in the address bar
  librarian: () => {
    $("lbr-msg").textContent = "";
    lbrLoad().catch((e) => showMsg("lbr-msg", "Error: " + e, false));
    skillLoad().catch((e) => console.error(e));
    if (document.readyState === "complete") lbrSSE(); else window.addEventListener("load", lbrSSE, { once: true });
  },
};
// Rời tab/mục: dừng poll Performance và xoá token gõ dở — đúng việc các hàm *Close của modal cũ làm.
const PAGE_LEAVE = {
  performance: () => clearTimeout(perfT),
  connections: () => { $("mcp-token").value = ""; },
  librarian: () => { lbrES?.close(); lbrES = null; clearTimeout(lbrT); if (skillOpen) closeDrawer(); },
};
function pageLeave() {
  if (!VIEW) return;
  const sub = SUB[VIEW];
  PAGE_LEAVE[sub]?.();
  VIEW = "";
}

function openPage(view, sub) {
  if (PANE || !SUBS[view]) return;
  if (!SUBS[view].includes(sub)) sub = SUBS[view][0];   // no section named: the first one
  pageLeave();
  VIEW = view;
  SUB[view] = sub;
  const page = $(view + "-view");
  for (const el of page.querySelectorAll("[data-sub]")) {
    const on = el.dataset.sub === sub;
    if (el.classList.contains("page-sec")) el.hidden = !on;
    else { el.classList.toggle("active", on); el.setAttribute("aria-selected", on); }
  }
  shellSave(); renderShellTabs(); renderPanes();
  PAGE_ENTER[sub]();
}
window.openPage = openPage;

// ── Librarian (shell) ───────────────────────────────────────────────────────
// One agent per computer, in a reserved workspace no pane opens. So its terminal is the agent card's
// terminal component (cvTerms/startTerm) mounted straight into this page under the key "lib".
let lbrES = null, lbrT = 0;   // live updates while the page is shown; debounce of the status reload
async function lbrLoad() {
  const lib = "?workspace_id=_library";
  const [r, sessions, signals] = await Promise.all([api("/api/librarian"), api("/api/sessions" + lib), api("/api/signals" + lib)]);
  $("lbr-empty").hidden = r.exists;
  $("lbr-sum").hidden = !r.exists;
  $("lbr-main").hidden = !r.exists;
  if (!r.exists) return;
  // The same signs as the agent's card: dot, "needs you", messages waiting; plus the dot's meaning in words.
  const s = sessions.find((x) => x.id === r.session.id) || r.session;
  $("lbr-dot").className = "status-dot dot-" + esc(s.status);
  $("lbr-status").innerHTML = `<span class="ws-st${s.status === "running" ? " run" : ""}">${esc(s.status)}</span>${
    needsYou(signals.items).has(s.id) ? NEEDS_BADGE : ""}${queueBadge(s)}`;
  if (cvTerms.lib && cvTerms.lib.sid !== r.session.id) destroyTerm("lib");
  if (cvTerms.lib) return;
  const t = cvTerms.lib = { sid: r.session.id, key: "lib", started: false, term: null, fit: null, ws: null,
                            host: Object.assign(document.createElement("div"), { className: "term-host" }) };
  termRO.observe(t.host);
  $("lbr-term").appendChild(t.host);
  startTerm(t);
}
function lbrReconnect() { destroyTerm("lib"); lbrLoad().catch((e) => console.error(e)); }
// The shell has no SSE of its own (see the boot): this page opens one only while it is shown.
function lbrSSE() {
  if (lbrES || VIEW !== "librarian") return;
  lbrES = new EventSource("/api/events?workspace_id=_library");
  lbrES.onmessage = (m) => {
    let ev = null;
    try { ev = JSON.parse(m.data); } catch { return; }   // keepalive
    if (ev.type === "library") return skillLoad().catch((e) => console.error(e));
    if (ev.type === "meter" || ev.type === "run_event") return;
    clearTimeout(lbrT);
    lbrT = setTimeout(() => lbrLoad().catch((e) => console.error(e)), 300);
  };
}
const lbrErr = (e) => { try { return JSON.parse(e).error || String(e); } catch { return String(e); } };
async function lbrCreate(btn, msg) {
  btn.disabled = true;
  try { await api("/api/librarian", "POST"); }
  catch (e) { showMsg(msg, "Could not create the librarian: " + lbrErr(e), false); return false; }
  finally { btn.disabled = false; }
  $(msg).textContent = "";
  if (VIEW === "librarian") await lbrLoad();
  return true;
}
// The pane's Knowledge tab points here: ask the shell, or follow the link when the pane is alone.
function lbrOpen() {
  if (!PANE) { openPage("librarian"); return false; }
  if (parent === window) return true;
  parent.postMessage({ t: "librarian" }, location.origin);
  return false;
}

// Dialog on app open (shell only): no librarian yet and the user did not turn the question off.
async function lbrPrompt() {
  const r = await api("/api/librarian").catch(() => null);
  if (!r || r.exists || !r.prompt || document.querySelector(".modal-overlay:not([hidden])")) return;
  $("lbr-modal").hidden = false;
  $("lbr-m-create").focus();
}
// The tick is stored before either button acts. false = not stored, the dialog stays open.
async function lbrStoreOff() {
  if (!$("lbr-m-off").checked) return true;
  try { await api("/api/librarian/prompt", "POST", { show: false }); return true; }
  catch (e) { showMsg("lbr-m-msg", "Could not save that choice: " + lbrErr(e), false); return false; }
}
async function lbrNotNow() {
  if (await lbrStoreOff()) $("lbr-modal").hidden = true;
}
async function lbrModalCreate(btn) {
  btn.disabled = true;   // before the first await: a double click must still send one POST
  const stored = await lbrStoreOff();
  btn.disabled = false;
  if (!stored || !(await lbrCreate(btn, "lbr-m-msg"))) return;
  $("lbr-modal").hidden = true;
  openPage("librarian");
}
function lbrTrap(e) {
  if (e.key !== "Tab") return;
  const f = [...$("lbr-modal").querySelectorAll("button, input")];
  const i = f.indexOf(document.activeElement), j = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i + 1) % f.length;
  e.preventDefault(); f[j].focus();
}
window.lbrCreate = lbrCreate; window.lbrReconnect = lbrReconnect; window.lbrOpen = lbrOpen;
window.lbrNotNow = lbrNotNow; window.lbrModalCreate = lbrModalCreate; window.lbrTrap = lbrTrap;


// Workspace đang mở = gần như chắc chắn là chỗ người dùng muốn thêm agent → chọn sẵn.
function newAgent() {
  const w = WORKSPACES.find((x) => x.id === OPEN[ACTIVE]);
  if (w) { spSel.group = w.group_id; spSel.ws = w.id; }
  spAutoCwd();
  renderSpawnPickers();
  spRoleSlug();
  $("na-modal").hidden = false;
  $("sp-role").focus();
}
function newAgentClose() { $("na-modal").hidden = true; $("sp-git").hidden = true; closeDirBrowse(); }
window.newAgent = newAgent; window.newAgentClose = newAgentClose;

// ── Command palette (shell) ─────────────────────────────────────────────────
// Chỉ đọc thứ shell đã có (HOME, WORKSPACES, GROUPS) — không fetch thêm gì.
const PAL_MAX = 8;          // dòng mỗi nhóm, quá thì "N more"
let palRows = [];           // các dòng đang hiện, theo thứ tự trên màn hình
let palSel = -1;            // dòng đang sáng; -1 = chưa chọn (query rỗng)
let palPrev = null;         // chỗ focus trước khi mở, để trả về khi đóng

// Mở card của một agent: pane có thể chưa load (vừa tạo iframe) → để sid trên chính iframe,
// pane đọc lúc boot; đã load thì nhắn xuống luôn. Bên nào chạy trước thì xoá nó đi.
function palFocusAgent(s) {
  if (s.team) return openTeam(s.workspace_id);   // phiên của đội không có card trên canvas
  selectWorkspace(s.workspace_id);
  const f = [...$("panes").querySelectorAll("iframe.pane")].find((x) => x.dataset.ws === s.workspace_id);
  if (!f) return;
  f.dataset.focus = s.id;
  try { f.contentWindow.postMessage({ t: "focus", sid: s.id }, location.origin); } catch { /* chưa load */ }
}

function palItems() {
  const need = homeInbox().map(({ ws, sg, t }) => sg
    ? { g: "Needs you", icon: "bell", lead: "need", label: `Approve ${nameOf(sg.from_session)} → ${nameOf(sg.to_session)}`,
        sub: sg.message, side: wsLabel(ws), run: () => act(`/api/signals/${sg.id}/approve`) }
    : { g: "Needs you", icon: t.status === "failed" ? "x" : "refresh", lead: t.status === "failed" ? "fail" : "need",
        label: `${inboxTitle(t)}: ${t.title || t.id}`,
        sub: t.reason || "", side: wsLabel(ws), run: () => openTeam(ws) });
  const agents = HOME.sessions.map((s) => ({ g: "Agents", dot: s.status === "running" ? "run" : "",
    label: workName(s), alt: s.name, sub: s.status, side: wsLabel(s.workspace_id), run: () => palFocusAgent(s) }));
  const workspaces = WORKSPACES.map((w) => ({ g: "Workspaces", icon: "folder", label: w.name || w.id,
    sub: `${w.sessions || 0} agent${w.sessions === 1 ? "" : "s"}`,
    side: (GROUPS.find((x) => x.id === w.group_id) || {}).name || "", run: () => selectWorkspace(w.id) }));
  const A = (label, icon, side, run) => ({ g: "Actions", icon, label, sub: "", side, run });
  const actions = [
    A("New agent", "plus", "", newAgent),
    A("Go Home", "home", "", goHome),
    A("Librarian", "book", "", () => openPage("librarian")),
    A("MCP servers / Connections", "plug", "Settings", mcpOpen),
    A("Media tools", "wrench", "Settings", toolsOpen),
    A("Performance", "gauge", "Settings", perfOpen),
    A("Removed agents", "trash", "Settings", unregOpen),
    // auto có thể trùng đúng theme đang thấy → bấm mà không đổi gì; đi tiếp một nấc nữa.
    A("Toggle theme", "theme", themePref(), () => {
      const was = document.documentElement.dataset.theme;
      cycleTheme();
      if (document.documentElement.dataset.theme === was) cycleTheme();
    }),
    A("New workspace", "plus", "", () => newWorkspace()),
  ];
  return [...need, ...agents, ...workspaces, ...actions];
}

// 0 = nhãn bắt đầu bằng q, 1 = chuỗi con, 2 = chữ theo thứ tự (subsequence), null = không khớp.
function palScore(it, q) {
  if (!q) return 0;
  const label = it.label.toLowerCase(), hay = label + " " + `${it.sub} ${it.side} ${it.alt || ""}`.toLowerCase();
  if (label.startsWith(q)) return 0;
  if (hay.includes(q)) return 1;
  let i = 0;
  for (const c of hay) if (c === q[i]) i++;
  return i === q.length ? 2 : null;
}

function palRender() {
  const q = $("pal-q").value.trim().toLowerCase();
  const scored = palItems().map((it, i) => ({ ...it, score: palScore(it, q), i }))
    .filter((it) => it.score !== null).sort((a, b) => a.score - b.score || a.i - b.i);
  palRows = [];
  let html = "";
  for (const g of ["Needs you", "Agents", "Workspaces", "Actions"]) {
    const all = scored.filter((it) => it.g === g);
    if (!all.length) continue;
    html += `<div class="pal-h${g === "Needs you" ? " need" : ""}" role="presentation">${g}</div>`;
    for (const it of all.slice(0, PAL_MAX)) {
      const n = palRows.push(it) - 1;
      const lead = it.icon ? ic(it.icon) : `<span class="dot ${it.dot}"></span>`;
      html += `<div id="pal-o${n}" class="pal-o" role="option" aria-selected="false" data-n="${n}">
        <span class="pal-lead ${it.lead || ""}">${lead}</span><span class="pal-t">${esc(it.label)}</span>
        ${it.sub ? `<span class="pal-s">${esc(it.sub)}</span>` : ""}
        ${it.side ? `<span class="pal-side">${esc(it.side)}</span>` : ""}</div>`;
    }
    if (all.length > PAL_MAX) html += `<div class="pal-more" role="presentation">${all.length - PAL_MAX} more — keep typing</div>`;
  }
  $("pal-list").innerHTML = html || `<div class="pal-none">No match.</div>`;
  // Gõ rồi thì sáng dòng khớp nhất (điểm thấp nhất, ở nhóm nào cũng được), không phải dòng đầu:
  // gõ tên một agent mà Enter lại duyệt cái signal ở nhóm Needs you là tai nạn.
  let best = -1;
  if (q) palRows.forEach((it, n) => { if (best < 0 || it.score < palRows[best].score) best = n; });
  palHi(best);
}

function palHi(n) {
  palSel = n;
  for (const el of $("pal-list").querySelectorAll(".pal-o"))
    el.setAttribute("aria-selected", String(+el.dataset.n === n));
  const el = $("pal-o" + n);
  if (el) { $("pal-q").setAttribute("aria-activedescendant", el.id); el.scrollIntoView({ block: "nearest" }); }
  else $("pal-q").removeAttribute("aria-activedescendant");
}

function palOpen() {
  if (PANE) return;
  if (!$("pal").hidden) return $("pal-q").select();
  palPrev = document.activeElement;
  $("pal").hidden = false;
  $("pal-q").value = "";
  palRender();
  $("pal-q").focus();
}

function palClose() {
  if ($("pal").hidden) return;
  $("pal").hidden = true;
  // Mở từ trong pane thì activeElement của shell là chính iframe — focus lại nó là con trỏ
  // về đúng terminal bên trong.
  if (palPrev && palPrev.isConnected) try { palPrev.focus(); } catch { /* không focus được */ }
  palPrev = null;
}

function palRun(n) {
  const it = palRows[n];
  if (!it) return;
  palClose();          // đóng trước: action như New agent tự đặt focus của nó
  it.run();
}
window.palOpen = palOpen; window.palClose = palClose; window.palRender = palRender;

// Ctrl+K / ⌘K. capture: phải chặn trước cả ô input và xterm. Pane có listener y hệt, nhắn lên.
function palKey(e) {
  if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "k") return false;
  e.preventDefault();
  e.stopPropagation();
  return true;
}

// Detail view: tiêu đề + nút suspend/activate của workspace đang xem.
let paneGroupsAsked = false;
function renderWsBanner() {
  const w = WORKSPACES.find((x) => x.id === currentWS);
  if (!currentWS || !w) { $("ws-banner-actions").innerHTML = ""; return; }
  // Pane không nạp group mỗi lượt refresh (xem refreshNow) — chỉ cần tên, nạp một lần.
  if (PANE && !paneGroupsAsked) {
    paneGroupsAsked = true;
    api("/api/groups").then((g) => { GROUPS = g; renderWsBanner(); }).catch(() => {});
  }
  const g = GROUPS.find((x) => x.id === w.group_id);
  $("ws-detail-title").innerHTML = (g ? `<span class="pb-grp">${esc(g.name)} /</span> ` : "")
    + `<b>${esc(w.name || w.id)}</b>`;
  if (wsLoad) $("wl-name").textContent = w.name || w.id;
  $("ws-detail-path").textContent = w.root_dir || "";
  $("ws-detail-path").title = w.root_dir || "";
  $("ws-detail-path").hidden = !w.root_dir;
  const suspend = w.status === "active"
    ? `<button class="warn" onclick="act('/api/workspaces/${encodeURIComponent(w.id)}/suspend')">Suspend</button>`
    : `<button onclick="act('/api/workspaces/${encodeURIComponent(w.id)}/activate')">Activate</button>`;
  $("ws-banner-actions").innerHTML =
    `<span class="pill ${w.status === "active" ? "live" : "dry"}">${esc(w.status)}</span>`
    + (w.id === "default" ? "" : suspend);
}

// Query suffix để scope API theo workspace đang lọc.
function wsQuery() { return currentWS ? "?workspace_id=" + encodeURIComponent(currentWS) : ""; }

// ── Agents: one fixed layout, no canvas ─────────────────────────────────────
// Main area shows the selected agent's card; every other card
// stays in the DOM, stacked and hidden, so its terminal keeps its socket and its size. The right
// column lists every window and holds the inspector. Store per workspace: sel,
// split (old pos/view/grid/tiles/seen/folders entries are ignored and dropped on save).

const cvStoreKey = () => "orch-canvas." + (currentWS || "default");
function cvLoad() {
  try { return JSON.parse(localStorage.getItem(cvStoreKey())) || {}; } catch { return {}; }
}
function cvSave(patch) {
  const { pos, view, grid, tiles, seen, folders, ...st } = { ...cvLoad(), ...patch };   // khóa của bản cũ (canvas, Grid), bỏ đi
  try { localStorage.setItem(cvStoreKey(), JSON.stringify(st)); } catch { /* full/private mode */ }
}

// Mọi "cửa sổ" của workspace này, mỗi agent một phần tử: terminal của session, kèm `comps` là
// editor đang mở của chính nó (vẽ thành nút icon trên cùng dòng).
function winList() {
  return (cvLast.sessions || []).map((s) => {
    const comps = editorCards.filter((c) => c.session === s.id)
      .map((c) => ({ nid: "editor:" + s.id, kind: "Editor", icon: "edit", sub: c.cwd || "" }));
    return { nid: "s:" + s.id, s, comps };
  });
}

// Danh sách cửa sổ ở cột phải. Hàng là <button> (Tab tới được, Enter là bấm); highlight do
// markSelection gắn, không render lại, để focus bàn phím không rơi khỏi hàng vừa bấm.
function renderWinList() {
  const box = $("win-list");
  const list = winList();
  const keep = box.contains(document.activeElement) ? document.activeElement.dataset.nid : null;
  if (!list.length) {
    smPut("win-list", `<span class="win-empty">No windows yet: spawn an agent and it shows up here.</span>`);
    return;
  }
  const needs = needsYou(cvLast.signals);
  smPut("win-list", list.map(({ nid, s, comps }) => {
    const running = s.subtasks?.active || 0;
    const extra = (needs.has(s.id) ? `<span class="needs-badge" title="A message waits for your approval">needs you</span>` : "")
      + (running ? `<span class="win-run" title="${running} sub-agent${running > 1 ? "s" : ""} running">${running} running</span>` : "")
      + (s.term_queue ? `<span class="win-q" title="Signals waiting for the open terminal">${s.term_queue} message${s.term_queue > 1 ? "s" : ""} waiting</span>` : "");
    const row = `<button class="win-row" data-nid="${esc(nid)}"
      onclick="focusNode('${esc(nid)}')" title="${esc(s.name)} · Terminal${s.cwd ? " · " + esc(s.cwd) : ""}"
      aria-label="${esc(s.name)}${needs.has(s.id) ? ", needs you" : ""}${running ? `, ${running} running` : ""}">
      <span class="status-dot dot-${esc(s.status)}"></span>
      <span class="win-name">${esc(s.name)}</span>${extra}</button>`;
    // Siblings, not children: a button cannot hold a button, and their clicks must not select the row.
    const side = comps.map((c) => `<button class="icon-btn win-comp" data-nid="${esc(c.nid)}"
      onclick="focusNode('${esc(c.nid)}')" title="${c.kind} of ${esc(s.name)}${c.sub ? " · " + esc(c.sub) : ""}"
      aria-label="${c.kind} of ${esc(s.name)}">${ic(c.icon, "sm")}</button>`).join("");
    const tip = "This agent's playbook is older than its template. Click to review the update.";
    const up = !s.playbook_outdated ? "" : `<button class="icon-btn on win-up" data-nid="up:${esc(s.id)}" data-name="${esc(s.name)}"
      onclick="pbOpen('${esc(s.id)}', this.dataset.name)" title="${tip}" aria-label="${tip}">${ic("refresh", "sm")}</button>`;
    return side || up ? `<div class="win-item">${row}${side}${up}</div>` : row;
  }).join(""));
  if (keep) box.querySelector(`[data-nid="${CSS.escape(keep)}"]`)?.focus();
}

// Hiện cửa sổ nid ("s:<sid>", "editor:<sid>"): chọn agent, đưa nó lên khung chính,
// nháy một cái. Một hàm cho mọi lối vào: hàng trong danh sách, palette, nút Show của #attn.
function focusNode(nid) {
  const sid = nid.slice(nid.indexOf(":") + 1);
  const el = $("world").querySelector(`.node[data-nid="s:${CSS.escape(sid)}"]`);
  if (!el) return;
  selectNode(sid);
  noteAgent(sid);
  sideOpen(false);
  // remove + đọc offsetWidth = ép reflow, không thì nháy lại đúng card đó sẽ không chạy.
  for (const n of $("world").querySelectorAll(".node.found")) n.classList.remove("found");
  void el.offsetWidth;
  el.classList.add("found");
}
window.focusNode = focusNode;

// Palette của shell chọn một agent: pane mở tab Agents rồi hiện cửa sổ của nó. Card chưa vẽ (pane
// vừa load, chưa refresh xong) → giữ sid, refreshNow thử lại sau renderCanvas.
let paneFocusSid = null;
function paneFocus(sid) {
  if (!sid) return;
  if (window.frameElement) delete window.frameElement.dataset.focus;
  paneFocusSid = sid;
  switchTab("agents");
  requestAnimationFrame(paneFocusTry);
}
function paneFocusTry() {
  if (!paneFocusSid || !$("world").querySelector(`.node[data-nid="s:${CSS.escape(paneFocusSid)}"]`)) return;
  focusNode("s:" + paneFocusSid);
  paneFocusSid = null;
}

// ── Terminal nhúng trong card 👑 (xterm.js ↔ /ws/terminal ↔ PTY claude --resume) ──
// Element terminal sống NGOÀI chu trình innerHTML của canvas: tạo 1 lần per session,
// sau mỗi render chỉ re-attach vào .term-slot của card orchestrator → SSE refresh không giết PTY.
let cvTerms = {};  // sid → {sid, host, started, term, fit, ws}
// CLI người dùng chọn cho terminal, theo NAME (bền qua xoay session id) — rỗng = theo engine của
// session. Chọn CLI KHÁC engine thì backend mở phiên MỚI (id của claude không resume được bằng
// agy và ngược lại), nên đổi lựa chọn = hủy PTY cũ rồi nối lại.
let termCli = {};   // session name → 'claude' | 'agy'

const CLI_ICON = { claude: "🅒", agy: "🅖" };

// Gương của engine_from_model bên service — model là nguồn sự thật duy nhất của engine.
// Lệch với backend là UI hiện sai nút (vd mời xóa vĩnh viễn một session Claude rồi ăn 400).
// 'codex' vẫn được nhận ra: card Codex cũ (engine đã bỏ) phải hiện đúng là codex để người dùng
// biết đổi model, chứ không giả làm claude.
// Tên đọc được của model (Sonnet 5.6) thay cho id; id lạ thì hiện nguyên id.
// Agent cũ còn lưu id 5.5 (đã bỏ khỏi picker) vẫn chạy đúng id đó và hiện tên đọc được.
const LEGACY_MODELS = { "claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5" };
function modelLabel(model) {
  for (const t of MODEL_TABS) { const m = t.models.find((x) => x.id === model); if (m) return t.engine === "agy" ? "Gemini " + m.name : m.name; }
  return LEGACY_MODELS[model] || model || "auto";
}

function engineOfModel(model) {
  const m = (model || "").trim().toLowerCase();
  if (m === "codex" || m.startsWith("codex:")) return "codex";
  if (m === "agy" || m.startsWith("agy:")) return "agy";
  return "claude";
}

// Đổi tên card. Signal gửi bằng tên mới tới ngay; tên cũ vẫn tới — backend giữ nó làm alias vì
// đồng nghiệp (và chính agent này, trong transcript) còn nhớ tên cũ. Không truyền tên qua onclick:
// tên do người dùng gõ, một dấu ' trong đó là vỡ chuỗi JS trong thuộc tính.
async function renameCard(sid = selSid) {
  const s = (cvLast.sessions || []).find((x) => x.id === sid);
  if (!s) return;
  const next = (prompt(`Rename '${s.name}' to:\n\nSignals to the new name reach it right away, `
                       + `and the old name keeps working for agents that still remember it.`, s.name) || "").trim();
  if (!next || next === s.name) return;
  try {
    await api(`/api/sessions/${encodeURIComponent(sid)}/name`, "POST", { name: next });
  } catch (e) { alert("Could not rename: " + e); return; }
  // Lựa chọn CLI giữ theo TÊN — không dời theo thì card nối lại bằng CLI mặc định.
  if (s.name in termCli) { termCli[next] = termCli[s.name]; delete termCli[s.name]; }
  await refreshAll();
}
window.renameCard = renameCard;

async function setTermCli(sid, name, cli) {
  termCli[name] = cli;
  await reconnectTerm(sid, name);
}
window.setTermCli = setTermCli;

// Đưa ENGINE của card về đúng CLI đang chọn ở terminal. Run headless luôn chạy CLI của engine,
// mà engine suy từ model — không đổi model thì signal/run nền không có đường nào tới hội thoại của
// CLI khác, nó chỉ mở được session của chính card. Đổi model xong thì cả hai vào cùng một chỗ.
// Backend vẫn kiểm: CLI mới phải thật sự có hội thoại đã ghim, không thì trả 400.
async function adoptCli(sid, name, cli) {
  if (!confirm(`Make background runs use ${cli} for '${name}'?\n\n`
      + `The card's model becomes '${cli}', so signals and automatic runs open the same `
      + `conversation the terminal is in.\n\nPick a specific ${cli} model afterwards in the `
      + `inspector; the session id, its runs and its audit records do not change.`))
    return;
  await setModel(sid, cli);
}
window.adoptCli = adoptCli;

// Ghim phiên cũ để chat tiếp. State nằm ở DB (cột resume_id) chứ KHÔNG ở client: run headless
// (signal chạy nền) phải mở cùng transcript với terminal, mà nó thì không đọc được biến của tab.
async function setTermSid(sid, name, chosen, cli) {
  try { await api(`/api/sessions/${encodeURIComponent(sid)}/resume-id`, "POST", { resume_id: chosen, cli }); }
  catch (e) {
    let msg = String(e);
    try { const j = JSON.parse(e); if (j && j.error) msg = j.error; } catch (_) {}
    alert("Could not pin that session: " + msg);
  }
  await reconnectTerm(sid, name);
}
window.setTermSid = setTermSid;

// Nhãn của phiên đang ghim. Id thì nhìn không ra gì; câu người dùng gõ đầu tiên thì nhìn ra ngay
// — mà câu đó chỉ có sau khi quét transcript, nên cache lại theo id.
// Nạp MỘT lần cho mỗi (cwd, cli): mọi card cùng thư mục dùng chung đúng một lần gọi.
const resumeTitle = {};   // id phiên → câu người dùng gõ đầu tiên
const sessCache = {};     // "cwd|cli" → danh sách phiên đã quét (dùng chung cho header + inspector)

const sessKey = (cwd, cli) => (cwd || "") + "|" + cli;
// Không ghim gì thì hiện TÊN của chính card, không phải "this session": cả ô này để biết mình
// đang gõ vào transcript nào, mà "this session" thì đọc xong vẫn không biết là session nào.
const resumeLabel = (rid, own) => (!rid ? (own || "this session")
                                        : resumeTitle[rid] || rid.slice(0, 8));

// MỘT chỗ gọi /api/cli-sessions cho cả ba nơi cần (nhãn header, ô chọn phiên, danh sách dọn dẹp).
// force = sau khi xoá: danh sách cũ còn dòng vừa biến mất.
async function loadCliSessions(sid, cwd, cli, force) {
  const key = sessKey(cwd, cli);
  if (!force && sessCache[key]) return sessCache[key];
  const r = await api(`/api/cli-sessions?session=${encodeURIComponent(sid)}&cli=${encodeURIComponent(cli)}`);
  const rows = r.sessions || [];
  sessCache[key] = rows;
  for (const x of rows) if (x.preview) resumeTitle[x.id] = x.preview;
  return rows;
}

async function ensureResumeTitles(sid, cwd, cli) {
  if (sessCache[sessKey(cwd, cli)]) return;
  try { await loadCliSessions(sid, cwd, cli); } catch (e) { return; }
  paintResumeLabels();
}

// Vá nhãn TẠI CHỖ, không render lại canvas: render lại là giật focus của terminal đang gõ dở.
// Bỏ qua select đã mở danh sách đầy đủ (dataset.filled) — options[0] ở đó là session của card.
function paintResumeLabels() {
  for (const el of $("world").querySelectorAll(".sid-sel")) {
    if (el.dataset.filled) continue;
    const o = el.options[0];
    if (o && o.value && resumeTitle[o.value]) o.textContent = o.title = resumeTitle[o.value];
  }
}

// Nạp danh sách phiên của cwd LÚC MỞ select (không phải mỗi lần render): quét transcript trên đĩa
// là việc của filesystem, không nên chạy theo mỗi lần SSE refresh.
async function fillTermSessions(el, sid, cli) {
  if (el.dataset.filled) return;
  el.dataset.filled = "1";
  let list = [];
  const me = (cvLast.sessions || []).find((x) => x.id === sid);
  try { list = await loadCliSessions(sid, (me && me.cwd) || "", cli); }
  catch (e) { console.error(e); el.dataset.filled = ""; return; }
  const cur = el.value;
  el.innerHTML = `<option value="" title="This card's own conversation — nothing pinned"
    >${esc((me && me.name) || "this session")}</option>` + list.map((x) =>
    `<option value="${esc(x.id)}" title="${esc(x.preview || x.id)}">${esc(x.ts.slice(5))} · `
    + `${esc(x.preview || x.id.slice(0, 8))}</option>`).join("");
  el.value = cur;
  if (el.value !== cur) el.value = "";   // phiên cũ không còn trong danh sách
  worldHtml = "";   // ô này giờ khác bản đã vẽ: lần vẽ sau dựng lại, mở lại thì nạp từ sessCache
}
window.fillTermSessions = fillTermSessions;

// Card editor: phím và clipboard mà nvim một mình không làm được từ trong terminal.
function wireEditorTerm(t) {
  // OSC 52 CHỈ-GHI: chương trình trong terminal được đặt clipboard, không bao giờ được đọc.
  t.term.parser.registerOscHandler(52, (data) => {
    const b64 = data.slice(data.indexOf(";") + 1);
    if (b64 === "?" || !navigator.clipboard) return true;
    try {
      const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
      navigator.clipboard.writeText(new TextDecoder().decode(bytes)).catch(console.error);
    } catch (e) { console.error(e); }
    return true;
  });
  // nvim báo kiểu phím và tab đang xem qua title (qua được tmux): orch:<keys>:<view>.
  // keys = vim: đang ở Normal/Visual, Ctrl+V là visual block của vim. Mode khác thì trình duyệt dán.
  t.term.onTitleChange((title) => {
    const [tag, keys, view] = title.split(":");
    if (tag !== "orch") return;
    t.vimKeys = keys === "vim";
    if (view) setEditorView(t.sid, view);
  });
  t.host.addEventListener("paste", () => { t.pasted = true; }, { capture: true });
  t.term.attachCustomKeyEventHandler((e) => {
    if (!e.ctrlKey || e.altKey || e.metaKey) return true;
    const k = e.key.toLowerCase();
    if (e.shiftKey && k === "f") {        // xterm không có mã cho Ctrl+Shift+F: gửi F20, nvim đã map
      if (e.type === "keydown" && t.ws.readyState === 1) { e.preventDefault(); t.ws.send(JSON.stringify({ t: "i", d: "\x1b[34~" })); }
      return false;
    }
    if (e.shiftKey && k !== "v") return true;
    if (k === "/") {                      // bản xterm này không gửi gì cho Ctrl+/
      if (e.type === "keydown" && t.ws.readyState === 1) { e.preventDefault(); t.ws.send(JSON.stringify({ t: "i", d: "\x1f" })); }
      return false;
    }
    if (k === "v" && (e.shiftKey || !t.vimKeys)) {
      // Để trình duyệt tự dán (không cần xin quyền đọc clipboard). Không có sự kiện paste, tức phím
      // không do người thật gõ, thì mới đọc clipboard.
      if (e.type === "keydown") {
        t.pasted = false;
        setTimeout(() => {
          if (t.pasted || !navigator.clipboard) return;
          navigator.clipboard.readText().then((s) => { if (s) t.term.paste(s); }).catch(console.error);
        }, 150);
      }
      return false;
    }
    if (k === "c" && t.term.hasSelection()) {   // chữ bôi bằng Shift+kéo thuộc về xterm, nvim không thấy
      if (e.type === "keydown") {
        if (navigator.clipboard) navigator.clipboard.writeText(t.term.getSelection()).catch(console.error);
        t.term.clearSelection();
      }
      return false;
    }
    return true;
  });
}

function startTerm(t) {
  t.started = true;
  // xterm đo và vẽ ngay; font icon chưa tải xong là hình ô trống. Đợi nó, lỗi thì vẫn mở.
  if (t.key.startsWith("ed:") && document.fonts && !t.fontReady) {
    document.fonts.load('12px "Symbols Nerd Font Mono"', "\uf07b").catch(console.error).finally(() => {
      t.fontReady = true;
      if (cvTerms[t.key] === t) startTerm(t);   // card có thể đã đóng trong lúc đợi
    });
    return;
  }
  // Nền terminal đọc từ token --term-bg để đổi theme không để lại một ô lệch màu.
  const bg = getComputedStyle(document.documentElement).getPropertyValue("--term-bg").trim();
  // fontFamily: giữ NGUYÊN mặc định của xterm.js ('courier-new, courier, monospace') làm font
  // CHÍNH, chỉ nối thêm Nerd Font ở CUỐI. Lý do phải cuối: xterm.js đo bề rộng/cao một ô chữ
  // bằng font ĐẦU danh sách, nên đưa một font hẹp (Iosevka) lên đầu là đổi cả lưới terminal —
  // chữ cao hơn, hàng hở ra thành vạch ngang. Ở cuối thì trình duyệt chỉ với tới nó cho glyph mà
  // các font trước KHÔNG có, tức đúng mấy icon Nerd Font của nvim/lazygit.
  // Font đọc ở máy chạy TRÌNH DUYỆT, không phải máy chạy orchestrator.
  // scrollback 1000: TUI bận đổ đầy 5000 dòng sau vài giờ, ~10-15 MB mỗi terminal × số card × số pane.
  t.term = new Terminal({ fontSize: 12, cursorBlink: true, scrollback: 1000,
                          fontFamily: 'courier-new, courier, monospace, "Iosevka Nerd Font", '
                                      + '"Symbols Nerd Font Mono", "JetBrainsMono Nerd Font"',
                          theme: { background: bg || "#0c0e12", foreground: "#e6e8eb" } });
  // Editor: nvim là alternate screen, không có gì để cuộn; scrollback 0 cũng trả lại cột của thanh cuộn.
  if (t.key.startsWith("ed:")) t.term.options.scrollback = 0;
  t.fit = new FitAddon.FitAddon();
  t.term.loadAddon(t.fit);
  t.term.open(t.host);
  if (t.key.startsWith("ed:")) wireEditorTerm(t);
  // One PTY can have two windows on it and only one size: the one you are in sets it.
  t.term.textarea?.addEventListener("focus", () => { if (document.hasFocus()) claimTerm(t); });
  t.host.addEventListener("pointerdown", () => claimTerm(t), { capture: true });   // already focused: no focus event
  t.term.onData((d) => { if (t.ws.readyState === 1) t.ws.send(JSON.stringify({ t: "i", d })); });
  connectTerm(t);
}

// Server giữ luật một-người-ghi: run nền đang chạy (hoặc terminal mở ở tab khác) thì nó đóng WS
// bằng 4409 — đợi rồi tự nối lại, không bao giờ chạy song song.
function connectTerm(t) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const path = t.wsPath
    || `/ws/terminal?session=${encodeURIComponent(t.sid)}`
       + (t.cli ? `&cli=${encodeURIComponent(t.cli)}` : "") + (MINI ? "&mini=1" : "");
  // Reload, a CLI switch or a pinned session: restart even while another window keeps the PTY alive.
  t.ws = new WebSocket(`${proto}://${location.host}${path}${restartTerms.delete(t.key) ? "&restart=1" : ""}`);
  t.ws.binaryType = "arraybuffer";
  t.ws.onopen = () => { t.waiting = false; t.sent = ""; fitTerm(t, true, MINI && document.hasFocus() && !t.host.closest("[inert]")); t.openAt = performance.now(); t.firstAt = null; termSettle(t, 5000); };
  t.ws.onmessage = (e) => { t.term.write(typeof e.data === "string" ? e.data : new Uint8Array(e.data)); t.firstAt ??= performance.now(); termSettle(t, 150); };
  t.ws.onclose = (e) => {
    termReady(t);
    if (e.code === 4001) { scheduleRefresh(); return; }   // nvim tự thoát (:q, ZZ): card đã đóng ở server
    if (e.code === 4409) {
      if (!t.waiting) t.term.write(`\x1b[33m${e.reason || "Agent is working"}, terminal opens when it finishes…\x1b[0m\r\n`);
      t.waiting = true;
      t.retry = setTimeout(() => { if (cvTerms[t.key] === t) connectTerm(t); }, 3000);
      return;
    }
    if (e.code === 4410) {   // restarted from another window: join the new PTY
      t.retry = setTimeout(() => { if (cvTerms[t.key] === t) connectTerm(t); }, 500);
      return;
    }
    const lost = MINI ? "[disconnected — press Reconnect]" : "[disconnected — press 🔄 to reload]";
    if (t.term) t.term.write(`\r\n\x1b[31m${lost}\x1b[0m\r\n`);
    if (MINI) { t.dead = true; miniRender(); }
  };
}

// Loading screen: a terminal is ready once its output is drawn and has gone quiet, its socket closed, 600 ms
// after its first output (a working CLI redraws a spinner forever, never quiet), or 5 s after it opened (a CLI
// that prints nothing). write("") calls back after everything received so far is drawn.
// Pure: ms until ready. A 3000-line first screen is fully drawn even at 150 ms (measured, 15 agents); 600 is margin.
const settleIn = (ms, now, openAt, firstAt) => Math.min(ms, openAt + 5000 - now, firstAt == null ? ms : firstAt + 600 - now);
function termSettle(t, ms) {
  if (t.ready || !wsLoad) return;
  clearTimeout(t.readyT);
  t.readyT = setTimeout(() => { if (cvTerms[t.key] === t) t.term.write("", () => termReady(t)); },
                        settleIn(ms, performance.now(), t.openAt, t.firstAt));
}
function termReady(t) {
  if (t.ready) return;
  t.ready = true;
  clearTimeout(t.readyT);
  wsLoadTick();
}

// Cửa sổ đang ẩn (nằm trong [inert]) giữ nguyên cỡ cũ: báo PTY một cỡ mới là CLI vẽ lại cả màn.
// force = lúc socket vừa mở: card ẩn vẫn có hộp thật (xếp chồng cùng khung), cỡ đó là đúng.
function fitTerm(t, force, focus) {
  if (!t.term || !t.fit || !t.host.isConnected || !t.host.offsetWidth || !t.host.offsetHeight) return;
  if (!force && t.host.closest("[inert]")) return;
  try { t.fit.fit(); } catch { return; }
  const c = t.term.cols, r = t.term.rows;
  if (c < 2 || r < 2 || !t.ws || t.ws.readyState !== 1 || t.sent === c + "x" + r) return;
  t.sent = c + "x" + r;
  t.ws.send(JSON.stringify(focus ? { t: "r", c, r, f: 1 } : { t: "r", c, r }));
}
function claimTerm(t) { t.sent = ""; fitTerm(t, false, true); }

// Đường fit DUY NHẤT: hộp terminal đổi cỡ (resize cửa sổ, companion, cột phải, tab hiện lại)
// → fit một lần sau khi loạt thay đổi lắng xuống.
function scheduleFit(t) {
  clearTimeout(t.fitT);
  t.fitT = setTimeout(() => fitTerm(t), 80);
}
const termRO = new ResizeObserver((es) => {
  for (const e of es) for (const t of Object.values(cvTerms)) if (t.host === e.target) scheduleFit(t);
});
const fitAll = () => Object.values(cvTerms).forEach(scheduleFit);

function destroyTerm(sid) {
  const t = cvTerms[sid];
  if (!t) return;
  clearTimeout(t.retry);
  clearTimeout(t.fitT);
  termRO.unobserve(t.host);
  if (t.ws) { try { t.ws.close(); } catch { /* đã đóng */ } }
  if (t.term) t.term.dispose();
  t.host.remove();
  delete cvTerms[sid];
}

// Reload session/terminal: hủy PTY cũ, refetch data (session id có thể đã xoay sau lần resume
// trước) rồi render lại → attach phiên `claude --resume` mới. Run nền đang chạy thì server bắt đợi.
const restartTerms = new Set();
async function reconnectTerm(sid, name) {
  restartTerms.add(sid);
  destroyTerm(sid);
  await refreshAll();
}
window.reconnectTerm = reconnectTerm;

// Sau mỗi render: cắm terminal vào slot của các card 👑; hủy terminal của card không còn.
// ── Card editor (nvim trong PTY, y hệt terminal) ────────────────────────────
// Không iframe, không cổng, không tải server: nvim là TUI nên card này chỉ là một .term-slot
// nữa, nối vào /ws/editor. Nhờ vậy nó đi qua ĐÚNG đường render của card agent — không còn phải
// giữ node ngoài chu trình innerHTML như hồi iframe VS Code (bứng iframe sang cha mới là tải lại).
let editorCards = [];   // [{open, session, name, cwd, persistent}] từ /api/editor

async function openEditor(sid) {
  try {
    await api("/api/editor/open", "POST", { session: sid });
    await refreshAll();
  } catch (e) { alert("Could not open the editor: " + e); }
}
window.openEditor = openEditor;

// Mở thư mục của session bằng trình quản lý file CỦA OS. Không refreshAll: server không đổi state.
async function openFolder(sid) {
  try { await api("/api/folder/open", "POST", { session: sid }); }
  catch (e) { alert("Could not open the folder: " + e); }
}
window.openFolder = openFolder;

async function closeEditor(sid, name) {
  if (!confirm(`Close the editor for '${name}'?\n\nEvery open file closes with it, and changes `
               + `you have not saved are lost.`))
    return;
  try { await api("/api/editor/close", "POST", { session: sid }); await refreshAll(); }
  catch (e) { alert("Could not close the editor: " + e); }
}
window.closeEditor = closeEditor;

// Đổi tab = gửi một lệnh ex vào nvim ở SERVER qua RPC (:OrchFiles / :OrchGit). Không đụng gì tới
// xterm: nó vẫn attach vào đúng phiên, nvim tự vẽ lại. Tab đang sáng nằm trong edView vì canvas
// dựng lại card suốt; nvim báo lại qua title (xem wireEditorTerm), kể cả khi người dùng tự rời diff.
const edView = {};
function setEditorView(sid, view) {
  edView[sid] = view;
  const bar = document.querySelector(`.comp[data-nid="editor:${CSS.escape(sid)}"] .ed-tabs`);
  if (bar) for (const b of bar.querySelectorAll("button")) b.classList.toggle("on", b.dataset.view === view);
}

async function editorFocus(sid, win) {
  try { await api("/api/editor/focus", "POST", { session: sid, window: win }); }
  catch (e) { console.error(e); return; }
  setEditorView(sid, win);
  const t = cvTerms["ed:" + sid];
  if (t && t.term) t.term.focus();   // bấm tab xong gõ tiếp được ngay
}
window.editorFocus = editorFocus;

function editorCardHtml(st) {
  const sid = esc(st.session);
  // key riêng ("ed:") vì một session có thể mở CẢ terminal agent lẫn editor — trùng key là hai
  // card dùng chung một xterm.
  const tip = st.persistent
    ? "Closing or reloading this browser tab keeps your open files and unsaved text"
    : "tmux is not installed here: closing or reloading this browser tab ends the editor and "
      + "loses unsaved text";
  const wins = st.state ? [] : st.windows || [];
  const tabs = wins.length < 2 ? "" : `<span class="ed-tabs">` + wins.map((w) =>
    `<button class="${(edView[st.session] || "edit") === w ? "on" : ""}" data-view="${esc(w)}" onclick="editorFocus('${sid}','${esc(w)}')"
      title="${w === "git" ? "See what changed, in every git repo of this project" : "Back to the files"}"
      >${w === "git" ? "Source Control" : "Files"}</button>`).join("") + `</span>`;
  // Chưa có nvim: chữ thay cho terminal đen. "starting" chỉ kéo dài một nhịp.
  const body = st.state === "failed"
    ? `<div class="ed-status"><b>The editor could not start</b><p>${esc(st.error || "")}</p>
         <button class="secondary" onclick="openEditor('${sid}')">Try again</button></div>`
    : st.state
    ? `<div class="ed-status"><b>${st.state === "downloading" ? "Downloading the editor…" : "Starting the editor…"}</b>
         ${st.state === "downloading" ? "<p>About 12 MB, once only. It opens here by itself when ready.</p>" : ""}</div>`
    : `<div class="term-slot" data-sid="${sid}" data-key="ed:${sid}"
      data-ws="/ws/editor?session=${encodeURIComponent(st.session)}"></div>`;
  return `<div class="agent-card editor-card">
    <div class="node-head editor-head" title="${esc(tip)}">
      <span class="ed-ic">${ic("edit", "sm")}</span>${tabs}<b>${esc(st.name || '')}</b>
      <span class="cwd" title="${esc(st.cwd || '')}">${esc(st.cwd || '')}</span>
      <span class="spacer"></span>
      <button class="icon-btn" onclick="openFolder('${sid}')" title="Open this folder in your computer's file manager"
        aria-label="Open this folder in your computer's file manager">${ic("window", "sm")}</button>
      <button class="icon-btn danger" data-name="${esc(st.name || '')}" onclick="closeEditor('${sid}',this.dataset.name)"
        title="Close the editor (unsaved changes are lost)">${ic("x", "sm")}</button>
    </div>
    ${body}
  </div>`;
}

// ── Pane loading screen: first load only, until every terminal slot is ready ──
// Pure: percent never goes back and is 100 only when all are ready; 0 slots = done; cap = 10 s + 0.5 s each.
const loadCap = (n) => 10000 + 500 * n;
function loadStep(ready, total, prev, ms) {
  const pct = !total ? 100 : Math.max(prev, ready >= total ? 100 : Math.min(99, Math.round(ready / total * 100)));
  return { pct, done: pct === 100 || ms >= loadCap(total) };
}
let wsLoad = null;   // { pct, cap } while html.ws-loading covers the pane (set in its <head>)
function wsLoadTick() {
  if (!wsLoad) return;
  const ts = Object.values(cvTerms), ready = ts.filter((t) => t.ready).length, ms = performance.now();
  const { pct, done } = loadStep(ready, ts.length, wsLoad.pct, ms);
  wsLoad.pct = pct;
  $("wl-bar").style.setProperty("--p", pct / 100);
  $("wl-bar").setAttribute("aria-valuenow", pct);
  $("wl-pct").textContent = pct + "%";
  $("wl-count").textContent = `${ready} of ${ts.length} terminal${ts.length === 1 ? "" : "s"}`;
  if (done) return wsLoadEnd();
  clearTimeout(wsLoad.cap);
  wsLoad.cap = setTimeout(wsLoadTick, loadCap(ts.length) - ms);
}
function wsLoadEnd() {
  if (!wsLoad) return;
  clearTimeout(wsLoad.cap);
  wsLoad = null;
  document.documentElement.classList.remove("ws-loading");
  $("ws-detail-view").inert = false;
  $("ws-detail-view").removeAttribute("aria-busy");
  fitAll();   // fits skipped under [inert] while covered
}

// Shown terminal now, hidden ones one per idle period (they must still all open: queued signals go through them).
// xterm measures glyphs via offsetWidth, a layout of the whole page, so N terminals opened in one frame cost ~N².
let termIdle = 0;
function startTerms() {
  const todo = Object.values(cvTerms).filter((t) => !t.started && t.host.isConnected);
  for (const t of todo) if (t.host.closest(".node.shown")) startTerm(t);
  const next = todo.find((t) => !t.started);
  if (!next || termIdle) return;
  const run = () => { termIdle = 0; if (cvTerms[next.key] === next && !next.started) startTerm(next); startTerms(); };
  termIdle = wsLoad ? setTimeout(run, 0) : window.requestIdleCallback ? requestIdleCallback(run, { timeout: 300 }) : setTimeout(run, 50);
}

function attachTerms() {
  const seen = new Set();
  for (const slot of $(MINI ? "mini-term" : "world").querySelectorAll(".term-slot")) {
    // key ≠ sid: một session mở được cả terminal agent lẫn card editor, hai xterm riêng.
    const key = slot.dataset.key || slot.dataset.sid;
    const sid = slot.dataset.sid;
    seen.add(key);
    let t = cvTerms[key];
    if (!t) {
      t = cvTerms[key] = { sid, key, host: Object.assign(document.createElement("div"),
                                                         { className: "term-host" }),
                           started: false, term: null, fit: null, ws: null };
      termRO.observe(t.host);
    }
    t.cli = slot.dataset.cli || "";   // đọc TRƯỚC startTerm (rAF chạy sau vòng render này)
    t.wsPath = slot.dataset.ws || "";
    if (t.host.parentNode !== slot) slot.appendChild(t.host);
  }
  // Rule: a terminal dies only when its slot left the DOM. Hidden windows keep their slot.
  for (const key of Object.keys(cvTerms)) if (!seen.has(key)) destroyTerm(key);
  if (Object.values(cvTerms).some((t) => !t.started)) requestAnimationFrame(startTerms);
}

// Modal "Send a message" (tab Activity): chọn role, bật requires_approval / dry_run.
function fillSignalForm(sessions) {
  const sel = $("sg-to");
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = sessions.map((s) =>
    `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join("");
  if (cur && sessions.some((s) => s.name === cur)) sel.value = cur;
}

async function sendSignal() {
  const to = $("sg-to").value;
  const msg = $("sg-msg").value.trim();
  if (!to || !msg) return showMsg("sg-err", "Pick an agent and type a message.", false);
  try {
    await api("/api/signals", "POST", {
      to_role: to, message: msg, from_role: "human",
      workspace_id: currentWS || undefined,
      requires_approval: $("sg-approval").checked ? 1 : 0,
      dry_run: $("sg-dry").checked ? 1 : 0,
    });
    $("sg-msg").value = "";
    sigClose();
    toast("Message sent", `to ${to}`);
    await refreshAll();
  } catch (e) { console.error(e); showMsg("sg-err", "Could not send: " + e, false); }
}
window.sendSignal = sendSignal;

function sigOpen() {
  $("sg-err").textContent = "";
  $("sg-modal").hidden = false;
  $("sg-msg").focus();
}
function sigClose() { $("sg-modal").hidden = true; }
window.sigOpen = sigOpen; window.sigClose = sigClose;

// 1 card agent. needsYou = có signal chờ duyệt tới nó.
// MỌI card đều là card terminal: terminal nhúng thẳng trong card, action buttons xếp dọc ở cột
// trái, kéo giãn được. Không còn dạng headless và không còn nút bật/tắt — một agent mà không gõ
// thẳng vào được thì lần nào cũng phải bật terminal lên trước đã.
function agentCard(s, needsYou) {
  const id = encodeURIComponent(s.id);
  const cls = `st-${esc(s.status)}${needsYou ? " needs-you" : ""}`;

  {
    // Chọn CLI cho terminal. CLI trùng engine của session = resume đúng phiên đó; CLI khác =
    // phiên MỚI trong cùng cwd (nhãn nói rõ để không tưởng mất ngữ cảnh vì lỗi).
    const eng = engineOfModel(s.model);
    const cli = termCli[s.name] || eng;
    const opts = { claude: `<option value="claude"${cli === "claude" ? " selected" : ""}>claude</option>`,
                   agy: `<option value="agy"${cli === "agy" ? " selected" : ""}>agy</option>` };
    const cliSel = `<select class="mini cli-sel" aria-label="CLI in this terminal: ${cli}"
      title="This terminal runs ${cli}. Click to change it${cli === eng ? "" : ` (this agent's own CLI is ${eng})`}."
      data-name="${esc(s.name)}" onchange="setTermCli('${esc(s.id)}',this.dataset.name, this.value)">
      ${Object.entries(opts).map(([c, o]) => c === eng ? o : `<optgroup label="Opens a new session">${o}</optgroup>`).join("")}
    </select>`;
    // Ghim PHIÊN để chat tiếp: mọi transcript của CLI này trong cwd của session, mới nhất trên
    // cùng. Danh sách chỉ nạp khi mở select (xem fillTermSessions). Ghim ăn cho cả run headless.
    // Nằm trên HEADER chứ không ở cột trái 46px: cột đó chỉ đủ chỗ cho 8 ký tự đầu của id, mà
    // nhìn 8 ký tự hex thì không biết mình đang ở phiên nào — thứ cần đọc là câu đã gõ trong đó.
    // Liệt kê theo CLI đang chọn ở terminal, và gửi kèm CLI đó khi ghim: mỗi CLI chỉ mở được
    // transcript do chính nó tạo, nên danh sách và bên nhận phải cùng một CLI. Ghim hội thoại của
    // CLI khác engine card thì terminal vào đúng hội thoại, còn run nền rơi về session của card.
    const psid = s.resume_id || "";
    if (psid) ensureResumeTitles(s.id, s.cwd || "", cli);
    const plabel = resumeLabel(psid, s.name);
    const sidSel = `<select class="mini sid-sel" title="Which past ${cli} session this card resumes. Lists every ${cli} session recorded in this folder${cli === eng ? " — terminal AND background runs" : ` — the terminal opens it with ${cli}, but background runs (engine: ${eng}) fall back to this card's own session`}"
      onmousedown="fillTermSessions(this,'${esc(s.id)}','${cli}')"
      data-name="${esc(s.name)}" onchange="setTermSid('${esc(s.id)}',this.dataset.name, this.value, '${cli}')">
      <option value="${esc(psid)}" title="${esc(plabel)}">${esc(plabel)}</option>
    </select>`;
    // Terminal đang ở CLI khác engine card VÀ đã ghim một hội thoại → mời kéo engine theo, không
    // thì run nền mãi mãi ở một hội thoại khác cái mình đang nhìn. Chưa ghim gì thì không mời:
    // backend cũng sẽ từ chối, vì CLI mới chẳng có hội thoại nào mang id của card.
    const adopt = cli !== eng && psid
      ? `<button class="warn cli-adopt" data-name="${esc(s.name)}" onclick="adoptCli('${esc(s.id)}',this.dataset.name,'${cli}')"
          title="Background runs use engine '${eng}', so they cannot open this ${cli} conversation —
            they fall back to this card's own session. Switch the card's model to ${cli} and they
            run in the same conversation as the terminal.">${CLI_ICON[cli]} runs too</button>`
      : "";
    const head = `<div class="node-head">
      <span class="status-dot dot-${esc(s.status)}"></span>
      <b title="${esc(s.name)} — double-click to rename">${esc(s.name)}</b>
      ${needsYou ? NEEDS_BADGE : ""}
      ${crewBadge(s) || (s.subtasks?.total ? `<span class="role-badge" title="Delegates work to sub-agents">director</span>` : "")}
      ${meterHtml(s)}
      ${queueBadge(s)}
      <span class="spacer"></span>
      ${adopt}
      ${sidSel}
      <span class="node-meta">${esc(modelLabel(s.model))} · ${esc(s.effort || DEFAULT_EFFORT)}</span>
    </div>`;
    return `<div class="agent-card orch-term ${cls}" data-sid="${esc(s.id)}">
      ${head}
      <div class="orch-body">
        <div class="orch-side">
          ${quickBtns(s, id)}
          ${cliSel}
          <button class="icon-btn" data-name="${esc(s.name)}" onclick="reconnectTerm('${esc(s.id)}',this.dataset.name)"
            title="Reload the session/terminal (restarts the selected CLI)">${ic("refresh", "sm")}</button>
        </div>
        <div class="term-slot" data-sid="${esc(s.id)}" data-key="${esc(s.id)}" data-cli="${cli}"></div>
      </div>
    </div>`;
  }
}

// What the terminal header says about its agent, shared with the Librarian page.
const NEEDS_BADGE = `<span class="needs-badge">needs you</span>`;
const queueBadge = (s) => s.term_queue ? `<span class="needs-badge" title="Signals wait for the open terminal to finish its turn, then are typed in one at a time">${s.term_queue} message${s.term_queue > 1 ? "s" : ""} waiting</span>` : "";

// Nút quick trên card: các thao tác hay dùng nhất, xếp dọc ở cột trái của card.
// Phần còn lại (model, effort, context, xoá…) ở inspector — nhồi hết vào card thì
// 5 agent = 45 control cùng lúc trên canvas, mắt không biết nhìn đâu.
function quickBtns(s, id) {
  const b = [];
  // class GHÉP một lần ở đây: nhét thêm attribute class thứ hai vào chuỗi HTML thì parser
  // lấy cái đầu và bỏ im cái sau — nút danger sẽ mất màu đỏ mà không ai thấy sai ở đâu.
  const btn = (extra, title, onclick, inner) =>
    `<button class="icon-btn ${extra}" title="${title}" data-name="${esc(s.name)}" onclick="${onclick}">${inner}</button>`;

  b.push(s.status === "paused" || s.status === "stopped"
    ? btn("", "Resume", `act('/api/sessions/${id}/resume')`, ic("play", "sm"))
    : btn("", "Pause", `act('/api/sessions/${id}/pause')`, ic("pause", "sm")));
  if (s.status === "running")
    b.push(btn("danger", "Kill the running job (stops a runaway)",
      `if(confirm('Kill the running job on '+this.dataset.name+'? The run is marked failed and is not retried.'))act('/api/sessions/${id}/kill')`,
      ic("stop", "sm")));
  if (s.daily_blocked)
    b.push(btn("warn", `Daily run limit hit — allow ${DAILY_STEP} more`,
      `allowMore('${id}',this.dataset.name)`, "+" + DAILY_STEP));
  // SKILL của vai thiếu ở root của một CLI nào đó (vd .agents thêm sau khi card ra đời) →
  // CLI đó chạy trong cwd này mà không có playbook. act() tự refresh nên nút biến mất khi xong.
  if (s.skill_missing?.length)
    b.push(btn("warn", `SKILL missing in ${s.skill_missing.join(", ")} — copy it from .claude`,
      `act('/api/sessions/${id}/skill/sync')`, ic("book", "sm")));
  if ((s.cwd || "").trim())
    b.push(btn("", "Edit this project's files", `openEditor('${id}')`, ic("edit", "sm")));
  return b.join("");
}

// ── Inspector: mọi thứ về agent đang chọn ───────────────────────────────────
// Chọn card = mở panel bên phải. Trước đây các control này nằm hết trên card; canvas
// đông agent là thành một bức tường nút.
let selSid = null;

// Chọn agent (null/không còn = agent đầu tiên). 
function selectNode(sid) {
  const ids = (cvLast.sessions || []).map((s) => s.id);
  selSid = ids.includes(sid) ? sid : ids[0] || null;
  if (selSid) {
    cvSave({ sel: selSid });
  }
  renderInspector();
  markSelection();
  renderSigMap();
}
window.selectNode = selectNode;

// Bố cục, KHÔNG render lại: cửa sổ nào hiện, cửa sổ nào ẩn. Ẩn = visibility:hidden + inert (không
// nhận phím, Tab không tới), vẫn nằm trong DOM với hộp thật nên terminal không bị fit về 0×0.
function markSelection() {
  const world = $("world");
  for (const el of world.querySelectorAll(".node")) {
    const sid = el.dataset.nid.slice(2), shown = sid === selSid;
    el.classList.toggle("sel", sid === selSid);
    el.classList.toggle("shown", shown);
    el.inert = !shown;
    const comps = [...el.querySelectorAll(".comp")];
    for (const c of comps) c.classList.add("on");
  }
  for (const r of $("win-list").querySelectorAll(".win-row, .win-comp")) {
    const [kind, sid] = [r.dataset.nid.split(":")[0], r.dataset.nid.slice(r.dataset.nid.indexOf(":") + 1)];
    const on = sid === selSid && (kind === "s" || world.querySelector(`.comp.on[data-nid="${CSS.escape(r.dataset.nid)}"]`));
    r.classList.toggle("on", !!on);
    if (kind === "s" && on) r.setAttribute("aria-current", "true"); else r.removeAttribute("aria-current");
  }
  startTerms();   // a card shown before its turn in the queue opens its terminal now
  fitAll();
}

// Ngân sách ping-pong của vai này với từng peer (backend gửi kèm trong /api/sessions).
// CHỈ hiện cặp đã trao đổi trong chu kỳ hiện tại — cặp 0 lượt là nhiễu, mỗi agent sẽ ra
// N-1 dòng vô nghĩa. Không có nút reset: bộ đếm tự mở lại, phần hint nói rõ bằng cách nào.
function pairBudget(s) {
  const pairs = s.pairs || [];
  if (!pairs.length) return "";
  const rows = pairs.map((p) => {
    const cls = p.n >= PAIR_CAP ? " hit" : p.n >= PAIR_CAP - 1 ? " warn" : "";
    return `<div class="insp-pair">
      <span class="peer" title="${esc(p.peer)}">↔ ${esc(p.peer)}</span>
      <span class="num${cls}">${p.n}/${PAIR_CAP}</span>
    </div>`;
  }).join("");
  const spent = pairs.some((p) => p.n >= PAIR_CAP);
  return `
    <div class="insp-sec" data-st="insp-pairs">
      <h4>Signal budget</h4>
      ${rows}
      <details class="insp-help"><summary>${spent
        ? "Out of turns: it reports to you instead" : "Resets when you give either side new work"}</summary>
        <div>New work is a message from the Activity tab, or a line typed in either agent's terminal.
          The count also resets after ${windowLabel()} of silence.</div></details>
    </div>`;
}

// Đọc từ /health thay vì ghi cứng "an hour": đổi ORCH_PAIR_SIGNAL_WINDOW_MIN mà hint vẫn nói
// 60 phút là dạy người dùng một điều sai.
function windowLabel() {
  const m = Math.round(PAIR_WINDOW_MIN);
  if (m < 60) return `${m} minutes`;
  const h = m / 60;
  return h === 1 ? "an hour" : `${Number.isInteger(h) ? h : h.toFixed(1)} hours`;
}

// Mục "Workspace" trong inspector: chuyển agent sang nhóm khác để nó signal được với nhóm đó.
function wsMove(s) {
  const others = WORKSPACES.filter((w) => w.id !== (s.workspace_id || "default") && w.status === "active");
  if (!others.length) return "";
  const id = encodeURIComponent(s.id);
  return `<div class="insp-sec" data-st="insp-ws">
    <h4>Workspace</h4>
    <select data-name="${esc(s.name)}" onchange="moveWorkspace('${id}',this.dataset.name, this.value, this.options[this.selectedIndex].text)"
      title="Move this agent so it can signal the agents in another workspace">
      <option value="">${esc(wsLabel(s.workspace_id))} — move to…</option>
      ${others.map((w) => `<option value="${esc(w.id)}">${esc(w.name || w.id)}</option>`).join("")}
    </select>
  </div>`;
}

const wsLabel = (id) => (WORKSPACES.find((w) => w.id === id) || {}).name || id || "default";

// Dọn dẹp phiên CLI của thư mục này. Danh sách nằm ở INSPECTOR chứ không ở ô chọn phiên trên
// header: <option> không chứa được nút, và chọn một dòng trong ô đó = GHIM nó — bấm để xoá mà
// lại đổi luôn phiên card đang chat là hai việc khác nhau dính vào một cú click.
// Quét transcript là việc của đĩa nên chỉ chạy khi người dùng bấm, không theo mỗi lần render.
function sessCleanup(s, cli) {
  const rows = sessCache[sessKey(s.cwd || "", cli)];
  const head = `<div class="insp-sec" data-st="insp-sess"><h4>${cli} sessions in this folder</h4>`;
  if (!(s.cwd || "").trim())
    return head + `<div class="hint">This agent has no working folder, so there is nothing to
      list.</div></div>`;
  if (!rows)
    return head + `<button class="secondary" onclick="showCliSessions('${esc(s.id)}','${cli}')"
      >${ic("doc", "sm")} List them</button></div>`;
  if (!rows.length)
    return head + `<div class="hint">Nothing recorded in this folder yet.</div></div>`;
  return head + rows.map((x) => {
    const mine = x.id === s.id, pinned = x.id === (s.resume_id || "");
    const why = mine ? "this card's own session" : pinned ? "this card resumes it" : "";
    return `<div class="sess-row">
      <span class="sess-when">${esc(x.ts.slice(5))}</span>
      <span class="sess-title" title="${esc(x.preview || x.id)}">${esc(x.preview || x.id.slice(0, 8))}</span>
      ${why
        ? `<span class="sess-keep" title="${esc(why)}">in use</span>`
        : `<button class="icon-btn danger" title="Delete this session's transcript"
             onclick="deleteCliSession('${esc(s.id)}','${cli}','${esc(x.id)}')">${ic("trash", "sm")}</button>`}
    </div>`;
  }).join("") + `</div>`;
}

async function showCliSessions(sid, cli) {
  const s = (cvLast.sessions || []).find((x) => x.id === sid);
  if (!s) return;
  try { await loadCliSessions(sid, s.cwd || "", cli, true); }
  catch (e) { alert("Could not list the sessions: " + e); return; }
  renderCanvas(cvLast.sessions, cvLast.signals);   // cache vừa đổi → nhãn, ô chọn phiên và inspector theo ngay
}
window.showCliSessions = showCliSessions;

// Xoá transcript của MỘT phiên. Backend từ chối phiên đang có card dùng, nên ở đây chỉ cần nói
// rõ cái gì mất và cái gì KHÔNG mất — prompt đã gõ vẫn nằm trong history của chính CLI đó.
async function deleteCliSession(sid, cli, id) {
  const s = (cvLast.sessions || []).find((x) => x.id === sid);
  if (!s) return;
  const title = resumeTitle[id] || id;
  if (!confirm(`Delete this ${cli} session?\n\n${title}\n\nIts transcript file is removed for `
      + `good — the conversation cannot be resumed again. What you typed still stays in ${cli}'s `
      + `own history file, which is not keyed by session and cannot be cleaned up from here.`))
    return;
  try { await api("/api/cli-sessions/delete", "POST", { session: sid, cli, id }); }
  catch (e) {
    let msg = String(e);
    try { const j = JSON.parse(e); if (j && j.error) msg = j.error; } catch (_) {}
    alert("Could not delete that session: " + msg);
    return;
  }
  await showCliSessions(sid, cli);   // nạp lại: dòng vừa xoá phải biến mất khỏi cả ô chọn phiên
}
window.deleteCliSession = deleteCliSession;

// Tab đang mở trong inspector. Biến module chứ không đọc từ DOM: renderInspector chạy lại mỗi lượt
// refresh, đọc lại DOM là lần nào cũng về Overview.
let inspTabSel = "overview";
const INSP_TABS = ["overview", "settings"];
function inspTab(name) {
  inspTabSel = INSP_TABS.includes(name) ? name : "overview";
  renderInspector();
  // Hoạt ảnh gắn vào khung (không bị dựng lại) và chỉ ở đây: refresh dữ liệu không bao giờ phát lại nó.
  const box = $("insp-body");
  box.scrollTop = 0;
  box.classList.remove("swap");
  void box.offsetWidth;
  box.classList.add("swap");
}
window.inspTab = inspTab;

function renderInspector() {
  const box = $("inspector");
  if (!box) return;
  const s = (cvLast.sessions || []).find((x) => x.id === selSid);
  if (!s) { box.hidden = true; selSid = null; return; }   // session vừa bị xoá/unregister
  box.hidden = false;
  $("insp-dot").className = "status-dot dot-" + esc(s.status);
  $("insp-name").textContent = s.name;
  $("insp-name").title = s.name;
  // Hai phần: thư mục cha co lại (…), tên thư mục cuối luôn đọc được.
  const [, dir, last] = (s.cwd || "").match(/^(.*?)([\\/]?[^\\/]+[\\/]*)$/) || ["", "", s.cwd || "no working folder"];
  smPut("insp-path", `<span class="p-dir">${esc(dir)}</span><span class="p-end">${esc(last)}</span>`);
  $("insp-path").title = s.cwd || "";
  for (const t of INSP_TABS) {
    $("insp-tab-" + t).classList.toggle("on", t === inspTabSel);
    $("insp-tab-" + t).setAttribute("aria-selected", t === inspTabSel);
  }

  const id = encodeURIComponent(s.id);
  const engine = engineOfModel(s.model);
  // Mức hiện ra bám theo model của CHÍNH session này — gpt-5.5 không có 'max', đừng mời chọn.
  const effortSel = `<select onchange="setEffort('${id}', this.value)">`
    + effortOptsFor(s.model).map((e) =>
        `<option value="${e}"${e === (s.effort || "") ? " selected" : ""}>${e || "default (" + DEFAULT_EFFORT + ")"}</option>`).join("")
    + `</select>`;
  const pct = s.daily_limit ? Math.min(100, Math.round(100 * s.used_today / s.daily_limit)) : 0;
  const limit = s.daily_limit
    ? `<div class="insp-bar-head"><span>Runs today</span>
         <span class="${s.daily_blocked ? "day-hit" : "day-ok"} num">${s.used_today} / ${s.daily_limit}</span></div>
       <div class="insp-bar${s.daily_blocked ? " hit" : ""}"><div style="width:${pct}%"></div></div>`
      + (s.daily_blocked
          ? `<button class="warn" data-name="${esc(s.name)}" onclick="allowMore('${id}',this.dataset.name)">Allow +${DAILY_STEP}</button>` : "")
    : `<div class="insp-bar-head"><span>Runs today</span><span class="num">${s.used_today || 0} · no limit</span></div>`;
  // Run đang chạy của agent này, nếu nó nằm trong trang đầu audit log (dữ liệu đã có sẵn).
  const run = s.status === "running" && cvRuns.find((r) => r.session_id === s.id && r.status === "running");
  // Tiêu đề = tin nhắn của signal đang xử lý (prompt của run mở đầu bằng khung vai, đọc không ra).
  const sig = run && (cvLast.signals || []).find((sg) => sg.id === run.signal_id);
  const title = sig ? sig.message.split("\n")[0] : run ? (run.prompt || "").split("\n")[0] || "Run #" + run.id : "";
  const now = s.status !== "running" ? "" : `<div class="insp-now" data-st="insp-now">
      <div class="insp-now-h">Working now <span>${run ? fmtAge(secsSince(run.started_at)) : ""}</span></div>
      <div class="insp-now-t" title="${esc(title)}">${esc(title || "A run is in progress")}</div>
      ${run ? `<button class="secondary" onclick="openRun(${run.id})">${ic("doc", "sm")} Watch run #${run.id}</button>` : ""}
    </div>`;

  const tabs = {
    overview: () => `
    <div class="insp-sec">
      <div class="insp-row chips">
        ${engine === "codex"
          ? `<span class="eng-chip" title="Codex support was removed. Pick a Claude or Gemini model below, or unregister this agent.">codex · removed</span>`
          : `<span class="eng-chip eng-${esc(engine)}">${esc(engine)}</span>`}
        ${badge(s.status, STATUS_BADGE[s.status] || "b-gray")}
      </div>
    </div>
    ${now}
    <div class="insp-sec" data-st="insp-brain">
      <div class="insp-brain" role="group" aria-label="Model and effort">
        <label>Model ${modelSel(s, id)}</label>
        <label>Effort ${effortSel}</label>
      </div>
    </div>
    <div class="insp-sec" data-st="insp-limit">${limit}</div>
    <div class="insp-acts" data-st="insp-acts" role="group" aria-label="Runs and playbook">
      <button class="secondary" onclick="openSessionRun('${esc(s.id)}')">${ic("clock", "sm")} Latest run</button>
      <button class="secondary" data-name="${esc(s.name)}" onclick="viewCompact('${id}',this.dataset.name)"
        title="What this agent kept when its context was last compacted, and its playbook">${ic("doc", "sm")} Context summary</button>
      ${s.team ? "" : `<button class="secondary" data-name="${esc(s.name)}" onclick="pbOpen('${id}',this.dataset.name)"
        title="Rewrite this playbook from the current role template, keeping what the agent wrote">${ic("refresh", "sm")} Update playbook</button>`}
    </div>
${pairBudget(s)}
${inspTeamSec(s)}`,
    settings: () => `
    ${wsMove(s)}
    ${sessCleanup(s, CLI_ICON[engine] ? engine : "claude")}
    <div class="insp-sec insp-danger" data-st="insp-danger">
      <h4>Danger zone</h4>
      <button class="danger" data-name="${esc(s.name)}" onclick="if(confirm('Remove session '+this.dataset.name+' from Donezo?\\n\\nRuns, signals and audit records are kept.\\n\\nThe transcript belongs to the CLI, so it stays on this computer: Donezo cannot delete it.'))act('/api/sessions/${id}/unregister')">
        ${ic("back", "sm")} Unregister</button>
      <div class="hint">Its runs, signals and audit records are kept.</div>
    </div>`,
  };
  keepOpen($("insp-body"), () => { $("insp-body").innerHTML = tabs[inspTabSel](); });
}

let cvRuns = [];      // trang đầu của audit log — "Working now" ở inspector đọc run đang chạy từ đây
let cvLast = { sessions: [], signals: [] };  // data mới nhất (re-render cục bộ không cần fetch)

// Signal pending chờ duyệt → card đích sáng "NEEDS YOU" (kiểu nodeterm). Strip chú ý dùng
// chung hàm này để hai nơi không bao giờ đếm lệch nhau.
const waitingApproval = (signals) => (signals || []).filter((s) => s.requires_approval && s.status === "pending");
const needsYou = (signals) => new Set(waitingApproval(signals).map((s) => s.to_session));

const ago = (iso) => { const t = secsSince(iso);
  return t < 60 ? "now" : t < 3600 ? Math.floor(t / 60) + "m" : t < 86400 ? Math.floor(t / 3600) + "h" : Math.floor(t / 86400) + "d"; };

// Strip ngay dưới pane bar: mọi thứ đang đợi người dùng, khỏi phải lục tab Activity.
// Signal chỉ lấy từ trang đầu của queue (cùng dữ liệu với badge trên card).
function renderAttn(sessions, signals) {
  const box = $("attn");
  const nameOf = (ref) => (sessions.find((x) => x.id === ref || x.name === ref) || {}).name || ref || "you";
  const sigs = waitingApproval(signals);
  // "Needs you" của một agent CHÍNH LÀ signal chờ duyệt gửi tới nó — đếm signal thôi, không đếm đôi.
  const n = sigs.length;
  box.hidden = !n;
  if (!n) { box.innerHTML = ""; return; }
  box.innerHTML = `<span class="attn-n">${ic("bell", "sm")} ${n} need${n === 1 ? "s" : ""} you</span>`
    + sigs.map((sg) => {
      const to = sessions.find((x) => x.id === sg.to_session || x.name === sg.to_session);
      return `<span class="attn-item" data-sig="${sg.id}">
        <b>${esc(nameOf(sg.from_session))} → ${esc(nameOf(sg.to_session))}:</b>
        <span class="attn-msg" title="${esc(sg.message)}">${esc(sg.message)}</span>
        <span class="attn-age">· ${ago(sg.created_at)}</span>
        <button class="attn-ok" onclick="act('/api/signals/${sg.id}/approve')">Approve</button>
        <button class="secondary" onclick="act('/api/signals/${sg.id}/deny')">Deny</button>
        ${to ? `<button class="attn-show" onclick="switchTab('agents'); focusNode('s:${esc(to.id)}')">Show</button>` : ""}</span>`;
    }).join("");
}

// Signal map: ai đang nhắn ai. Một hàm vẽ cho cả bản nhỏ ở cột phải lẫn bản lớn trong dialog.
// Mũi tên = cặp agent có signal đang đi (queued/approved/processing) hoặc chờ người dùng duyệt;
// nhiều signal cùng cặp gộp một mũi tên, chờ duyệt thắng. Đầu kia không phải agent (user, team) → bỏ.
function sigEdges(sessions, signals) {
  const byId = {}, byName = {};
  for (const s of sessions) { byId[s.id] = s.id; byName[s.name] = s.id; }
  const pair = new Map();
  for (const sg of signals || []) {
    const from = byId[sg.from_session] || byName[sg.from_session];
    const to = byId[sg.to_session] || byName[sg.to_session];
    if (!from || !to || from === to) continue;
    const cls = sg.requires_approval && sg.status === "pending" ? "wait"
      : ["pending", "approved", "processing"].includes(sg.status) ? "run" : null;
    if (cls && (!pair.has(from + ">" + to) || cls === "wait")) pair.set(from + ">" + to, { from, to, cls });
  }
  return [...pair.values()];
}

function sigMapSvg(sessions, edges, big) {
  const [W, H, rx, ry, r] = big ? [600, 360, 230, 135, 11] : [300, 124, 104, 40, 6];
  const n = sessions.length, pos = {}, sfx = big ? "b" : "s";
  sessions.forEach((s, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / n;   // thứ tự danh sách: vị trí không nhảy giữa các lần refresh
    pos[s.id] = [W / 2 + rx * Math.cos(a), H / 2 + ry * Math.sin(a)];
  });
  const lines = edges.map((e) => {
    const [x1, y1] = pos[e.from], [x2, y2] = pos[e.to], d = Math.hypot(x2 - x1, y2 - y1) || 1;
    const ux = (x2 - x1) / d, uy = (y2 - y1) / d, o = big ? 5 : 3;   // lệch sang phải: A→B và B→A không chồng nhau
    const p = (x, y, k) => [(x + ux * k - uy * o).toFixed(1), (y + uy * k + ux * o).toFixed(1)];
    const [ax, ay] = p(x1, y1, r + 3), [bx, by] = p(x2, y2, -(r + 4));
    return `<line class="sm-e ${e.cls}" data-pair="${esc(e.from)}>${esc(e.to)}" x1="${ax}" y1="${ay}" x2="${bx}" y2="${by}"
      marker-end="url(#sm-${e.cls}-${sfx})"/>`;
  }).join("");
  const dots = sessions.map((s) => {
    const [x, y] = pos[s.id], name = s.name || s.id, short = name.length > 14 ? name.slice(0, 13) + "…" : name;
    const ly = y < H / 2 ? y - r - 6 : y + r + (big ? 16 : 13);
    return `<g class="sm-n${s.id === selSid ? " sel" : ""}" data-sid="${esc(s.id)}"${big
      ? ` role="button" tabindex="0" aria-label="Show ${esc(name)}"` : ""}>
      <title>${esc(name)} · ${esc(s.status || "")}</title>
      ${s.id === selSid ? `<circle class="sm-ring" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r + 4}"/>` : ""}
      <circle class="sm-dot st-${esc(s.status)}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r}"/>
      <text x="${x.toFixed(1)}" y="${ly.toFixed(1)}">${esc(big ? name : short)}</text></g>`;
  }).join("");
  const mk = (c) => `<marker id="sm-${c}-${sfx}" class="sm-m ${c}" viewBox="0 0 10 10" refX="8" refY="5"
    markerWidth="${big ? 7 : 5}" markerHeight="${big ? 7 : 5}" orient="auto"><path d="M0 0L10 5L0 10z"/></marker>`;
  return `<svg class="sm-svg" viewBox="0 0 ${W} ${H}" aria-hidden="${!big}" focusable="false">
    <defs>${mk("run")}${mk("wait")}</defs>${lines}${dots}</svg>`;
}

let smKey = {};   // khung → chuỗi đã vẽ: giống thì không đụng DOM, hoạt ảnh mũi tên không chạy lại
function smPut(id, html) { if (smKey[id] !== html) { smKey[id] = html; $(id).innerHTML = html; } }

function renderSigMap() {
  const { sessions = [], signals = [] } = cvLast;
  const sec = $("sm-sec");
  sec.hidden = sessions.length < 2;
  if (sec.hidden) { if (!$("sm-modal").hidden) smClose(false); return; }
  const edges = sigEdges(sessions, signals), n = edges.length;
  $("sm-n").textContent = n;
  $("sm-n").title = `${n} link${n === 1 ? "" : "s"}: agents with a message on its way`;
  smPut("sig-map", sigMapSvg(sessions, edges, false));
  if ($("sm-modal").hidden) return;
  smPut("sm-big", sigMapSvg(sessions, edges, true));
}

function smOpen() {
  $("sm-modal").hidden = false;
  renderSigMap();
  $("sm-close").focus();
}
function smClose(back = true) {
  $("sm-modal").hidden = true;
  smKey["sm-big"] = null;
  if (back) $("sig-map").focus();
}
// Dialog: bấm chấm agent = đóng rồi hiện cửa sổ agent đó; Tab quẩn trong dialog.
function smModalEvent(e) {
  const t = e.target.closest("[data-sid]");
  if (e.type === "keydown" && e.key === "Tab") {
    const f = [...$("sm-modal").querySelectorAll("button, [tabindex='0']")];
    const i = f.indexOf(document.activeElement), j = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i + 1) % f.length;
    e.preventDefault(); f[j].focus();
  } else if (t && (e.type === "click" || e.key === "Enter" || e.key === " ")) {
    e.preventDefault();
    smClose(false);
    focusNode("s:" + t.dataset.sid);
  }
}
window.smOpen = smOpen; window.smClose = smClose; window.smModalEvent = smModalEvent;

let worldHtml = "";   // các card đã vẽ: giống hệt thì để nguyên DOM (terminal, focus, chấm nhấp nháy không bị dựng lại)
function renderCanvas(sessions, signals) {
  cvLast = { sessions, signals };
  const world = $("world");
  $("cv-empty").hidden = sessions.length > 0;
  const needs = needsYou(signals);
  const st = cvLoad();
  // CHỈ card của workspace NÀY: /api/editor trả mọi card đang mở của cả orchestrator. Không lọc là
  // lộ cây mã nguồn sang workspace khác.
  const myEditors = editorCards.filter((c) => sessions.some((s) => s.id === c.session));
  if (!sessions.some((s) => s.id === selSid))
    selSid = (sessions.find((s) => s.id === st.sel) || sessions[0] || {}).id || null;
  // innerHTML rebuild detach t.host → textarea của xterm bị BLUR. Nhớ terminal đang giữ focus để
  // trả lại sau khi attach (SSE re-render rất thường xuyên khi worker đang chạy).
  const focusSid = Object.keys(cvTerms).find((sid) =>
    cvTerms[sid].host.contains(document.activeElement)) || null;
  const splitFocus = document.activeElement && document.activeElement.classList.contains("split");
  if (!splitDrag) setSplit(st.split ?? 50);   // giữa lúc kéo: giữ giá trị đang kéo, đừng nạp lại từ store
  // MỌI session đều có card + .term-slot, kể cả card đang ẩn: slot rời DOM là attachTerms hủy terminal.
  const html = sessions.map((s) => {
    const comps = myEditors.filter((c) => c.session === s.id).map((c) =>
      `<div class="comp" data-nid="editor:${esc(c.session)}">${editorCardHtml(c)}</div>`);
    return `<div class="node${comps.length ? " has-comp" : ""}" data-nid="s:${esc(s.id)}">`
      + (comps.length ? splitHtml() : "") + agentCard(s, needs.has(s.id))
      + (comps.length ? `<div class="comps">${comps.join("")}</div>` : "")
      + `</div>`;
  }).join("");
  if (html !== worldHtml) {
    world.replaceChildren();
    world.insertAdjacentHTML("afterbegin", worldHtml = html);
  }
  renderWinList();
  renderSigMap();
  renderInspector();   // dữ liệu vừa đổi → panel bên phải phải theo
  markSelection();     // innerHTML rebuild xoá .sel/.shown/inert, gắn lại TRƯỚC khi terminal khởi động
  attachTerms();
  if (splitFocus) world.querySelector(".node.shown > .split")?.focus();
  if (focusSid && cvTerms[focusSid])
    requestAnimationFrame(() => { const t = cvTerms[focusSid]; if (t && t.term) t.term.focus(); });
}

// Vạch chia terminal | editor: MỘT con số % cho cả workspace, đặt thành --split trên #world (không bị
// dựng lại), nên refresh giữa lúc kéo không đụng tới. Terminal tự fit qua ResizeObserver → scheduleFit.
const SIDE_MIN_PX = 280;
let splitPct = 50, splitDrag = null;
function splitRange() {
  const w = $("world").clientWidth;   // 0 = tab Agents đang ẩn: đừng kẹp, CSS clamp lo phần px
  const lo = w ? Math.min(50, SIDE_MIN_PX / w * 100) : 0;
  return [lo, 100 - lo];
}
function setSplit(pct) {
  const [lo, hi] = splitRange();
  splitPct = Math.round(Math.min(hi, Math.max(lo, pct)) * 10) / 10;
  $("world").style.setProperty("--split", splitPct + "%");
  for (const d of $("world").querySelectorAll(".split")) d.setAttribute("aria-valuenow", Math.round(splitPct));
}
function splitHtml() {
  const [lo, hi] = splitRange();
  return `<div class="split" role="separator" tabindex="0" aria-orientation="vertical"
    aria-label="Resize terminal and side card" aria-valuemin="${Math.round(lo)}" aria-valuemax="${Math.round(hi)}"
    aria-valuenow="${Math.round(splitPct)}" title="Drag to resize · double-click for half and half"></div>`;
}
function splitInit(world) {
  // Capture trên #world, không trên .split: refresh thay .split giữa lúc kéo, capture trên nó sẽ mất.
  world.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || !e.target.classList.contains("split")) return;
    splitDrag = { id: e.pointerId, left: world.getBoundingClientRect().left };
    world.setPointerCapture(e.pointerId);
    document.body.classList.add("split-drag");
  });
  world.addEventListener("pointermove", (e) => {
    if (!splitDrag || e.pointerId !== splitDrag.id) return;
    setSplit((e.clientX - splitDrag.left) / (world.clientWidth || 1) * 100);
  });
  const end = (e) => {
    if (!splitDrag || e.pointerId !== splitDrag.id) return;
    splitDrag = null;
    document.body.classList.remove("split-drag");
    cvSave({ split: splitPct });
  };
  world.addEventListener("pointerup", end);
  world.addEventListener("pointercancel", end);
  world.addEventListener("lostpointercapture", end);
  world.addEventListener("keydown", (e) => {
    if (!e.target.classList.contains("split")) return;
    const step = { ArrowLeft: -5, ArrowRight: 5 }[e.key];
    if (step === undefined && e.key !== "Home") return;
    e.preventDefault();
    setSplit(step === undefined ? 50 : splitPct + step);
    cvSave({ split: splitPct });
  });
  world.addEventListener("dblclick", (e) => {
    // capture trên #world → dblclick có target là #world, nên hỏi chỗ con trỏ đứng
    if (!document.elementFromPoint(e.clientX, e.clientY)?.classList.contains("split")) return;
    setSplit(50);
    cvSave({ split: splitPct });
  });
}

// Gắn 1 lần lúc load. #world không bị dựng lại, chỉ con của nó, nên listener ủy quyền ở đây.
function cvInit() {
  const world = $("world");
  splitInit(world);
  // Bấm vào card (header hay thân) = chọn agent đó. Nút/ô chọn bên trong tự lo việc của nó.
  world.addEventListener("click", (e) => {
    if (e.target.closest("button, select, input, textarea, option")) return;
    const card = e.target.closest(".agent-card[data-sid]");
    if (card) noteAgent(card.dataset.sid);
    if (card && card.dataset.sid !== selSid) selectNode(card.dataset.sid);
  });
  world.addEventListener("dblclick", (e) => {
    const card = e.target.closest(".node-head > b") && e.target.closest(".agent-card[data-sid]");
    if (card) renameCard(card.dataset.sid);
  });
}

// ── Spawn form: picker dạng card (workspace / template / model) + duyệt thư mục ──

// Model chia theo engine — mỗi tab 1 engine.
// Tiền tố 'agy:' = engine Antigravity CLI. BẮT BUỘC có tiền tố: slug của nó cũng là tên model API
// hợp lệ, không có tiền tố thì không phân biệt được ý người dùng.
const MODEL_TABS = [
  // KHÔNG có card "Auto" ở tab Claude: id của nó phải là "" (bỏ cờ --model), mà form đọc model
  // rỗng là CHƯA CHỌN → chọn Auto xong bấm Spawn ăn "Pick a model", không đường nào ra.
  // Tab Gemini vẫn có Auto vì id của nó là "agy" — một giá trị thật, không lẫn với rỗng.
  // Alias đi theo bản mới nhất mà claude CLI biết (Anthropic API: fable → Fable 5.2, opus → Opus
  // 5.6, sonnet → Sonnet 5.6, haiku → Haiku 5.5); id đầy đủ ghim đúng một bản. Cập nhật 2026-11-10.
  { engine: "claude", label: "Claude", note: "claude CLI · API credits Anthropic", models: [
    { id: "fable", name: "Fable · alias", desc: "Always the latest Fable — the most capable model, for the hardest and longest runs" },
    { id: "opus", name: "Opus · alias", desc: "Always the latest Opus — the best default for agentic coding" },
    { id: "sonnet", name: "Sonnet · alias", desc: "Always the latest Sonnet — daily coding at a lower price" },
    { id: "haiku", name: "Haiku · alias", desc: "Always the latest Haiku — fast and cheap" },
    { id: "claude-fable-5-2", name: "Fable 5.2", desc: "Most capable — deep reasoning and long autonomous work; costs the most (claude CLI 2.1.321+)" },
    { id: "claude-opus-5-6", name: "Opus 5.6", desc: "Latest Opus — complex reasoning and long agentic work (claude CLI 2.1.354+)" },
    { id: "claude-sonnet-5-6", name: "Sonnet 5.6", desc: "Latest Sonnet — strong everyday coding, 1M context (claude CLI 2.1.354+)" },
    { id: "claude-haiku-5-5", name: "Haiku 5.5", desc: "Latest Haiku — fastest and cheapest, 1M context (claude CLI 2.1.293+)" },
  ] },
  // Dựng sẵn = những gì agy 1.4 cho chọn (2026-11). Có agy trên máy thì agyLiveApply() THAY danh sách
  // này bằng đúng `agy models` của tài khoản đó — model mới (vd Gemini 4) tự hiện khi agy thêm vào.
  { engine: "agy", label: "Gemini", note: "agy CLI (Antigravity) · runs on your Google account", models: [
    { id: "agy", name: "Auto", desc: "Whatever the CLI is configured to use" },
    { id: "agy:gemini-3.1-pro-high", name: "3.1 Pro · high", desc: "Best Gemini for deep work — the model name already carries its thinking level" },
    { id: "agy:gemini-3.1-pro-low", name: "3.1 Pro · low", desc: "Same model, less thinking — cheaper and quicker" },
    { id: "agy:gemini-3.8-flash-high", name: "3.8 Flash · high", desc: "Newest Flash, full thinking — everyday coding" },
    { id: "agy:gemini-3.8-flash-medium", name: "3.8 Flash · medium", desc: "Balanced Flash" },
    { id: "agy:gemini-3.8-flash-low", name: "3.8 Flash · low", desc: "Fastest and cheapest — simple, repetitive work" },
  ] },
];
const AGY_FALLBACK = MODEL_TABS[1].models.slice();
let AGY_LIVE = { models: null, error: "" };   // /api/models — null = chưa đọc được `agy models`

// "gemini-4-argon-high" → "Gemini 4 Argon · high", "claude-opus-4-6-thinking" → "Claude Opus 4.6 Thinking".
function agyName(slug) {
  const lvl = (slug.match(/-(low|medium|high)$/) || [])[1];
  const words = (lvl ? slug.slice(0, -lvl.length - 1) : slug).split("-");
  const out = [];
  for (const w of words) {
    if (/^\d+$/.test(w) && out.length && /^\d+(\.\d+)*$/.test(out[out.length - 1])) out[out.length - 1] += "." + w;
    else out.push(/^(gpt|oss)$/.test(w) ? w.toUpperCase() : /^\d+b$/.test(w) ? w.toUpperCase()
      : w.charAt(0).toUpperCase() + w.slice(1));
  }
  return out.join(" ").replace(/^Gemini /, "") + (lvl ? " · " + lvl : "");
}

// Thay tab Gemini bằng đúng danh sách agy của máy này. Giữ tên/mô tả của model đã biết; model lạ
// lấy tên dựng từ slug. agy lặng lẽ chạy model mặc định khi --model lạ, nên KHÔNG giữ lại model
// dựng sẵn mà agy không còn liệt kê — chọn nó là chạy nhầm model mà không ai báo.
function agyLiveApply(live) {
  AGY_LIVE = live || { models: null, error: "" };
  const tab = MODEL_TABS.find((t) => t.engine === "agy");
  if (!AGY_LIVE.models || !AGY_LIVE.models.length) { tab.models = AGY_FALLBACK.slice(); return; }
  const known = Object.fromEntries(AGY_FALLBACK.map((m) => [m.id, m]));
  tab.models = [AGY_FALLBACK[0], ...AGY_LIVE.models.map((slug) => known["agy:" + slug]
    || { id: "agy:" + slug, name: agyName(slug),
         desc: /^gemini/.test(slug) ? "Listed by your agy CLI" : "Runs through agy on your Google account" })];
}

async function agyLiveLoad(refresh) {
  try { agyLiveApply((await api("/api/models" + (refresh ? "?refresh=1" : ""))).agy); }
  catch (e) { console.error(e); return; }
  fillModelList();
  if ($("sp-model-cards")) renderSpawnPickers();
  if (selSid) renderInspector();
}
window.agyLiveLoad = agyLiveLoad;
const MODEL_CUSTOM = { id: "__custom", name: "Custom…",
  desc: "Type the name of a model that is not listed here" };
// The template's own description is written for the agent, not for the person choosing. A template the
// user added shows its name only.
const SP_PLAYBOOKS = { director: "The one you talk to. It splits the work, hands it to sub-agents and has it checked.",
  agent: "Does one job itself and hands work to the other agents." };
let SP_TEMPLATES = [];                          // cache /api/skills/templates
let spSel = { group: "", ws: "", template: "", model: "" };  // lựa chọn hiện tại của form spawn
let spTab = MODEL_TABS[0].engine;                 // tab engine đang mở ở picker Model

// Format tên role thành slug kiểu folder: bỏ dấu tiếng Việt, chữ thường, [a-z0-9-].
function slugRole(s) {
  return s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/gi, "d")
    .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
}

function spRoleSlug() {
  const slug = slugRole($("sp-role").value);
  $("sp-role-hint").innerHTML = slug
    ? `Other agents will call it <b>${esc(slug)}</b>.`
    : `Saved in lowercase, with "-" for spaces.`;
}
window.spRoleSlug = spRoleSlug;

function pickCard(group, val, inner, title) {
  return `<div class="pick-card${spSel[group] === val ? " sel" : ""}"` +
    `${title ? ` title="${esc(title)}"` : ""} data-val="${esc(val)}" onclick="spPick('${group}',this.dataset.val)">${inner}</div>`;
}

// Datalist của ô model tự do (form spawn) dựng TỪ MODEL_TABS. Danh sách cứng trong HTML trước
// đây chỉ có model Claude, nên gõ 'agy' vào ô không gợi ý được gì.
function fillModelList() {
  const dl = $("model-list");
  if (dl) dl.innerHTML = MODEL_TABS.flatMap((t) => t.models.map((m) =>
    `<option value="${esc(m.id)}" label="${esc(t.label + " — " + m.name)}">`)).join("");
}
fillModelList();

function renderSpawnPickers() {
  const wsBox = $("sp-ws-cards");
  if (!wsBox) return;
  // Hai bước: group trước, workspace của group đó sau. Danh sách phẳng mọi workspace của cả máy
  // là thứ group sinh ra để chữa — và ở đây nó còn mời người dùng spawn nhầm chỗ.
  // Group đang chọn bám theo group đang MỞ trên màn Home: người dùng vừa vào "Hobby" rồi spawn
  // thì gần như chắc chắn là spawn vào Hobby.
  if (!GROUPS.some((g) => g.id === spSel.group))
    spSel.group = GROUPS.some((g) => g.id === CURGROUP) ? CURGROUP
      : (GROUPS.find((g) => wsOfGroup(g.id).length) || GROUPS[0] || {}).id || "";
  $("sp-group-cards").innerHTML = GROUPS.map((g) => {
    const n = wsOfGroup(g.id).length;
    return pickCard("group", g.id,
      `<b>${esc(g.name)}</b><div class="pd">${n ? `${n} workspace${n === 1 ? "" : "s"}` : "Empty"}</div>`);
  }).join("");
  wsBox.innerHTML = wsOfGroup(spSel.group).map((w) => pickCard("ws", w.id, `<b>${esc(w.name || w.id)}</b>`
    + (w.status !== "active" ? `<div class="pd">${esc(w.status)}</div>` : ""))).join("")
    || `<div><button type="button" class="secondary" onclick="spNewWorkspace()">${ic("plus", "sm")} New workspace</button></div>`;
  $("sp-template-cards").innerHTML = SP_TEMPLATES.length
    ? SP_TEMPLATES.map((t) => pickCard("template", t.name,
        `<b>${esc(t.name)}</b>${t.name === "director" ? `<span class="tag">suggested</span>` : ""}`
        + (SP_PLAYBOOKS[t.name] ? `<div class="pd">${SP_PLAYBOOKS[t.name]}</div>` : ""))).join("")
    // Init prompt gõ tay đã bỏ → hết template là hết đường spawn. Nói thẳng thay vì để form câm.
    : `<div class="hint">No templates found in <code>templates/roles/</code> next to the program —
       add a <code>&lt;name&gt;/SKILL.md</code> folder there and reload this page.</div>`;
  const tab = MODEL_TABS.find((t) => t.engine === spTab) || MODEL_TABS[0];
  $("sp-model-tabs").innerHTML = MODEL_TABS.map((t) =>
    `<button type="button" class="tab-btn${t.engine === tab.engine ? " sel" : ""}" ` +
    `title="${esc(t.note)}" onclick="spTabPick('${t.engine}')">${esc(t.label)}</button>`).join("");
  $("sp-model-tabs-note").innerHTML = esc(tab.note) + (tab.engine !== "agy" ? ""
    : AGY_LIVE.models ? ` · <a href="#" onclick="agyLiveLoad(true); return false" title="Ask agy again">from <code>agy models</code></a>`
    : ` · built-in list${AGY_LIVE.error ? ` (<span title="${esc(AGY_LIVE.error)}">could not read <code>agy models</code></span>)` : ""}`);
  $("sp-model-cards").innerHTML = tab.models.concat(MODEL_CUSTOM).map((m) => pickCard("model", m.id,
    `<b>${esc(m.name.replace(" · alias", ""))}</b>` +
    `<div class="pd">${esc(m.desc)}</div>`)).join("");
  $("sp-model-custom").hidden = spSel.model !== "__custom";
  renderSpawnEffort();
}

// Model đang chọn ở form (ô custom tính cả text đang gõ) → dùng cho effort.
function spModel() {
  return spSel.model === "__custom" ? $("sp-model").value.trim() : spSel.model;
}

function renderSpawnEffort() {
  const sel = $("sp-effort"), cur = sel.value;
  const opts = effortOptsFor(spModel());
  sel.innerHTML = opts.map((e) =>
    `<option value="${e}">${e || `— select — (server default: ${esc(DEFAULT_EFFORT)})`}</option>`).join("");
  // Effort nằm trong "More options" (đóng sẵn) nên phải có giá trị sẵn: mức server mặc định, vượt
  // trần model thì mức cao nhất model đó nhận.
  const want = cur || DEFAULT_EFFORT;
  sel.value = opts.includes(want) ? want : opts[opts.length - 1];
}

function spTabPick(engine) {
  spTab = engine;
  const tab = MODEL_TABS.find((t) => t.engine === engine);
  // Model đang chọn không thuộc tab vừa mở → về card đầu của tab (đỡ cảnh tab Gemini mà đang chọn Opus).
  if (spSel.model !== "__custom" && !tab.models.some((m) => m.id === spSel.model))
    spSel.model = tab.models[0].id;
  renderSpawnPickers();
}
window.spTabPick = spTabPick;

// Gõ model tùy chỉnh: chỉ cập nhật 2 thứ phụ thuộc model, KHÔNG render lại cả picker
// (re-render mỗi ký tự là phí, và ô đang gõ nằm ngoài vùng render nên cũng chẳng cần).
function onModelCustomInput() { renderSpawnEffort(); }
window.onModelCustomInput = onModelCustomInput;

function spPick(group, val) {
  spSel[group] = val;
  // Đổi group: workspace đang chọn thường không nằm trong group mới → bỏ chọn, đừng để form gửi
  // một workspace không còn hiện trên màn hình.
  if (group === "group" && !wsOfGroup(val).some((w) => w.id === spSel.ws)) spSel.ws = "";
  showMsg("sp-msg", "", true);
  $("sp-git").hidden = true;
  spAutoCwd();
  renderSpawnPickers();
}

// Ô Project folder tự điền thư mục của workspace đang chọn — trừ khi người dùng đã gõ tay.
let spAutoDir = "";
function spAutoCwd() {
  const el = $("sp-cwd"), root = (WORKSPACES.find((x) => x.id === spSel.ws) || {}).root_dir || "";
  // Donezo's own folder is named after the workspace id: say it in words, the server fills it in.
  const own = lastDir(root).startsWith("ws_");
  el.placeholder = own ? "the workspace's own folder (type a name to search for another)"
    : "type a folder name to search, or /path/to/project";
  if (el.value.trim() && el.value !== spAutoDir) return;
  el.value = spAutoDir = own ? "" : root;
}
window.spPick = spPick;

// An empty group would be a dead end here: make the workspace without leaving the dialog, then pick it.
window.spNewWorkspace = async () => {
  const w = await newWorkspace(spSel.group);
  if (w) spPick("ws", w.id);
};

// Duyệt thư mục server-side (/api/fs) cho Working dir. Path đi qua data-attribute +
// listener ủy quyền (không nhét vào inline onclick — path có thể chứa ký tự phá attr).
async function browseDir(start) {
  const box = $("sp-dir");
  box.hidden = false;
  box.innerHTML = `<div class="dir-crumb">Loading…</div>`;
  try {
    const d = await api("/api/fs" + (start ? "?path=" + encodeURIComponent(start) : ""));
    box.dataset.path = d.path;
    const item = (p, label) => `<div class="dir-item" data-path="${esc(p)}">${label}</div>`;
    box.innerHTML =
      `<div class="dir-crumb">📂 ${esc(d.path)}</div>
       <div class="dir-list">
         ${d.parent ? item(d.parent, "⬆ ..") : ""}
         ${d.dirs.map((n) => item(d.path.endsWith("/") ? d.path + n : d.path + "/" + n,
                                  "📁 " + esc(n))).join("") || `<div class="hint">(no subfolders)</div>`}
       </div>
       <div class="dir-actions">
         <button type="button" onclick="pickDir()">✔ Use this folder</button>
         <button type="button" class="secondary" onclick="closeDirBrowse()">Close</button>
       </div>`;
  } catch (e) {
    if (start) return browseDir("");   // path gõ tay sai → fallback về $HOME
    box.innerHTML = `<div class="dir-crumb" style="color:var(--red)">Error: ${esc(e)}</div>`;
  }
}
function pickDir() { $("sp-cwd").value = $("sp-dir").dataset.path || ""; closeDirBrowse(); }
function closeDirBrowse() { $("sp-dir").hidden = true; }
window.browseDir = browseDir; window.pickDir = pickDir; window.closeDirBrowse = closeDirBrowse;

// Gõ TÊN thư mục (không phải path) → tìm dưới $HOME. Nhận diện "đang gõ tên" = không có '/':
// có '/' nghĩa là user đang gõ path thật, để yên cho họ gõ (và nút 📁 duyệt như cũ).
async function searchDir(q) {
  const box = $("sp-dir");
  box.hidden = false;
  box.dataset.path = "";
  try {
    const d = await api("/api/fs?q=" + encodeURIComponent(q));
    const hits = d.matches || [];
    box.innerHTML = `<div class="dir-crumb">🔎 "${esc(q)}" — ${hits.length} folder(s)</div>
      <div class="dir-list">${hits.map((p) => `<div class="dir-item" data-path="${esc(p)}" data-pick="1">📁 ${esc(p)}</div>`).join("")
        || `<div class="hint">No folder name contains "${esc(q)}" (searched 4 levels under $HOME)</div>`}</div>
      <div class="dir-actions"><button type="button" class="secondary" onclick="closeDirBrowse()">Close</button></div>`;
  } catch (e) {
    box.innerHTML = `<div class="dir-crumb" style="color:var(--red)">Search failed: ${esc(e)}</div>`;
  }
}

let cwdTimer = null;
function onCwdInput(v) {
  clearTimeout(cwdTimer);
  const q = v.trim();
  if (q.includes("/") || q.length < 2) return closeDirBrowse();  // path gõ tay → không tìm
  cwdTimer = setTimeout(() => searchDir(q), 250);   // gõ xong mới bắn, đỡ 1 request/ký tự
}
window.onCwdInput = onCwdInput;

async function loadTemplates() {
  if (!$("sp-template-cards")) return;
  try {
    SP_TEMPLATES = await api("/api/skills/templates");
  } catch (e) { SP_TEMPLATES = []; }
  // Agent mở cho một repo mặc định là director (pstack): người dùng nói chuyện với nó, nó giao việc
  // cho sub-agent. Server đã xếp "director" lên đầu; chỉ chọn sẵn khi người dùng chưa chọn gì.
  if (!spSel.template && SP_TEMPLATES.some((t) => t.name === "director")) spSel.template = "director";
  renderSpawnPickers();
}

// ── Form handlers ────────────────────────────────────────────────────────────

function showMsg(id, text, ok) {
  const el = $(id);
  el.textContent = text;
  el.className = "form-msg " + (ok ? "ok" : "err");
}

// ── Media tools ──────────────────────────────────────────────────────────────
// ffmpeg & co. KHÔNG đi kèm orchestrator. Agent chỉ với tới được thứ có trên PATH của tiến
// trình này, nên thiếu là agent chạy một lúc rồi mới chết với "command not found". Chấm đỏ trên
// nút topbar nói trước khi chuyện đó xảy ra — không ai tự mở modal để kiểm tra thứ mình chưa
// biết là đang thiếu.
// Said for people who do not edit media by hand; the server's own text and the path are in the tooltip.
const TOOL_WHAT = { ffmpeg: "Cuts, joins and converts video and sound", ffprobe: "Reads the length, size and format of a file",
  ImageMagick: "Crops, resizes and combines pictures", "yt-dlp": "Downloads a video or its sound from a link",
  SoX: "Edits and measures sound", ExifTool: "Reads and changes the date, camera and place stored in a file" };
const noTicks = (t) => (t || "").replace(/`/g, "");
function toolRows(list) {
  return list.map((t) => {
    const chip = t.path ? badge("Ready", "b-green") : t.required ? badge("Missing", "b-red") : badge("Not installed", "b-gray");
    return `<div class="tool-row" title="${esc([t.what, t.note, t.path].filter(Boolean).map(noTicks).join("\n"))}">
      <div class="mcp-face"><span class="nm">${esc(t.name)}</span>
        ${t.required ? "" : `<span class="hint">optional</span>`}<span class="spacer"></span>${chip}</div>
      <div class="what">${esc(TOOL_WHAT[t.name] || noTicks(t.what))}</div></div>`;
  }).join("");
}

// One block for everything not installed: tools that share a command (ffmpeg, ffprobe) share a line.
// Không chắc lệnh cho OS này (vd sox trên Windows) thì chỉ đưa link trang chủ — đoán một câu lệnh sai
// chỉ tốn thêm của người dùng một vòng thử.
function toolFix(list) {
  const by = new Map();
  for (const t of list) if (!t.path) by.set(t.install || t.site, [...(by.get(t.install || t.site) || []), t]);
  if (!by.size) return "";
  const names = (ts) => esc(ts.map((t) => t.name).join(", "));
  const link = (t, text) => `<a href="${esc(t.site)}" target="_blank" rel="noopener">${text}</a>`;
  const groups = [...by.values()], known = groups.filter(([t]) => t.install);
  return `<div class="tool-fix"><h4 class="home-h">Install</h4>
    <dl class="dr-facts">${groups.map((ts) => `<dt>${names(ts)}</dt><dd>${
      ts[0].install ? `<code>${esc(ts[0].install)}</code>` : link(ts[0], "How to install")}</dd>`).join("")}</dl>
    ${known.length ? `<details class="insp-help"><summary>Other ways to install</summary><div class="tool-links">${
      known.map((ts) => link(ts[0], names(ts))).join("")}</div></details>` : ""}</div>`;
}

function toolsMark(missing) {
  const b = $("tools-btn");
  if (!b) return;                     // pane không có sidebar
  b.classList.toggle("has-dot", missing > 0);
  const what = missing ? `${missing} media tool${missing > 1 ? "s" : ""} missing` : "";
  b.title = what ? `Settings — ${what}` : "Settings";
  $("tools-item").classList.toggle("has-dot", missing > 0);
  $("tools-item").title = what;
  $("tools-n").textContent = missing ? `${missing} missing` : "";
}

async function toolsLoad() {
  const r = await api("/api/tools");
  const fix = toolFix(r.tools);
  $("tools-sum").textContent = "Your agents edit video, sound and pictures with these programs"
    + (fix ? "; to install one, paste its line into a terminal, then press Re-check." : ".");
  $("tools-fix").innerHTML = fix;
  $("tools-list").innerHTML = (fix ? `<h4 class="home-h">Programs</h4>` : "") + toolRows(r.tools);
  toolsMark(r.missing);
}

// Lúc boot chỉ hỏi đủ để biết có chấm đỏ hay không. KHÔNG poll: danh sách chỉ đổi khi người dùng
// đi cài thêm, mà cài xong thì đã có nút Re-check ngay trong modal.
function toolsBadge() {
  api("/api/tools").then((r) => toolsMark(r.missing)).catch(() => {});
}

function toolsOpen() { openPage("settings", "tools"); }
window.toolsOpen = toolsOpen;

// ── Toast ─────────────────────────────────────────────────────────────────────
function toast(title, text, onClick) {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = `<b>${esc(title)}</b><span>${esc(text)}</span>`;
  el.onclick = () => { el.remove(); if (onClick) onClick(); };
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 30000);
}

// ── MCP servers ──────────────────────────────────────────────────────────────
// Đăng ký ở scope user nên nó áp cho MỌI session claude, không thuộc workspace nào — vì thế
// mở từ topbar chứ không từ canvas.
// Token đi MỘT CHIỀU: gõ vào ô rồi POST đi. Server không bao giờ trả token về (chỉ 4 ký tự
// cuối), nên KHÔNG có chỗ nào điền ngược lại vào ô input — cố tình như vậy.
const MCP_STATE = { unreachable: ["b-amber", "Can't reach it"], error: ["b-red", "Not working"] };
const CLI_NAME = { claude: "Claude", agy: "Gemini" };   // the names the model picker uses
const cliNames = (clis) => clis.map((c) => CLI_NAME[c] || c).join(", ");
let mcpStatus = {};   // name → {state, tools, detail} của lần kiểm gần nhất
let mcpClis = [];     // CLI đang cài trên máy này — server đăng ký sẽ ghi cho tất cả

let mcpBuiltins = [];  // server orchestrator tự mount: {name, path, what, url}

function mcpRows(list) {
  if (!list.length) return `<div class="tb-empty">No servers added yet.</div>`;
  return list.map((s) => mcpRow(s)).join("");
}

// Server nội bộ: chưa nối thì một nút Connect; nối rồi thì đúng dòng như mọi server khác.
function mcpBuiltinRows(servers) {
  return mcpBuiltins.map((b) => {
    const s = servers.find((x) => x.builtin === b.name);
    if (s) return mcpRow(s, b.what);
    return `<div class="mcp-row mcp-face" data-st="mcp:${esc(b.name)}">
      <span class="nm">${esc(b.name)}</span>
      ${badge("Not connected", "b-gray")}
      <span class="hint">${esc(b.what)}</span>
      <button class="primary" data-mcp-builtin="${esc(b.name)}">Connect</button>
    </div>`;
  }).join("");
}

function mcpChip(s) {
  if (!s.checkable) return badge("Starts with the agent", "b-gray", "It runs on this computer, so there is nothing to check from here");
  const st = mcpStatus[s.name];
  if (!st) return badge("Checking…", "b-gray");
  if (st.state === "connected") return badge("Connected · " + pl(st.tools, "tool"), "b-green");
  if (st.state === "rejected") return badge(s.token_hint ? "Token refused" : "Needs a token", "b-red");
  const [cls, text] = MCP_STATE[st.state] || MCP_STATE.error;
  return badge(text, cls);
}

function mcpRow(s, what = "") {
  const st = mcpStatus[s.name];
  // Một server có thể đã khai ở CLI này mà chưa ở CLI kia (đăng ký tay từ trước) — "off" là
  // "agent chạy bằng engine đó KHÔNG thấy tool này", thứ không nhìn ra được từ danh sách trơn.
  const tags = mcpClis.map((c) => {
    const on = (s.clis || []).includes(c), n = esc(cliNames([c]));
    return `<span class="cli-tag${on ? " on" : ""}" title="${n}${
      on ? " agents can use it" : " agents cannot use it. Add it again below to give it to them"}">${on ? `✓ ${n}` : `${n} off`}</span>`;
  }).join("");
  const facts = [["Type", s.type || "unknown"], s.url ? ["Address", s.url] : ["Command", s.command],
                 ["Token", s.token_hint || "none"], ["Problem", st && st.detail]].filter(([, v]) => v);
  // Tên do người dùng đặt và có thể đã nằm sẵn trong file — KHÔNG nhét vào inline onclick,
  // đi qua data-attribute + listener uỷ quyền như chỗ duyệt thư mục.
  return `<details class="rule mcp-row" data-st="mcp:${esc(s.name)}">
    <summary><span class="mcp-face"><span class="nm" title="${esc(s.name)}">${esc(s.name)}</span>
      ${mcpChip(s)}
      <span class="hint">${esc(what)}</span>
      <span class="cli-tags">${tags}</span></span></summary>
    <div class="mcp-more"><dl class="dr-facts">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
      <div class="st-acts">
        ${s.checkable ? `<button class="secondary" data-mcp-check="${esc(s.name)}">Check</button>` : ""}
        <button class="danger" data-mcp-rm="${esc(s.name)}">Remove</button></div></div>
  </details>`;
}

async function mcpLoad(check) {
  const r = await api("/api/mcp");
  const list = r.servers;
  mcpClis = r.clis;
  mcpBuiltins = r.builtins || [];
  const paint = () => keepOpen($("mcp-modal"), () => {   // a check must not close the row being read
    $("mcp-builtins").innerHTML = mcpBuiltinRows(list);
    $("mcp-list").innerHTML = mcpRows(list.filter((s) => !s.builtin));
  });
  $("mcp-clis").textContent = cliNames(mcpClis) || "none found";
  paint();
  if (!check) return list;
  // Kiểm SONG SONG khi mở modal. Không kiểm lúc boot: mỗi server tắt là một timeout, và người
  // dùng có thể đăng ký cả chục cái — trả giá đó cho mọi lần tải trang là vô lý.
  await Promise.all(list.filter((s) => s.checkable).map(async (s) => {
    try { mcpStatus[s.name] = await api("/api/mcp/check", "POST", { name: s.name }); }
    catch { mcpStatus[s.name] = { state: "error", tools: 0 }; }
  }));
  paint();
  return list;
}

function mcpOpen() { openPage("settings", "connections"); }
window.mcpOpen = mcpOpen;

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("na-modal").hidden) newAgentClose();
  if (e.key === "Escape" && (drSt || teamVisible())) closeDrawer();
  if (e.key === "Escape" && skillOpen) closeDrawer();
  if (e.key === "Escape" && !$("sg-modal").hidden) sigClose();
  if (e.key === "Escape" && !$("bd-modal").hidden) boardClose();
  if (e.key === "Escape" && !$("sh-modal").hidden) shareClose();
  if (e.key === "Escape" && !$("busy-modal").hidden) busyClose();
  if (e.key === "Escape" && !$("pb-modal").hidden) pbClose();
  if (e.key === "Escape" && !$("sm-modal").hidden) smClose();
  if (e.key === "Escape" && !$("lbr-modal").hidden) lbrNotNow();
});

// Nút trong danh sách: tên đi qua data-attribute, không qua inline onclick.
async function mcpListClick(ev) {
  const btn = ev.target.closest("button[data-mcp-check], button[data-mcp-rm], button[data-mcp-builtin]");
  if (!btn) return;
  const name = btn.dataset.mcpCheck || btn.dataset.mcpRm || btn.dataset.mcpBuiltin;
  try {
    if (btn.dataset.mcpBuiltin) {
      showMsg("mcp-msg", `Connecting ${name}…`, true);
      const r = await api("/api/mcp/connect", "POST", { builtin: name });
      mcpStatus[name] = r;
      await mcpLoad(false);
      showMsg("mcp-msg", `Connected ${name} for ${cliNames(r.clis)} — agents started after this `
        + `have its ${pl(r.tools, "tool")}.`, true);
    } else if (btn.dataset.mcpCheck) {
      showMsg("mcp-msg", `Checking ${name}…`, true);
      const r = await api("/api/mcp/check", "POST", { name });
      mcpStatus[name] = r;
      await mcpLoad(false);
      showMsg("mcp-msg", r.state === "connected" ? `${name}: ${pl(r.tools, "tool")}`
        : `${name}: ${r.detail || r.state}`, r.state === "connected");
    } else {
      const b = mcpBuiltins.find((x) => x.name === name);
      if (!confirm(`Remove '${name}' from ${mcpClis.join(", ") || "every CLI"}?\n\n`
        + (b ? `It is how ${b.what.charAt(0).toLowerCase() + b.what.slice(1)}. ` : "")
        + `Agents already running keep it until they restart.`)) return;
      await api("/api/mcp/disconnect", "POST", { name });
      delete mcpStatus[name];
      await mcpLoad(false);
      showMsg("mcp-msg", `Removed ${name}.`, true);
    }
  } catch (e) { showMsg("mcp-msg", mcpErr(e), false); }
}
$("mcp-list").addEventListener("click", mcpListClick);
$("mcp-builtins").addEventListener("click", mcpListClick);

function mcpErr(e) {
  try { return JSON.parse(e).error || String(e); } catch { return String(e); }
}

function mcpForm() {
  return { name: $("mcp-name").value.trim(), url: $("mcp-url").value.trim(),
           token: $("mcp-token").value };
}

// Thử mà KHÔNG lưu — xem server có sống và token có đúng không trước khi ghi vào cấu hình.
async function mcpTest() {
  const f = mcpForm();
  if (!f.url) return showMsg("mcp-msg", "Address is required.", false);
  showMsg("mcp-msg", "Testing…", true);
  try {
    const r = await api("/api/mcp/check", "POST", { url: f.url, token: f.token });
    showMsg("mcp-msg", r.state === "connected" ? `It works — ${pl(r.tools, "tool")}. Not saved yet.`
      : (r.detail || r.state), r.state === "connected");
  } catch (e) { showMsg("mcp-msg", mcpErr(e), false); }
}
window.mcpTest = mcpTest;

async function mcpAdd() {
  const f = mcpForm();
  if (!f.name || !f.url) return showMsg("mcp-msg", "Name and address are required.", false);
  showMsg("mcp-msg", "Connecting…", true);
  try {
    const r = await api("/api/mcp/connect", "POST", f);
    mcpStatus[r.name] = r;
    $("mcp-name").value = ""; $("mcp-url").value = "";
    $("mcp-token").value = "";   // xong việc là bỏ khỏi DOM, đừng để nằm lại trong form
    await mcpLoad(false);
    showMsg("mcp-msg", `Added ${r.name} — ${pl(r.tools, "tool")}, for ${cliNames(r.clis)}. `
      + `New agents pick it up automatically.`, true);
  } catch (e) { showMsg("mcp-msg", mcpErr(e), false); }
}
window.mcpAdd = mcpAdd;

// ── Performance (Tools) ──────────────────────────────────────────────────────
// Hỏi /api/perf mỗi 2 s khi bảng đang mở (CPU là độ chênh giữa hai lần hỏi). Lời khuyên viết
// cho người không rành kỹ thuật: cái gì đang ăn máy, và nên làm gì.
let perfT = 0;
const fmtMB = (b) => b >= 1073741824 ? (b / 1073741824).toFixed(1) + " GB" : Math.round(b / 1048576) + " MB";
const fmtAge = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} m`
  : s >= 60 ? `${Math.floor(s / 60)} m` : `${s} s`;

// Số đo của trang này; shell cộng thêm của các pane (iframe cùng origin) — canvas sống ở pane.
window.perfPage = () => ({ refreshes: refreshLog.filter((t) => Date.now() - t < 60000).length,
                           terms: Object.keys(cvTerms).length });

// This window and its panes (same-origin iframes): what each answers, the shell adds up.
const allWins = () => [window, ...[...document.querySelectorAll("#panes iframe")].map((f) => f.contentWindow)];

// Leave-site prompt: a connected terminal, or text the user typed into an open dialog, would be lost.
// Fills done by the app (.value = …) fire no input event, so only typing marks a field.
document.addEventListener("input", (e) => { if (e.target.dataset) e.target.dataset.typed = "1"; }, true);
window.unsaved = () => Object.values(cvTerms).some((t) => t.ws?.readyState === 1)
  || [...document.querySelectorAll(".modal-overlay:not([hidden]) :is(textarea, input:not([type]), input[type=text])[data-typed]")]
       .some((f) => f.value.trim() && f.value !== f.defaultValue);
// Only the top window asks, once for all its panes: a pane asking for itself would also prompt when the
// shell re-points or replaces its iframe, and a closing tab would ask once per pane.
if (window === top) window.addEventListener("beforeunload", (e) => {
  if (!allWins().some((w) => { try { return w.unsaved(); } catch { return false; } })) return;
  e.preventDefault();
  e.returnValue = true;   // Chrome/Edge < 119 ignore preventDefault()
});

function perfPageStats() {
  const st = allWins().map((w) => { try { return w.perfPage(); } catch { return null; } }).filter(Boolean);
  return { refreshes: st.reduce((a, x) => a + x.refreshes, 0), terms: st.reduce((a, x) => a + x.terms, 0),
           heap: performance.memory?.usedJSHeapSize || 0 };   // chỉ Chrome/Edge có performance.memory
}

const perfOn = () => VIEW === "settings" && SUB.settings === "performance";
function perfOpen() { openPage("settings", "performance"); }
window.perfOpen = perfOpen;

async function perfLoad() {
  clearTimeout(perfT);
  if (!perfOn()) return;
  try {
    perfPaint(await api("/api/perf"), perfPageStats());
    $("perf-msg").textContent = "";
  } catch (e) { showMsg("perf-msg", mcpErr(e), false); }
  if (perfOn()) perfT = setTimeout(perfLoad, document.hidden ? 10000 : 2000);
}

function perfPaint(d, page) {
  const sy = d.system, sv = d.server;
  const terms = d.processes.filter((p) => p.kind === "terminal");
  const termRam = terms.reduce((a, p) => a + p.ram, 0);
  const tips = [];
  if (sy.ram_used / sy.ram_total > 0.85)
    tips.push(["red", "Memory is almost full. Close agent terminals you are not using, or other apps."]);
  if (sy.cpu > 85) tips.push(["red", "The computer is very busy."]);
  if (terms.length >= 5)
    tips.push(["amber", "Many agent terminals are open. Each one is a whole Claude or Gemini app: close the ones you are not using."]);
  if (sv.lag_ms > 250)
    tips.push(["amber", "Donezo froze for a moment in the last minute. Terminals and the dashboard stutter while it does."]);
  if (d.zombies)
    tips.push(["amber", `${d.zombies} finished process${d.zombies === 1 ? " was" : "es were"} never cleaned up. Restart Donezo to clear ${d.zombies === 1 ? "it" : "them"}.`]);
  if (page.refreshes > 30) tips.push(["amber", "This page is redrawing more often than it should."]);
  if (page.heap > 800 * 1048576) tips.push(["amber", "This page uses a lot of memory. Reload it to free it."]);
  if (!tips.length) tips.push(["green", "Everything looks fine."]);
  const label = { red: "HIGH", amber: "CHECK", green: "OK" };
  // The tips say what to do, the lines below hold the numbers: each fact once. homePaint: repainting every
  // 2 s must not take the focus from a name or make a screen reader repeat the tips.
  homePaint("perf-tips", tips.map(([c, t]) => `<div>${badge(label[c], "b-" + c)}<span>${esc(t)}</span></div>`).join(""));
  homePaint("perf-sum", [
    ["Computer", `CPU ${Math.round(sy.cpu)}% · memory ${fmtMB(sy.ram_used)} of ${fmtMB(sy.ram_total)}`],
    ["Donezo", `CPU ${sv.cpu}% · memory ${fmtMB(sv.ram)} · running for ${fmtAge(sv.uptime)} · longest freeze in the last minute ${sv.lag_ms} ms`],
    ["Agents", terms.length ? `${pl(terms.length, "terminal")} open · memory ${fmtMB(termRam)}` : "no terminals open"],
  ].map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join(""));
  $("perf-page").textContent = `This page: ${pl(page.refreshes, "redraw")} in the last minute · ${pl(page.terms, "terminal")}${
    page.heap ? " · " + fmtMB(page.heap) + " browser memory" : ""}`;
  const KIND = { terminal: "Terminal", run: "Run", editor: "Editor", other: "Other" };
  homePaint("perf-rows", d.processes.map((p) => `<tr data-st="perf:${p.pid}:${esc(p.session)}">
      <td>${p.session ? `<button class="set-link" data-sid="${esc(p.session)}" onclick="perfAgent(this.dataset.sid)" title="Open this agent">${
        esc(p.agent || p.name)}</button>` : esc(p.agent || p.name)}${p.workspace ? ` <span class="hint">${esc(p.workspace)}</span>` : ""}</td>
      <td title="${p.processes} process${p.processes === 1 ? "" : "es"}">${KIND[p.kind] || esc(p.kind)}</td>
      <td>${p.cpu}%</td><td>${fmtMB(p.ram)}</td><td>${fmtAge(p.age)}</td></tr>`).join("")
    || `<tr><td colspan="5" class="hint">No agent is running anything right now.</td></tr>`);
}

// Every agent of a workspace is in HOME; the one that is in none is the librarian.
async function perfAgent(sid) {
  const find = () => HOME.sessions.find((x) => x.id === sid);
  if (!find()) await refreshAll();
  const s = find();
  if (s) palFocusAgent(s); else openPage("librarian");
}
window.perfAgent = perfAgent;

// ── Unregistered agents (Tools) ──────────────────────────────────────────────
// Unregister chỉ gỡ card; runs, signals và transcript còn nằm lại. Xoá hẳn CHỈ ở đây, không gộp
// vào nút Unregister: gỡ nhầm một card còn cứu được, xoá hẳn thì không.
let unregRows = [];
const unregName = (r) => r.name || r.id.slice(0, 8);
const unregFree = () => unregRows.filter((r) => !r.in_use.length && !r.running);
const fmtSize = (b) => b < 1048576 ? Math.max(1, Math.round(b / 1024)) + " KB" : fmtMB(b);

function unregOpen() { openPage("settings", "removed"); }
window.unregOpen = unregOpen;

async function unregLoad() {
  try { unregRows = (await api("/api/unregistered")).agents || []; }
  catch (e) { return showMsg("unreg-msg", mcpErr(e), false); }
  $("unreg-msg").textContent = "";
  $("unreg-all").hidden = unregFree().length < 2;
  $("unreg-about").hidden = $("unreg-head").hidden = !unregRows.length;
  // Nút gọi theo VỊ TRÍ dòng, không nhét id vào onclick: id lấy từ DB, esc() không chặn dấu '.
  $("unreg-rows").innerHTML = unregRows.map((r, i) => {
    const ws = r.workspace || (r.workspace_id === "default" ? "Default" : "deleted workspace");
    const keep = r.in_use.length ? `Used by ${r.in_use.join(", ")}` : r.running ? "Running" : "";
    const when = ago(r.last), name = unregName(r);
    return `<tr>
      <td><b title="${esc(name)}">${esc(name)}</b>
        <div class="unreg-at"><span class="hint" title="${esc(ws)}">${esc(ws)}</span>${
          r.cwd ? `<span class="hint" title="${esc(r.cwd)}">${ic("folder", "sm")} ${esc(lastDir(r.cwd))}</span>` : ""}</div>
        <div class="hint" title="${esc(r.preview)}">${esc(r.preview || "—")}</div></td>
      <td><span title="${esc(shortDateTime(r.last).slice(0, 16))}">${!r.last ? "—" : when === "now" ? "just now" : when + " ago"}</span></td>
      <td>${r.runs}</td>
      <td>${r.transcripts ? fmtSize(r.bytes) : "none"}</td>
      <td>${keep ? badge(esc(keep), "b-gray", keep === "Running" ? "Wait for its run to finish"
                         : keep + ". Switch that card to another session first")
                 : `<button class="icon-btn danger" title="Delete for good" aria-label="Delete ${esc(name)} for good" onclick="unregDelete(${i})"
                     >${ic("trash", "sm")}</button>`}</td></tr>`;
  }).join("") || `<tr><td colspan="5"><div class="tb-empty">No removed agents.</div></td></tr>`;
}

// i bỏ trống = Delete all (trừ dòng đang được dùng — server cũng từ chối chúng).
async function unregDelete(i) {
  const rows = i === undefined ? unregFree() : [unregRows[i]].filter(Boolean);
  if (!rows.length) return;
  const runs = rows.reduce((a, r) => a + r.runs, 0), files = rows.reduce((a, r) => a + r.transcripts, 0);
  const one = rows.length === 1, it = one ? "it" : "they";
  if (!confirm(`Delete ${one ? `"${unregName(rows[0])}"` : `these ${rows.length} agents`} for good?\n\n`
      + `${runs} run${runs === 1 ? "" : "s"} with every step, the signals sent to ${one ? "it" : "them"}`
      + (files ? ` and ${files} transcript file${files === 1 ? "" : "s"}` : "")
      + ` are removed. This cannot be undone.\n\n`
      + `Signals ${it} sent, the role SKILL file in the project folder and what you typed in the `
      + `CLI's own history file stay.`))
    return;
  showMsg("unreg-msg", "Deleting…", true);
  let res;
  try { res = await api("/api/unregistered/delete", "POST", { ids: rows.map((r) => r.id) }); }
  catch (e) { return showMsg("unreg-msg", mcpErr(e), false); }
  const names = Object.fromEntries(rows.map((r) => [r.id, unregName(r)]));
  await unregLoad();
  const n = res.deleted.length, errs = Object.entries(res.errors);
  if (errs.length)
    showMsg("unreg-msg", (n ? `Deleted ${n}. ` : "") + errs.map(([id, m]) => `${names[id] || id}: ${m}`).join(" · "), false);
  else showMsg("unreg-msg", `Deleted ${n} agent${n === 1 ? "" : "s"}.`, true);
}
window.unregDelete = unregDelete;

async function spawnAgent() {
  // Tên vai và template là HAI thứ khác nhau: template chỉ là playbook NGUỒN (nhiều agent dùng
  // chung một template được), tên vai là danh tính để signal.
  const name = slugRole($("sp-role").value);
  const cwd = $("sp-cwd").value.trim();
  const model = spModel();
  const effort = $("sp-effort").value;
  // Mọi field phải có giá trị: agent thiếu cấu hình chỉ lộ ra ở run đầu tiên, lúc đó sửa đã tốn
  // một session. Chặn ở đây rẻ hơn nhiều. Workspace KHÔNG còn mặc định nữa — card 'default' đã
  // bỏ, nên không chọn là không spawn.
  const missing = !spSel.ws ? "Pick a workspace"
    : !name ? "Role name is required"
    : !spSel.template ? "Pick a playbook template"
    : !model ? (spSel.model === "__custom" ? "Type a custom model id" : "Pick a model")
    : !effort ? "Pick a reasoning effort level" : "";
  if (!effort) $("sp-more").open = true;
  if (missing) return showMsg("sp-msg", missing, false);
  showMsg("sp-msg", "Spawning…", true);
  $("sp-git").hidden = true;
  $("sp-submit").disabled = true;
  try {
    const r = await api("/api/sessions/spawn", "POST", {
      name, cwd,
      workspace_id: spSel.ws,               // luôn là workspace thật; cwd rỗng → thư mục của nó
      model,
      effort,
      // allowed_tools KHÔNG gửi: backend mặc định [] → bỏ cờ --allowedTools → CLI cho phép mọi
      // tool. Đó là mặc định cho cả claude lẫn agy. Muốn siết thì gọi thẳng API.
      template: spSel.template,
    });
    showMsg("sp-msg", "", true);
    $("sp-role").value = "";
    spRoleSlug();
    newAgentClose();
    toast("Agent created", `'${r.name}' in ${wsLabel(spSel.ws)}`);
    const wid = spSel.ws;
    await refreshAll();
    selectWorkspace(wid);
  } catch (e) {
    // api() rejects with the response text; a director in a folder without a commit gets JSON
    // with needs_git → offer to set git up there instead of a dead end.
    let j = {};
    try { j = JSON.parse(e); } catch { /* not JSON */ }
    if (j.needs_git) { spGitCwd = j.cwd; $("sp-git").hidden = false; showMsg("sp-msg", j.error, false); }
    else showMsg("sp-msg", "Error: " + e, false);
  }
  finally { $("sp-submit").disabled = false; }
}

// Folder the server said needs git (it resolved an empty cwd to the workspace folder).
let spGitCwd = "";
async function spGitSetup() {
  $("sp-git-btn").disabled = true;
  showMsg("sp-msg", "Setting up git…", true);
  try { await api("/api/git/setup", "POST", { cwd: spGitCwd }); }
  catch (e) { return showMsg("sp-msg", "Error: " + e, false); }
  finally { $("sp-git-btn").disabled = false; }
  await spawnAgent();   // the one retry; it closes the dialog on success
}

window.spawnAgent = spawnAgent; window.spGitSetup = spGitSetup;

// ── Activity: signal + run trên MỘT timeline ────────────────────────────────
let actSignals = [], actRuns = [], actSessions = [];
let actChip = (() => { try { return localStorage.getItem("orch-act-chip") || "all"; } catch { return "all"; } })();
const ACT_CHIPS = [["all", "All"], ["wait", "Waiting for approval"], ["running", "Running"], ["failed", "Failed"]];
const RERUNNABLE = ["failed", "denied", "blocked"];
// Trạng thái hiển thị: [nhãn, màu, khoá lọc]. "Now" = mọi thứ còn đang đi.
const SIG_ST = { approved: ["queued", "blue"], processing: ["processing", "blue"], done: ["delivered", "green"],
                 failed: ["failed", "red", "failed"], denied: ["denied", "red"], blocked: ["blocked", "amber"] };
const tsOf = (iso) => new Date(String(iso || "").replace(" ", "T")).getTime() || 0;
const fmtDur = (s) => s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`;
const fmtTok = (n) => n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k tok` : `${n || 0} tok`;

function actItems() {
  const nameOf = (ref) => ref === "human" || !ref ? "you"
    : (actSessions.find((x) => x.id === ref || x.name === ref) || {}).name || ref;
  const sigById = Object.fromEntries(actSignals.map((s) => [s.id, s]));
  const sigs = actSignals.map((s) => {
    const wait = !!(s.requires_approval && s.status === "pending");
    const [label, color, key] = wait ? ["waiting for you", "amber", "wait"]
      : SIG_ST[s.status] || ["queued", "gray"];
    return { kind: "sig", s, ts: tsOf(s.created_at), time: s.created_at, wait, label, color, key,
             now: ["pending", "approved", "processing"].includes(s.status),
             who: `${nameOf(s.from_session)} → ${nameOf(s.to_session)}`, msg: s.message };
  });
  const runs = actRuns.map((r) => {
    const sg = sigById[r.signal_id];
    const agent = nameOf(r.session_id);
    const live = r.status === "running";
    const [label, color] = live ? ["running", "blue"] : r.status === "ok" ? ["done", "green"] : ["failed", "red"];
    return { kind: "run", r, ts: tsOf(r.started_at), time: r.started_at, label, color, now: live,
             key: live ? "running" : r.status === "error" ? "failed" : "",
             who: `Run #${r.id} · ${agent}`, agent,
             // Prompt mở đầu bằng khung vai, đọc không ra — ưu tiên tin nhắn của signal sinh ra run.
             msg: sg ? sg.message : (r.prompt || "").split("\n").find((l) => l && !l.startsWith("[")) || r.prompt || "" };
  });
  // Hai nguồn phân trang riêng: ẩn record cũ hơn mốc mà nguồn kia chưa nạp tới, kẻo timeline thủng lỗ.
  const cut = Math.max(sigHasMore && sigs.length ? Math.min(...sigs.map((x) => x.ts)) : 0,
                       runsHasMore && runs.length ? Math.min(...runs.map((x) => x.ts)) : 0);
  return [...sigs, ...runs].filter((x) => x.ts >= cut).sort((a, b) => b.ts - a.ts);
}

function actRow(x) {
  const sel = x.kind === "run" && x.r.id === openRunId && $("drawer").parentElement === $("tab-history");
  const t = `<span class="act-t">${esc(shortTime(x.time).slice(0, 5))}</span>`;
  const who = `<span class="act-who" title="${esc(x.who)}">${esc(x.who)}</span>`;
  const msg = `<span class="act-msg" title="${esc(x.msg)}">${esc(x.msg)}</span>`;
  const st = `<span class="act-st ${x.color}"${x.kind === "sig" && x.s.reason ? ` title="${esc(x.s.reason)}"` : ""}>${
    x.label === "running" ? '<span class="act-live"></span>' : ""}${esc(x.label)}${
    x.label === "running" ? " " + fmtAge(secsSince(x.time)) : ""}</span>`;
  if (x.kind === "run") {
    const r = x.r;
    const meta = r.status === "running" ? ""
      : `<span class="act-meta">${fmtTok(r.tokens)}${r.ended_at ? " · " + fmtDur(Math.max(0, Math.round((tsOf(r.ended_at) - tsOf(r.started_at)) / 1000))) : ""}</span>`;
    return `<button class="act-row run${sel ? " sel" : ""}" data-run="${r.id}" onclick="actRun(${r.id})">${t}${who}${msg}${meta}${st}</button>`;
  }
  const s = x.s;
  let actions = "";
  if (x.wait) {
    actions = `<button class="primary" onclick="act('/api/signals/${s.id}/approve')">Approve</button>
       <button class="danger" onclick="act('/api/signals/${s.id}/deny')">Deny</button>`;
  } else {
    if (RERUNNABLE.includes(s.status))
      actions += `<button onclick="act('/api/signals/${s.id}/rerun')">↻ Re-run</button>`;
    if (s.status === "failed")
      actions += `<button class="danger" onclick="deleteSignal(${s.id})">Delete</button>`;
  }
  const oneWay = s.expects_reply === 0 ? badge("one-way", "b-gray", "No reply expected: the receiver does the work and stops — a report, or a request sent with expect_reply=False") : "";
  return `<div class="act-row sig${x.wait ? " wait" : ""}" data-sig="${s.id}">${t}${who}${oneWay}${msg}${st}${
    actions ? `<div class="actions">${actions}</div>` : ""}</div>`;
}

function renderActivity() {
  const all = actItems();
  const n = (k) => all.filter((x) => x.key === k).length;
  $("act-chips").innerHTML = ACT_CHIPS.map(([k, label]) => {
    const c = k === "wait" || k === "running" ? ` · ${n(k)}` : "";
    return `<button class="${k}" aria-pressed="${actChip === k}" onclick="actSetChip('${k}')">${label}${c}</button>`;
  }).join("");
  const q = $("act-q").value.trim().toLowerCase();
  const list = all.filter((x) => (actChip === "all" || x.key === actChip) && (!q || x.who.toLowerCase().includes(q)));
  const group = (title, xs) => xs.length
    ? `<div class="act-group">${title}</div><div class="act-list">${xs.map(actRow).join("")}</div>` : "";
  const more = sigHasMore || runsHasMore
    ? `<div class="more-row"><button class="more-btn" onclick="showMore('activity')">Show older</button>
        <span class="more-count">showing ${all.length}</span></div>` : "";
  $("activity").innerHTML = group("Now", list.filter((x) => x.now)) + group("Earlier", list.filter((x) => !x.now)) + more;
  const empty = $("activity-empty");
  empty.hidden = list.length > 0;
  empty.innerHTML = all.length
    ? "Nothing here matches this filter."
    : `<b>No activity yet.</b>Send a message to an agent and its run shows up here.`;
}
window.renderActivity = renderActivity;

function actSetChip(k) {
  actChip = k;
  try { localStorage.setItem("orch-act-chip", k); } catch { /* private mode */ }
  renderActivity();
}
window.actSetChip = actSetChip;

// Mở transcript của run thành cột phải ngay trong tab (dời #drawer vào đây; closeDrawer trả lại).
async function actRun(id) {
  const x = actRuns.find((r) => r.id === id);
  $("tab-history").appendChild($("drawer"));
  const p = openRun(id);
  for (const el of $("activity").querySelectorAll(".act-row.run"))
    el.classList.toggle("sel", +el.dataset.run === id);
  await p;
  if (!x || openRunId !== id) return;
  $("dr-title").textContent = `Run #${id} · ${(actSessions.find((s) => s.id === x.session_id) || {}).name || x.session_id}`;
  $("dr-badge").innerHTML = badge(x.status, RUN_BADGE[x.status]);
}
window.actRun = actRun;

// ── Transcript drawer ────────────────────────────────────────────────────────

const EV_LABEL = { history_user: "user (history)", history_ai: "ai (history)" };

function evRow(e) {
  const kind = e.kind || "text";
  const icon = EV_ICON[kind] || "•";
  const n = e.n || 1;
  // Card tool_use gộp luôn kết quả (tool_result kế tiếp) bên dưới; chưa có = "…" (pend).
  let tr = "";
  if (kind === "tool_use") {
    const r = e.result_ev;
    const cls = r ? ((r.summary || "").startsWith("⚠") ? " err" : "") : " pend";
    tr = `<div class="tr${cls}">${r ? esc(r.summary) : "…"}</div>`;
  }
  return `<div class="ev ${esc(kind)}" data-kind="${esc(kind)}" data-sum="${esc(e.summary)}" data-n="${n}">
    <span class="ev-ic">${icon}</span>
    <div class="ev-main">
      <div class="ev-meta">
        <span class="k">${kind === "tool_use" ? "tool" : esc(EV_LABEL[kind] || kind)}</span>
        <span class="rep" ${n > 1 ? "" : "hidden"}>×${n}</span>
        <span class="t">${shortTime(e.ts)}</span>
      </div>
      <div class="s">${kind === "tool_use" ? toolSum(e.summary) : esc(e.summary)}</div>${tr}
    </div>
  </div>`;
}

// Summary tool_use có dạng "Name(args)" (xem parse ở service) → chip tên + tham số mono.
function toolSum(sum) {
  const m = /^([\w.:-]+)\(([\s\S]*)\)$/.exec(sum || "");
  return m ? `<span class="ev-tool">${esc(m[1])}</span> <span class="ev-arg">${esc(m[2])}</span>` : esc(sum);
}

// Ghép tool_result vào tool_use đứng ngay trước nó → 1 card gọi + kết quả.
function pairTools(evs) {
  const out = [];
  for (const e of evs) {
    const last = out[out.length - 1];
    if (e.kind === "tool_result" && last && last.kind === "tool_use" && !last.result_ev) {
      last.result_ev = e;
      continue;
    }
    out.push(e);
  }
  return out;
}

// Gộp các event LIÊN TIẾP trùng kind+summary (vd system lặp) thành 1 row ×N.
function coalesceEvents(events) {
  const out = [];
  for (const e of events) {
    const last = out[out.length - 1];
    if (last && last.kind === e.kind && last.summary === e.summary) { last.n++; last.ts = e.ts; }
    else out.push({ ...e, n: 1 });
  }
  return out;
}

function scrollDrawerBottom() {
  const b = $("dr-body");
  b.scrollTop = b.scrollHeight;
}

async function openRun(runId) {
  openRunId = runId;
  $("dr-title").textContent = "Run #" + runId;
  $("dr-badge").innerHTML = "";
  $("dr-body").innerHTML = `<div class="empty">Loading transcript…</div>`;
  $("drawer").classList.add("open");
  $("drawer-overlay").classList.add("open");
  try {
    const steps = await api("/api/runs/" + runId + "/events");
    if (openRunId !== runId) return;
    $("dr-body").innerHTML = steps.length
      ? pairTools(coalesceEvents(steps)).map(evRow).join("")
      : `<div class="empty">No steps yet — the run may still be starting.</div>`;
    scrollDrawerBottom();
  } catch (e) {
    if (openRunId !== runId) return;
    $("dr-body").innerHTML = `<div class="empty" style="color:var(--red)">Load failed: ${esc(e)}</div>`;
  }
}
window.openRun = openRun;

function closeDrawer() {
  openRunId = null;
  drSeq++;
  const st = drSt, sk = skillOpen;
  drSt = null; drShow = false; skillOpen = "";
  $("dr-back").hidden = true;
  $("dr-body").innerHTML = "";   // run dài có thể để lại hàng nghìn dòng, mở lần sau dựng lại
  $("drawer").classList.remove("open");
  $("drawer-overlay").classList.remove("open");
  if ($("drawer").parentElement !== document.body) {
    document.body.insertBefore($("drawer"), $("drawer-overlay").nextSibling);
    for (const el of document.querySelectorAll(".act-row.sel")) el.classList.remove("sel");
  }
  // Card có thể đã được dựng lại trong lúc drawer mở: tìm nút Details theo id của việc.
  const b = st && document.querySelector(`${drSc === "i" ? "#insp-team-list" : "#team-board"} [data-st="${CSS.escape(st.id)}"] .st-details`);
  if (b) b.focus();
  if (sk) skillRow(sk)?.focus();
}
window.closeDrawer = closeDrawer;

// Click card agent trên canvas → drawer run MỚI NHẤT của session đó
// (đang chạy thì openRun đặt openRunId → SSE append messages live).
async function openSessionRun(sid) {
  const s = (cvLast.sessions || []).find((x) => x.id === sid);
  const my = ++drSeq;
  openRunId = null;
  $("dr-title").textContent = `Run · ${s ? s.name : sid}`;
  $("dr-badge").innerHTML = "";
  $("dr-body").innerHTML = `<div class="empty">Looking for a run…</div>`;
  $("drawer").classList.add("open");
  $("drawer-overlay").classList.add("open");
  try {
    const runs = await api(`/api/sessions/${encodeURIComponent(sid)}/runs`);
    if (my !== drSeq) return;
    if (!runs.length) {
      $("dr-body").innerHTML = `<div class="empty">This session has no runs yet.</div>`;
      return;
    }
    await openRun(runs[0].id);
    if (my !== drSeq) return;
    $("dr-title").textContent = `Run #${runs[0].id} · ${s ? s.name : ""}`;
    $("dr-badge").innerHTML = badge(runs[0].status, RUN_BADGE[runs[0].status]);
  } catch (e) {
    if (my !== drSeq) return;
    $("dr-body").innerHTML = `<div class="empty" style="color:var(--red)">Error: ${esc(e)}</div>`;
  }
}
window.openSessionRun = openSessionRun;

// ── Tabs: Agents (canvas) / Board / History / Team / Knowledge ──────────────
const TABS = ["agents", "board", "history", "team", "knowledge"];
function switchTab(name) {
  if (!TABS.includes(name)) name = "agents";   // tab đã bỏ (vd 'boards') còn lưu trong localStorage
  $("tab-agents").hidden = name !== "agents";
  $("tab-history").hidden = name !== "history";
  $("tab-team").hidden = name !== "team";
  $("tab-board").hidden = name !== "board";
  $("tab-knowledge").hidden = name !== "knowledge";
  for (const t of TABS) {
    $("tab-btn-" + t).classList.toggle("active", name === t);
    $("tab-btn-" + t).setAttribute("aria-selected", name === t);
  }
  if (name === "team") teamLoad().catch((e) => console.error(e));
  if (name === "knowledge") kgLoad().catch((e) => console.error(e));
  if (name === "board") boardLoad().catch((e) => console.error(e));
  // Transcript đang là cột của Activity: rời tab thì đóng, kẻo drawer kẹt trong tab bị ẩn.
  if (name !== "history" && $("drawer").parentElement === $("tab-history")) closeDrawer();
  // Key theo workspace: hai pane mở cùng lúc dùng chung một key thì đổi tab ở pane này
  // lật luôn pane kia.
  try { localStorage.setItem("orch-tab." + currentWS, name); } catch { /* private mode */ }
  // Quay lại tab agents: xterm cần fit lại (lúc ẩn display:none đo được 0×0).
  if (name === "agents") fitAll();
}
window.switchTab = switchTab;

// ── Knowledge: đồ thị CHỈ ĐỌC (agent, memory, decision). Chỉ GET; kéo node là tương tác duy nhất.
// Force layout tự viết: link kéo, node đẩy nhau, kéo nhẹ về tâm. alpha nguội dần rồi dừng rAF.
const KG_R = { agent: 15, memory: 7, decision: 6 };
const KG_LEN = { owns: 70, recorded: 45, links: 60, asks: 160, tells: 160, looked_up: 120 };
const KG_SAY = { asks: "asked", tells: "reported to" };
let kg = null, kgRaf = 0, kgSeq = 0;

async function kgLoad() {
  const my = ++kgSeq;
  const g = await api("/api/knowledge?" + new URLSearchParams(currentWS ? { workspace_id: currentWS } : {}));
  if (my === kgSeq) kgRender(g);
}

function kgRender(g) {
  const svg = $("kg-svg"), old = new Map((kg ? kg.nodes : []).map((n) => [n.id, n]));
  const w = svg.clientWidth || 800, h = svg.clientHeight || 600;
  const nodes = g.nodes.map((n, i) => {
    const o = old.get(n.id);
    // Xoắn ốc góc vàng: vị trí đầu xác định, không trùng nhau.
    return { ...n, r: KG_R[n.kind] || 6, x: o ? o.x : w / 2 + 12 * Math.sqrt(i + 1) * Math.cos(i * 2.4),
      y: o ? o.y : h / 2 + 12 * Math.sqrt(i + 1) * Math.sin(i * 2.4), vx: 0, vy: 0, fixed: o ? o.fixed : false };
  });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const links = g.links.filter((l) => byId.has(l.source) && byId.has(l.target))
    .map((l) => ({ ...l, s: byId.get(l.source), t: byId.get(l.target) }));
  $("kg-empty").hidden = links.length > 0;
  const shape = (n) => n.kind === "agent" ? `<circle class="kg-agent" r="${n.r}"/>`
    : n.kind === "memory" ? `<rect class="kg-memory" x="${-n.r}" y="${-n.r}" width="${2 * n.r}" height="${2 * n.r}" rx="2"/>`
    : `<path class="kg-decision" d="M0 ${-n.r - 1}L${n.r + 1} 0 0 ${n.r + 1}${-n.r - 1} 0Z"/>`;
  svg.innerHTML = `<g>${links.map((l) => KG_SAY[l.kind]
    ? `<path class="kg-l kg-${l.kind}" marker-end="url(#kg-arrow-${l.kind})" style="stroke-width:${
      Math.min(8, 1.5 + 1.5 * Math.log2(l.count))}px"><title>${esc(l.s.label)} ${KG_SAY[l.kind]} ${esc(l.t.label)} · ${
      l.count}${(l.recent || []).map((m) => "\n" + esc(m)).join("")}</title></path>`
    : l.kind === "looked_up"
    ? `<line class="kg-l kg-looked_up" marker-end="url(#kg-arrow-looked_up)"><title>${esc(l.s.label)} looked up ${
      esc(l.t.label)} · ${l.count}${(l.recent || []).map((q) => "\n" + esc(q)).join("")}</title></line>`
    : `<line class="kg-l kg-${esc(l.kind)}"><title>${esc(l.s.label)} → ${esc(l.t.label)} · ${esc(l.kind)}</title></line>`).join("")
    }</g><g>${nodes.map((n, i) => `<g class="kg-n" data-i="${i}">${shape(n)}<title>${esc(n.label)}${
      n.detail ? "\n" + esc(n.detail) : ""}${(n.gaps || []).length
      ? "\nSearched, found nothing:" + n.gaps.map((q) => "\n" + esc(q)).join("") : ""}</title>${n.kind === "agent"
      ? `<text text-anchor="middle" y="${n.r + 14}">${esc(n.label)}</text>` : ""}</g>`).join("")}</g>`;
  const [lg, ng] = svg.children;
  links.forEach((l, i) => { l.el = lg.children[i]; });
  nodes.forEach((n, i) => { n.el = ng.children[i]; });
  kg = { nodes, links, w, h, alpha: old.size ? 0.3 : 1, drag: null };
  kgDraw();
  kgKick(kg.alpha);
}

function kgKick(a) {
  if (!kg) return;
  kg.alpha = Math.max(kg.alpha, a);
  if (!kgRaf) kgRaf = requestAnimationFrame(kgFrame);
}

function kgFrame() {
  kgRaf = 0;
  if (!kg || $("tab-knowledge").hidden) return;
  kgStep();
  kgDraw();
  if (kg.drag || kg.alpha > 0.02) kgRaf = requestAnimationFrame(kgFrame);
}

function kgStep() {
  const { nodes, links, w, h } = kg, a = kg.alpha;
  for (let i = 0; i < nodes.length; i++) {
    const p = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) {
      const q = nodes[j];
      let dx = q.x - p.x, dy = q.y - p.y, d2 = dx * dx + dy * dy;
      if (d2 > 40000) continue;
      if (d2 < 1) { dx = Math.random() - 0.5; dy = Math.random() - 0.5; d2 = 1; }
      const f = (p.r + q.r) * 6 * a / d2;
      p.vx -= dx * f; p.vy -= dy * f; q.vx += dx * f; q.vy += dy * f;
    }
    p.vx += (w / 2 - p.x) * 0.01 * a; p.vy += (h / 2 - p.y) * 0.01 * a;
  }
  for (const l of links) {
    const dx = l.t.x - l.s.x, dy = l.t.y - l.s.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
    const k = (d - (KG_LEN[l.kind] || 60)) / d * 0.1 * a;
    l.s.vx += dx * k; l.s.vy += dy * k; l.t.vx -= dx * k; l.t.vy -= dy * k;
  }
  for (const n of nodes) {
    if (n.fixed) { n.vx = n.vy = 0; continue; }
    n.vx *= 0.6; n.vy *= 0.6;
    n.x = Math.max(n.r, Math.min(w - n.r, n.x + n.vx));
    n.y = Math.max(n.r, Math.min(h - n.r - (n.kind === "agent" ? 16 : 0), n.y + n.vy));
  }
  if (!kg.drag) kg.alpha *= 0.98;
}

function kgDraw() {
  for (const n of kg.nodes) n.el.setAttribute("transform", `translate(${n.x.toFixed(1)},${n.y.toFixed(1)})`);
  for (const l of kg.links) {
    const { s, t } = l;
    if (!KG_SAY[l.kind]) {
      l.el.setAttribute("x1", s.x.toFixed(1)); l.el.setAttribute("y1", s.y.toFixed(1));
      // looked_up has an arrowhead: stop it at the item's edge.
      const pad = l.kind === "looked_up" ? (t.r + 2) / (Math.hypot(t.x - s.x, t.y - s.y) || 1) : 0;
      l.el.setAttribute("x2", (t.x - (t.x - s.x) * pad).toFixed(1)); l.el.setAttribute("y2", (t.y - (t.y - s.y) * pad).toFixed(1));
      continue;
    }
    // Bend to the left of travel, so A→B and B→A take opposite sides; ends stop at the circles.
    const dx = t.x - s.x, dy = t.y - s.y, d = Math.hypot(dx, dy) || 1, off = Math.max(24, d * 0.2);
    const cx = (s.x + t.x) / 2 + dy / d * off, cy = (s.y + t.y) / 2 - dx / d * off;
    const end = (n, pad) => { const ex = cx - n.x, ey = cy - n.y, e = Math.hypot(ex, ey) || 1;
      return `${(n.x + ex / e * pad).toFixed(1)} ${(n.y + ey / e * pad).toFixed(1)}`; };
    l.el.setAttribute("d", `M${end(s, s.r)}Q${cx.toFixed(1)} ${cy.toFixed(1)} ${end(t, t.r + 2)}`);
  }
}

// Kéo: node theo con trỏ, thả ra thì ghim tại chỗ.
$("kg-svg").addEventListener("pointerdown", (e) => {
  const el = e.target.closest(".kg-n");
  if (!kg || !el || e.button > 0) return;
  const n = kg.nodes[+el.dataset.i], box = $("kg-svg").getBoundingClientRect();
  kg.drag = { n, dx: n.x - (e.clientX - box.left), dy: n.y - (e.clientY - box.top), id: e.pointerId };
  $("kg-svg").setPointerCapture(e.pointerId);
  e.preventDefault();
});
$("kg-svg").addEventListener("pointermove", (e) => {
  const d = kg && kg.drag;
  if (!d || d.id !== e.pointerId) return;
  const box = $("kg-svg").getBoundingClientRect();
  d.n.x = Math.max(d.n.r, Math.min(kg.w - d.n.r, e.clientX - box.left + d.dx));
  d.n.y = Math.max(d.n.r, Math.min(kg.h - d.n.r, e.clientY - box.top + d.dy));
  d.n.fixed = true;
  kgDraw();
  kgKick(0.3);
});
for (const t of ["pointerup", "pointercancel"]) $("kg-svg").addEventListener(t, (e) => {
  if (kg && kg.drag && kg.drag.id === e.pointerId) kg.drag = null;
});
// ── Skill library: read-only. Every change happens by chatting with the librarian. ──
let SKILLS = [], skillOpen = "", skillShow = 0;   // skill in the drawer; its version on show, 0 = the current one
const skillRow = (name) => document.querySelector(`.skill-row[data-skill="${CSS.escape(name)}"]`);
// library dates are UTC ("...Z"), the uses table stores local time: both read as local here.
const skillDate = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16).replace("T", " "); };
const skillWhen = (iso, tail = "") => { const date = skillDate(iso), a = ago(iso);
  return date && `<span class="skill-meta" title="${date}">${a === "now" ? "just now" : a + tail}</span>`; };
// "name (workspace id)" → the name, and nothing for the librarian itself.
const skillBy = (by) => { const n = (by || "").replace(/ \(workspace [^)]*\)$/, ""); return n === "librarian" ? "" : n; };

function skillCard(k) {
  const by = skillBy(k.saved_by), used = k.uses.filter((u) => u.action === "take").length;
  return `<button type="button" class="st-card skill-row" data-skill="${esc(k.name)}" aria-controls="drawer"><span>
    <span class="skill-top"><b title="${esc(k.name)}">${esc(k.name)}</b> <span class="skill-meta">v${esc(k.version)}</span> ${skillWhen(k.saved_at)}
      ${by ? `<span class="skill-meta skill-by">by ${esc(by)}</span>` : ""} <span class="skill-meta skill-n">${used ? `Used by ${used}` : "Not used yet"}</span></span>
    <span>${esc(k.when_to_use)}</span></span></button>`;
}

// SKILL.md → its when-to-use line and the text below the file header.
function skillText(text) {
  const [head, body] = (/^---\n([\s\S]*?)\n---\n([\s\S]*)$/.exec(text) || ["", "", text]).slice(1);
  let when = (/^description: (.*)$/m.exec(head) || ["", ""])[1];
  try { when = JSON.parse(when); } catch { /* not quoted */ }
  return { when, body: body.trim() };
}

function skillBody(k, d) {
  const src = d.source || {}, t = skillText(d.text), by = skillBy(src.saved_by);
  const vers = d.versions.length ? [...d.versions, d.current].map((v) =>
    `<button type="button" class="tab${v === src.version ? " active" : ""}" aria-pressed="${v === src.version}" data-ver="${esc(v)}">v${esc(v)}</button>`).join("") : "";
  const sec = (h, html) => html && `<section class="dr-sec"><h4>${h}</h4>${html}</section>`;
  const uses = (action) => { const li = k.uses.filter((u) => u.action === action).map((u) =>
    `<li>${esc(u.agent)} · v${esc(u.version)} · ${skillWhen(u.ts, " ago")}${u.reason ? ` · ${esc(u.reason)}` : ""}</li>`).join("");
    return li ? `<ul>${li}</ul>` : `<p class="skill-meta">Nobody yet</p>`; };
  return `<dl class="dr-facts"><dt>Saved</dt><dd>${skillWhen(src.saved_at, " ago")}${by ? ` by ${esc(by)}` : ""}</dd>
      ${vers && `<dt>Versions</dt><dd><div class="tabs skill-vers" role="group" aria-label="Versions">${vers}</div></dd>`}</dl>`
    + sec("When to use", `<p>${esc(t.when)}</p>`) + sec("What it says", `<pre>${esc(t.body)}</pre>`)
    + sec("Sources", `<ul>${(src.sources || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`)
    + sec("Rationale", src.rationale ? `<p>${esc(src.rationale)}</p>` : "")
    + sec("Taken by", uses("take")) + sec("Declined by", uses("decline"));
}

function skillRender(removed) {
  const box = $("skill-list"), had = box.contains(document.activeElement) && document.activeElement.dataset.skill;
  $("skill-empty").hidden = SKILLS.length > 0;
  $("skill-n").textContent = SKILLS.length || "";
  homePaint("skill-list", SKILLS.map(skillCard).join(""));
  if (had) skillRow(had)?.focus();   // keep keyboard focus across the redraw
  $("skill-gone").hidden = !removed.length;
  $("skill-gone-n").textContent = `Removed (${removed.length})`;
  homePaint("skill-gone-list", removed.map((k) => `<li><b>${esc(k.name)}</b> ${skillWhen(k.removed_at, " ago")}</li>`).join(""));
}

async function skillLoad() {
  const r = await api("/api/library");
  SKILLS = r.skills;
  skillRender(r.removed);
  if (skillOpen) await (SKILLS.some((k) => k.name === skillOpen) ? skillFetch(skillShow) : closeDrawer());
}

// The version on show stays until the next one has arrived.
async function skillFetch(version) {
  const my = ++drSeq, name = skillOpen;
  const d = await api("/api/library?" + new URLSearchParams({ name, version })).catch((e) => ({ error: lbrErr(e) }));
  if (my !== drSeq) return;
  const old = !d.error && d.source.version !== d.current;
  skillShow = old ? d.source.version : 0;
  $("dr-badge").innerHTML = old ? `<span class="skill-old">Version ${esc(d.source.version)} of ${esc(d.current)}, not the current one</span>
    <button type="button" class="secondary" data-ver="0">Back to current</button>` : "";
  const html = d.error ? `<div class="empty">Could not read this skill: ${esc(d.error)}</div>` : skillBody(SKILLS.find((k) => k.name === name), d);
  if (html !== drHtml) $("dr-body").innerHTML = drHtml = html;   // unchanged: keep the scroll position
}

function skillDetails(name) {
  skillOpen = name; drHtml = "";
  $("dr-title").textContent = name;
  $("dr-badge").innerHTML = "";
  $("dr-body").innerHTML = `<div class="empty">Loading…</div>`;
  $("drawer").classList.add("open");
  $("drawer-overlay").classList.add("open");
  $("drawer").focus({ preventScroll: true });
  skillFetch(0);
}
$("skill-list").addEventListener("click", (e) => {
  const row = e.target.closest(".skill-row");
  if (row) skillDetails(row.dataset.skill);
});
$("drawer").addEventListener("click", async (e) => {
  const v = skillOpen && e.target.closest("[data-ver]");
  if (!v) return;
  await skillFetch(+v.dataset.ver);
  $("dr-body").querySelector('[data-ver][aria-pressed="true"]')?.focus({ preventScroll: true });   // the pressed button was redrawn
});

window.addEventListener("resize", () => {
  if (!kg || $("tab-knowledge").hidden) return;
  kg.w = $("kg-svg").clientWidth || kg.w; kg.h = $("kg-svg").clientHeight || kg.h;
  kgKick(0.1);
});

// Append 1 event live nếu drawer đang mở đúng run đó.
// Trùng kind+summary với row cuối → bump ×N thay vì thêm row (chống spam system lặp).
function appendLiveEvent(ev) {
  if (openRunId == null || ev.run_id !== openRunId) return;
  const body = $("dr-body");
  const empty = body.querySelector(".empty");
  if (empty) body.innerHTML = "";
  const last = body.lastElementChild;
  // tool_result → điền vào card tool_use đang chờ (".tr.pend") thay vì thêm card mới.
  if (ev.kind === "tool_result" && last && last.dataset.kind === "tool_use") {
    const tr = last.querySelector(".tr.pend");
    if (tr) {
      tr.textContent = ev.summary;
      tr.classList.remove("pend");
      if ((ev.summary || "").startsWith("⚠")) tr.classList.add("err");
      last.querySelector(".t").textContent = shortTime(ev.ts);
      scrollDrawerBottom();
      return;
    }
  }
  if (last && last.dataset.kind === ev.kind && last.dataset.sum === ev.summary) {
    const n = (+last.dataset.n || 1) + 1;
    last.dataset.n = n;
    const rep = last.querySelector(".rep");
    rep.hidden = false; rep.textContent = "×" + n;
    last.querySelector(".t").textContent = shortTime(ev.ts);
  } else {
    body.insertAdjacentHTML("beforeend", evRow({ kind: ev.kind, summary: ev.summary, ts: ev.ts }));
    // Run dài để mở drawer cả buổi: giữ 500 dòng cuối, đầy đủ thì xem lại bằng cách mở run.
    while (body.childElementCount > 500) body.firstElementChild.remove();
  }
  scrollDrawerBottom();
}

// Row thinking/tool dài bị clamp — click để mở/thu (bỏ qua khi đang bôi đen copy).
$("dr-body").addEventListener("click", (e) => {
  if (getSelection().toString()) return;
  const row = e.target.closest(".ev");
  if (row) row.classList.toggle("open");
});

// ── Data ───────────────────────────────────────────────────────────────────

// Ghép query workspace filter + phân trang (luôn offset=0, lấy từ đầu đến `shown` record —
// nhờ vậy SSE refresh giữ nguyên số đang xem, không nhảy trang).
function pagedQuery(shown) {
  const ws = currentWS ? "workspace_id=" + encodeURIComponent(currentWS) + "&" : "";
  return `?${ws}limit=${shown}&offset=0`;
}

// Shell không mở SSE (xem chú thích connectSSE) → pill trạng thái bám kết quả fetch.
function setConn(ok) {
  const el = $("conn");
  if (!el) return;
  el.className = "pill " + (ok ? "live" : "dead");
  el.textContent = ok ? "Live" : "offline";
}

// Một lượt refresh một lúc: lượt chậm mà lượt mới vẫn chen vào là chồng fetch + dựng canvas lên
// nhau. Mọi lời gọi trong lúc đang chạy gộp thành ĐÚNG một lượt chạy sau, và nhận promise của lượt
// đó — ai await (vd tạo workspace xong mở tab của nó) vẫn thấy dữ liệu mới.
let refreshRun = null, refreshNext = null, refreshDirty = false;
const refreshLog = [];   // thời điểm các lượt refresh — bảng Performance đếm theo phút

function refreshAll() {
  if (refreshRun) {
    refreshNext ??= refreshRun.then(() => { refreshNext = null; return refreshAll(); });
    return refreshNext;
  }
  refreshDirty = false;
  refreshLog.push(Date.now());
  if (refreshLog.length > 600) refreshLog.shift();
  refreshRun = refreshNow().finally(() => { refreshRun = null; });
  return refreshRun;
}

async function refreshNow() {
  try {
    // Group chỉ có ở shell — pane không có màn Home nên không tốn một lượt gọi cho nó.
    const [workspaces, health, groups, homeSessions, homeSignals] = await Promise.all(
      [api("/api/workspaces"), api("/health"), PANE ? [] : api("/api/groups"),
       // Home của shell: không lọc workspace = mọi workspace. Chỉ trang đầu 200 signal mới nhất.
       PANE ? [] : api("/api/sessions"), PANE ? {} : api("/api/signals?limit=200")]);
    if (!PANE) GROUPS = groups;
    if (health.daily_allow_step) DAILY_STEP = health.daily_allow_step;
    if (health.default_effort) DEFAULT_EFFORT = health.default_effort;
    if (health.pair_signal_cap) PAIR_CAP = health.pair_signal_cap;
    if (health.pair_signal_window_min) PAIR_WINDOW_MIN = health.pair_signal_window_min;
    $("dry").hidden = !health.dry_run;
    renderPlan(health.plan_usage);

    if (!PANE) {
      // Workspace bị xoá ở nơi khác → đóng tab của nó, đừng để iframe trỏ vào hư không.
      const live = new Set(workspaces.map((w) => w.id));
      if (OPEN.some((id) => !live.has(id))) {
        OPEN = OPEN.filter((id) => live.has(id));
        if (!OPEN.length) ACTIVE = -1;
        shellSave();
      }
      // shortcut: /api/team chỉ trả MỘT workspace, nên gọi từng cái — chỉ workspace có director
      // từng giao việc. Nhiều workspace có đội thì nên có endpoint gộp.
      const teamWs = [...new Set(homeSessions.filter((x) => x.subtasks && x.subtasks.total)
        .map((x) => x.workspace_id))];
      const subs = await Promise.all(teamWs.map((w) =>
        api("/api/team?workspace_id=" + encodeURIComponent(w))
          .then((t) => (t.subtasks || []).map((x) => ({ ...x, workspace_id: w }))).catch(() => [])));
      HOME = { sessions: homeSessions, signals: homeSignals.items || [], subtasks: subs.flat(), now: health.now || "" };
      if (health.now) teamSkew = Date.now() - new Date(health.now).getTime();
      if (MINI) { WORKSPACES = workspaces; miniRender(); return; }
      renderWorkspaces(workspaces);
      setConn(true);
      return;   // shell không đụng tới sessions/signals/runs — pane lo phần đó
    }

    // Workspace của pane này biến mất → nhờ shell đóng tab (pane không tự đóng được).
    if (!workspaces.some((w) => w.id === currentWS)) {
      try { parent.postMessage({ t: "gone", ws: currentWS }, location.origin); } catch { /* không có shell */ }
      return;
    }
    renderWorkspaces(workspaces);
    $("ws-detail-view").hidden = false;
    $("hdr-ws").hidden = false;

    const q = wsQuery();
    const [sessions, signals, runs, vsc] = await Promise.all([
      api("/api/sessions" + q),
      api("/api/signals" + pagedQuery(sigShown)),
      api("/api/runs" + pagedQuery(runsShown)),
      api("/api/editor").catch(() => []),
    ]);
    editorCards = Array.isArray(vsc) ? vsc : [];
    // Phiên của đội (sub-agent, verifier, reflect) không phải agent để chat: không terminal trên
    // canvas, không chip trên thanh cửa sổ, không làm đích signal — gom vào tab Team.
    const work = sessions.filter((s) => !s.team);
    CREW = {};
    for (const s of sessions)
      if (s.team && s.status === "running") CREW[s.team.director] = (CREW[s.team.director] || 0) + 1;
    const crewN = Object.values(CREW).reduce((a, b) => a + b, 0);
    $("team-live").hidden = !crewN;
    $("team-live").textContent = crewN;
    cvRuns = runs.items;
    renderCanvas(work, signals.items);
    wsLoadTick();
    if (paneFocusSid) paneFocusTry();
    renderAttn(work, signals.items);
    fillSignalForm(work);
    if (teamVisible()) teamLoad().catch(() => {});
    sigHasMore = signals.has_more; runsHasMore = runs.has_more;
    actSignals = signals.items; actRuns = runs.items; actSessions = sessions;
    if (boardVisible()) boardLoad().catch(() => {});
    renderActivity();
  } catch (e) {
    console.error(e); if (!PANE) setConn(false); wsLoadEnd();
    if (MINI) $("mini-state").innerHTML = badge("offline", "b-red");
  }
}

// ── Team: đội sub-agent của director (pstack) ────────────────────────────────
// Director giao việc (spawn_subagent), mỗi sub-agent một worktree, verifier độc lập kiểm hợp đồng
// "Done means" rồi mới tính là xong. Tab này chỉ NHÌN và điều khiển — luật nằm ở team.py.
// Nút gọi theo VỊ TRÍ trong teamView (giống Unregistered): id lấy từ DB, esc() không chặn dấu '.
let TEAM = null;          // /api/team của workspace này (chỉ nạp khi tab Team đang mở)
let teamView = [];        // subtask đang hiện, theo thứ tự trên màn hình
let CREW = {};            // director id → số phiên đội đang chạy (badge trên card, số trên tab)
const ST_BADGE = { queued: "b-gray", running: "b-blue", verifying: "b-blue", fixing: "b-amber",
                   passed: "b-green", failed: "b-red", cancelled: "b-gray" };
const ST_ACTIVE = ["queued", "running", "verifying", "fixing"];
const ST_STAGES = ["Start", "Build", "Verify", "Done"];

const teamVisible = () => !$("tab-team").hidden;
// Timestamp của server là giờ local KHÔNG múi; trình duyệt ở múi khác (mở qua tunnel) đọc lệch đúng
// số giờ chênh. teamSkew = đồng hồ trình duyệt − đồng hồ server, đo mỗi lần nạp /api/team.
let teamSkew = 0;
const secsSince = (iso) => iso
  ? Math.max(0, Math.round((Date.now() - teamSkew - new Date(iso).getTime()) / 1000)) : 0;

// ── Đồng hồ context / cache hit / plan usage ─────────────────────────────────
// Server gom từ statusLine của terminal (PUT /api/meters) và usage của run nền, đẩy qua SSE
// 'meter' / 'plan_usage'. Cập nhật TẠI CHỖ: run nền bắn một event mỗi lượt gọi API, dựng lại
// canvas theo từng cái là đúng cái giá mà run_event đã phải né.
const pctTxt = (v) => `${Math.round(v)}%`;

function meterParts(m) {
  if (!m) return null;
  const ctx = m.pct != null ? pctTxt(m.pct) : m.tokens ? `${Math.round(m.tokens / 1000)}k ctx` : "";
  const text = [ctx, m.cache_hit != null ? `cache ${pctTxt(m.cache_hit * 100)}` : ""].filter(Boolean).join(" · ");
  if (!text) return null;
  const tip = [
    m.tokens != null ? `Context: ${m.tokens.toLocaleString()} tokens`
      + (m.window ? ` of ${m.window.toLocaleString()}` : " (window size unknown until the terminal reports it)") : "",
    m.cache_hit != null ? `Prompt cache hit: ${pctTxt(m.cache_hit * 100)}` : "",
    m.cost != null ? `Cost: $${m.cost.toFixed(2)} (${m.cost_src === "run" ? "last background run" : "this terminal"})` : "",
    `Updated ${new Date(m.updated * 1000).toLocaleTimeString()}`].filter(Boolean).join("\n");
  return { text, tip };
}

function meterHtml(s) {
  const p = meterParts(s.meter);
  return `<span class="ctx-meter" data-meter="${esc(s.id)}"${p ? ` title="${esc(p.tip)}"` : " hidden"}>${p ? esc(p.text) : ""}</span>`;
}

function meterLive(ev) {
  const s = (cvLast.sessions || []).find((x) => x.id === ev.session_id);
  if (s) s.meter = ev.meter;
  const p = meterParts(ev.meter);
  for (const el of document.querySelectorAll(`.ctx-meter[data-meter="${CSS.escape(ev.session_id)}"]`)) {
    el.hidden = !p; el.textContent = p ? p.text : ""; el.title = p ? p.tip : "";
  }
}

function renderPlan(plan) {
  const w = [["five_hour", "5h", "5-hour"], ["seven_day", "week", "Weekly"]]
    .filter(([k]) => plan?.[k]?.used_percentage != null);
  const el = $("plan-usage");
  el.hidden = !w.length;
  el.textContent = w.map(([k, l]) => `${l} ${pctTxt(plan[k].used_percentage)}`).join(" · ");
  el.title = !w.length ? "" : "Claude plan usage (whole account)\n" + w.map(([k, , n]) => `${n} limit: ${pctTxt(plan[k].used_percentage)} used`
    + (plan[k].resets_at ? `, resets ${new Date(plan[k].resets_at * 1000).toLocaleString()}` : "")).join("\n");
  el.classList.toggle("warn", w.some(([k]) => plan[k].used_percentage >= 80));
}

function crewBadge(s) {
  const n = CREW[s.id];
  return n ? `<button class="crew-badge" onclick="event.stopPropagation(); inspShowTeam('${esc(s.id)}')"
    title="Sub-agents this agent delegated to are working — see them in its panel">${n} sub-agent${n > 1 ? "s" : ""}</button>` : "";
}

// ── Đội của director, ngay trong panel của nó ──────────────────────────────
// Người dùng không phải mở tab Team để xem sub-agent: chọn director trên canvas (hoặc bấm badge
// "N sub-agents" trên card) là thấy việc đang chạy + vài việc xong gần nhất. Tab Team vẫn giữ toàn
// cảnh workspace và phần cài đặt (model theo vai, đồ thị bàn giao, reflect).
let inspView = [];        // subtask đang hiện trong panel, theo thứ tự trên màn hình
let INSP_TEAM = null;     // {sid, data, at} — /api/team/director/<sid> lần nạp gần nhất
let inspTeamBusy = null;

function inspTeamSec(s) {
  if (!(s.subtasks && s.subtasks.total)) { inspView = []; return ""; }
  if (!INSP_TEAM || INSP_TEAM.sid !== s.id || Date.now() - INSP_TEAM.at > 2000) inspTeamLoad(s.id);
  const n = s.subtasks.active;
  return `<div class="insp-sec" id="insp-team" data-st="insp-team">
      <div class="insp-team-h"><h4>Team</h4><span class="hint">${n ? `${n} active` : "nothing running"}</span>
        <button class="insp-link" onclick="switchTab('team')">Open Team tab</button></div>
      <div id="insp-team-list" class="insp-team">${inspTeamHtml(s.id)}</div>
    </div>`;
}

function inspTeamHtml(sid) {
  if (!INSP_TEAM || INSP_TEAM.sid !== sid) { inspView = []; return `<div class="hint">Loading…</div>`; }
  const d = INSP_TEAM.data;
  inspView = d.subtasks;
  const more = d.total > d.subtasks.length ? `<div class="hint">${d.total - d.subtasks.length} older in the Team tab.</div>` : "";
  return (d.subtasks.map(inspTeamRow).join("")
    || `<div class="hint">Nothing delegated yet.</div>`) + more;
}

// Một việc = một nút hai dòng; mọi thứ khác (kể cả Cancel) ở drawer.
function inspTeamRow(s, i) {
  const live = ST_ACTIVE.includes(s.status), since = live ? s.created_at : s.ended_at || s.updated_at;
  const title = esc(s.title || s.brief.split("\n")[0] || s.id);
  return `<div data-st="${esc(s.id)}"><button class="insp-st st-details" onclick="teamDetails(${i}, 'i')" aria-controls="drawer" title="${title}">
    <span class="t">${title}</span>
    <span class="m">${badge(s.cleaned ? "merged" : s.discarded ? "discarded" : esc(s.status), ST_BADGE[s.status])}
      ${live ? stProg(stStages(s)) : ""}<span class="st-age" data-since="${esc(since)}"${live ? "" : ` data-ago="1"`}>${
      fmtAge(secsSince(since))}${live ? "" : " ago"}</span></span></button></div>`;
}

async function inspTeamLoad(sid, force) {
  if (inspTeamBusy && !force) return inspTeamBusy;
  inspTeamBusy = (async () => {
    try {
      const data = await api(`/api/team/director/${encodeURIComponent(sid)}`);
      if (data.now) teamSkew = Date.now() - new Date(data.now).getTime();
      INSP_TEAM = { sid, data, at: Date.now() };
      const box = $("insp-team-list");
      if (box && selSid === sid) keepOpen(box, () => { box.innerHTML = inspTeamHtml(sid); });
      drRefresh(data.subtasks);
    } catch (e) { console.error(e); }
    finally { inspTeamBusy = null; }
  })();
  return inspTeamBusy;
}

// Panel dựng lại mỗi lần refresh; <details> người dùng đang mở (findings, báo cáo) phải mở lại đúng
// chỗ, không thì cứ vài giây là gập mất thứ họ đang đọc. Nút đang giữ focus cũng vậy.
const FOCUSABLE = "button, summary, select, input";
function keepOpen(box, rebuild) {
  const key = (d) => { const c = d.closest("[data-st]"); return c ? c.dataset.st + "|" + [...c.querySelectorAll("details")].indexOf(d) : ""; };
  const open = new Set([...box.querySelectorAll("details[open]")].map(key));
  const at = box.contains(document.activeElement) ? document.activeElement : null;
  const card = at && at.closest("[data-st]");
  const nth = card ? [...card.querySelectorAll(FOCUSABLE)].indexOf(at) : -1;
  rebuild();
  if (nth >= 0) {
    const el = box.querySelector(`[data-st="${CSS.escape(card.dataset.st)}"]`);
    const b = el && el.querySelectorAll(FOCUSABLE)[nth];
    if (b) b.focus({ preventScroll: true });
  }
  if (open.size) box.querySelectorAll("details").forEach((d) => { if (open.has(key(d))) d.open = true; });
}

function inspShowTeam(sid) {
  inspTabSel = "overview";
  selectNode(sid);
  if ($("ag-side-btn").offsetParent) sideOpen(true);   // cửa sổ hẹp: panel nằm trong lớp phủ
  requestAnimationFrame(() => { const el = $("insp-team"); if (el) el.scrollIntoView({ block: "start",
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }); });
}
window.inspShowTeam = inspShowTeam;

// Tab Team nạp từng trang 10 card / 10 quyết định. Quyết định: cuộn tới đáy thì nạp tiếp; card: bấm nút,
// vì workflow và cột quyết định nằm DƯỚI pipeline, tự nạp thì chúng chạy mãi. Lọc và đếm ở server.
const TEAM_PAGE = 10;
let teamSeq = 0, teamGen = 0, teamObs = null;
const teamBusy = { subtasks: false, decisions: false };
const TEAM_MORE = { subtasks: "team-board-more", decisions: "team-dec-more" };
const TEAM_MORE_TXT = { subtasks: "Show older tasks", decisions: "" };

function teamUrl(p) {
  const dir = $("team-dir").hidden ? "" : $("team-dir").value;
  return "/api/team?" + new URLSearchParams({ ...(currentWS ? { workspace_id: currentWS } : {}),
    filter: $("team-filter").value, director_id: dir, wf_status: $("wf-filter").value, ...p });
}

// Refresh nạp lại từ đầu ĐÚNG số đã hiện (làm tròn lên 10): card cập nhật tại chỗ, không co về 10
// mà nhảy mất chỗ đang cuộn.
async function teamLoad(reset) {
  const my = ++teamSeq;
  const n = (k) => reset || !TEAM ? TEAM_PAGE : Math.min(200, Math.max(TEAM_PAGE, Math.ceil(TEAM[k].length / TEAM_PAGE) * TEAM_PAGE));
  let t;
  try { t = await api(teamUrl({ sub_limit: n("subtasks"), sub_offset: 0, dec_limit: n("decisions"), dec_offset: 0 })); }
  catch (e) { console.error(e); return; }
  if (my !== teamSeq) return;     // lần nạp sau đã chạy, bản này cũ
  TEAM = t;
  if (TEAM.now) teamSkew = Date.now() - new Date(TEAM.now).getTime();
  teamRender();
}

window.teamLoad = teamLoad;
function teamReset() { teamGen++; $("tab-team").scrollTop = 0; teamLoad(true); }
window.teamReset = teamReset;

async function teamMore(k) {
  if (!TEAM || teamBusy[k] || !TEAM[k + "_more"]) return;
  const gen = teamGen, sub = k === "subtasks";
  teamBusy[k] = true;
  $(TEAM_MORE[k]).textContent = "Loading…";
  try {
    const t = await api(teamUrl(sub ? { sub_limit: TEAM_PAGE, sub_offset: TEAM.subtasks.length, dec_limit: 1 }
      : { dec_limit: TEAM_PAGE, dec_offset: TEAM.decisions.length, sub_limit: 1 }));
    if (gen !== teamGen || !TEAM) return;
    // Có việc mới chen vào đầu thì trang sau lặp lại card cuối — bỏ trùng theo id.
    const have = new Set(TEAM[k].map((x) => x.id));
    TEAM[k].push(...t[k].filter((x) => !have.has(x.id)));
    TEAM[k + "_more"] = t[k + "_more"];
    if (sub) Object.assign(TEAM, { counts: t.counts, stats: t.stats });
  } catch (e) { console.error(e); return; }   // không render: tránh thử lại liên tục
  finally { teamBusy[k] = false; $(TEAM_MORE[k]).textContent = TEAM_MORE_TXT[k]; }
  teamRender();
}
window.teamMore = teamMore;

// Quan sát lại sau mỗi lần dựng: observe() mới luôn báo trạng thái hiện tại, nên nạp xong mà đáy
// vẫn trong tầm nhìn thì nạp tiếp. Chưa cuộn thì chưa nạp (cột quyết định ngắn, đáy của nó lộ
// ngay từ đầu) — trừ khi tab không đủ dài để cuộn.
function teamSentinels() {
  const box = $("tab-team");
  const more = $(TEAM_MORE.decisions);
  const watch = () => { teamObs.unobserve(more); teamObs.observe(more); };
  if (!teamObs) {
    teamObs = new IntersectionObserver((es) => es.forEach((e) => {
      if (e.isIntersecting && (box.scrollTop > 0 || box.scrollHeight <= box.clientHeight))
        teamMore("decisions");
    }), { root: box });
    // Đáy đã lộ sẵn lúc scrollTop = 0 thì cuộn không đổi giao cắt, observer im — hỏi lại khi cuộn.
    let scrolled = false;
    box.addEventListener("scroll", () => { const s = box.scrollTop > 0; if (s && !scrolled) watch(); scrolled = s; }, { passive: true });
  }
  for (const k of ["subtasks", "decisions"]) {
    $(TEAM_MORE[k]).hidden = !TEAM[k + "_more"];
    $(TEAM_MORE[k]).textContent = teamBusy[k] ? "Loading…" : TEAM_MORE_TXT[k];
  }
  watch();
}

// Ô nào đang gõ / select nào đang mở thì KHÔNG dựng lại: SSE refresh liên tục, dựng lại là mất chữ.
const teamEditing = () => {
  const a = document.activeElement;
  return a && $("tab-team").contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName);
};

// Cột của bảng theo trạng thái. cancelled chỉ hiện khi lọc "All", nằm chung cột Failed.
const TB_COLS = [["building", "Building", ["queued", "running", "fixing"]], ["verifying", "Verifying", ["verifying"]],
                 ["passed", "Passed", ["passed"]], ["failed", "Failed", ["failed", "cancelled"]]];

const tbCol = (s) => TB_COLS.find(([, , sts]) => sts.includes(s.status))[0];
let teamAt = new Map();   // id → cột ở lần dựng trước, để biết card nào vừa đổi cột

function teamBoard() {
  const show = teamView = TEAM.subtasks, c = TEAM.counts;
  keepOpen($("team-board"), () => {
    $("team-board").innerHTML = TB_COLS.map(([k, label]) => {
      const cards = show.map((s, i) => [s, i]).filter(([s]) => tbCol(s) === k);
      return `<div class="tb-col"><div class="tb-head"><span class="tb-dot ${k}"></span>${label}
          <span class="n">${k === "failed" ? c.failed + c.cancelled : c[k]}</span></div>
        ${cards.map(([s, i]) => stCard(s, i)).join("") || `<div class="tb-empty">None</div>`}</div>`;
    }).join("");
  });
}

// Card đổi cột thì trượt sang cột mới (View Transitions API); không có API, hoặc người dùng tắt chuyển
// động, thì dựng lại như thường. parts: [tên, selector] của những gì được chụp. draw() đọc dữ liệu lúc chạy:
// lần dựng bị hoãn không đè bản mới hơn.
function slideMoved(parts, draw) {
  if (!parts.length || !document.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) return draw();
  const mark = (on) => parts.forEach(([name, sel]) => {
    const el = document.querySelector(sel);
    if (el) el.style.viewTransitionName = on ? CSS.escape(name) : "";
  });
  mark(true);
  const vt = document.startViewTransition(() => { draw(); mark(true); });
  vt.ready.catch(() => {});      // bị bỏ qua (tab ẩn, lần mới hơn): card vẫn được dựng, chỉ không trượt
  vt.finished.finally(() => mark(false));
}
function teamBoardMove() {
  const moved = TEAM.subtasks.filter((s) => teamAt.has(s.id) && teamAt.get(s.id) !== tbCol(s));
  teamAt = new Map(TEAM.subtasks.map((s) => [s.id, tbCol(s)]));
  slideMoved(moved.map((s) => [s.id, `#team-board [data-st="${CSS.escape(s.id)}"]`]), teamBoard);
}

function teamRender() {
  if (!TEAM) return;
  if (!teamEditing()) teamForms();
  const st = TEAM.stats;
  $("team-stats").innerHTML = `<b>${st.sent_back_24h}</b> sent back to fix · 24 h`;
  $("team-head").hidden = $("team-pipe").hidden = !st.total;
  $("team-empty").hidden = !!st.total;
  teamBoardMove();
  drRefresh(TEAM.subtasks);

  const wf = TEAM.workflows || [];
  const defs = TEAM.workflow_defs || [];
  $("team-wf").hidden = !wf.length && !defs.length;
  // Chưa giao việc nào: chỉ giữ phần dưới nào thật sự có nội dung (luật nhắn tin có nghĩa khi đã có agent).
  $("team-log").hidden = !st.total && !TEAM.decisions.length;
  $("team-rules").hidden = !st.total && !TEAM.directors.length;
  $("team-main").hidden = $("team-wf").hidden && $("team-log").hidden && $("team-rules").hidden;
  keepOpen($("team-wf-defs"), () => { $("team-wf-defs").innerHTML = defs.map(wfDefCard).join(""); });
  keepOpen($("team-wf-runs"), () => { $("team-wf-runs").innerHTML = wf.map(wfCard).join("") || wfEmpty(); });

  keepOpen($("team-decisions"), () => {
    $("team-decisions").innerHTML = TEAM.decisions.map((d) => `<li data-st="d${d.id}">
        <div class="when"><span class="st-age" data-since="${esc(d.ts)}" data-ago="1" title="${esc(shortDateTime(d.ts))}">${fmtAge(secsSince(d.ts))} ago</span> · ${esc(d.session_name || "?")}${d.subtask_id ? ` · ${esc(d.subtask_id)}` : ""}</div>
        <b>${esc(d.decision)}</b>
        ${d.reason ? `<div class="why">${esc(d.reason)}</div>` : ""}
        ${d.evidence ? `<details><summary>Evidence</summary><pre class="tm-pre">${esc(d.evidence)}</pre></details>` : ""}
      </li>`).join("") || `<li class="hint">No decisions logged yet. Directors and sub-agents log them with record_decision.</li>`;
  });
  teamSentinels();
  $("tg-edges").innerHTML = TEAM.edges.map((e, i) => `<span class="tg-edge">${esc(e.from_role)} → ${esc(e.to_role)}
      <button title="Remove this edge" onclick="teamEdgeDel(${i})">${ic("x", "sm")}</button></span>`).join("")
    || `<span class="hint">No edges. ${TEAM.graph_mode === "enforced" ? "Enforced with no edges: agents cannot signal each other." : "Open: any agent may signal any other."}</span>`;
  const ne = TEAM.edges.length;
  $("trs-graph").textContent = `${TEAM.graph_mode === "enforced" ? "Enforced" : "Open"} · ${ne} link${ne === 1 ? "" : "s"}`;
  $("trs-models").textContent = `Builders run ${(TEAM.team_models || []).map(modelLabel).join(", ")}, verifiers ${modelLabel(TEAM.team_model)} · learned start: ${
    Object.entries(TEAM.learned_effort || {}).map(([p, e]) => `${p} ${e}`).join(", ")}`;
  const np = TEAM.proposals.filter((p) => p.status === "pending").length;
  $("trs-props").textContent = np ? `${np} suggestion${np === 1 ? "" : "s"} to review` : "Reflect on failed runs";
  $("trs-props").classList.toggle("warn", !!np);
  $("trs-sum").textContent = $(np ? "trs-props" : "trs-graph").textContent;
  $("trs-sum").classList.toggle("warn", !!np);
  keepOpen($("team-proposals"), () => {
    $("team-proposals").innerHTML = TEAM.proposals.map((p, i) => `<div class="tp" data-st="p${p.id}">
      <div class="st-top">${badge(p.status, { pending: "b-amber", approved: "b-green", rejected: "b-gray" }[p.status])}
        <b title="${esc(p.path)}">${esc(p.target.replace(/^role:.*/, "role SKILL").replace("playbook:", "playbook · "))}</b>
        <span class="hint">${esc(shortDateTime(p.created_at).slice(5, 16))}</span></div>
      ${p.rationale ? `<div>${esc(p.rationale)}</div>` : ""}
      <details${p.status === "pending" ? " open" : ""}><summary>Diff · ${esc(p.path)}</summary><pre>${diffHtml(p.diff)}</pre></details>
      ${p.status === "pending" ? `<div class="st-acts"><button class="secondary" onclick="teamDecide(${i}, true)">Approve and write</button>
        <button class="secondary" onclick="teamDecide(${i}, false)">Reject</button></div>` : ""}
    </div>`).join("") || `<span class="hint">No proposals yet.</span>`;
  });
}

function stStages(s) {
  const at = { queued: -2, running: 1, fixing: 1, verifying: 2, passed: 4, failed: -1, cancelled: -2 }[s.status];
  if (at === -2) return ST_STAGES.map(() => "");
  if (at === -1) {     // hỏng ở đâu: có verifier rồi = hỏng ở khâu kiểm, chưa = hỏng lúc làm
    const k = s.verifier_id ? 2 : 1;
    return ST_STAGES.map((_, j) => j < k ? "done" : j === k ? "bad" : "");
  }
  return ST_STAGES.map((_, j) => j < at ? "done" : j === at ? "now" : "");
}

// span, không phải div: card của Board là một <button>.
function stProg(stages, was) {
  return `<span class="st-prog" title="${ST_STAGES.map((l, j) => l + (stages[j] === "now" ? " (now)" : "")).join(" → ")}">${
    stages.map((c, j) => `<span class="${c}${c === "done" && was && was[j] !== "done" ? " fill" : ""}"></span>`).join("")}</span>`;
}

// Vài dòng đầu cho ô tóm tắt trên card; `lệnh` trong backtick hiện mono.
const stLines = (t, k) => String(t || "").split("\n").map((l) => l.trim()).filter(Boolean).slice(0, k)
  .map((l) => esc(l).replace(/`([^`]+)`/g, "<code>$1</code>")).join("<br>");

// "Opus 5.6" + "high → xhigh", và lời giải thích của server ("stepped up 1 level…") tách riêng cho tooltip.
function stModel(s) {
  const [effort, why] = (s.effort_line || "").replace(/^effort: /, "").split(" (");
  return { line: [s.model && modelLabel(s.model), effort].filter(Boolean).join(" · "), why: (why || "").replace(/\)$/, "").replace("stepped up", "raised") };
}
const stAttempt = (s) => `Attempt ${Math.min(s.attempts + 1, s.max_attempts)} of ${s.max_attempts}`;
const stBtn = (cls, fn, label, tip) => `<button class="${cls}" onclick="${fn}"${tip ? ` title="${tip}"` : ""}>${label}</button>`;
const stCanDiff = (s) => s.branch && !s.discarded && !s.cleaned;
const stWas = {};   // các khâu ở lần dựng trước, để khâu vừa xong đầy lên một lần

// Nút gọi theo (vị trí, nơi): "t" card của tab Team (teamView), "i" hàng trong panel của director (inspView),
// "d" việc đang mở trong drawer. Nhờ vậy hai danh sách khác thứ tự không bấm nhầm việc của nhau.
// Mặt card chỉ có thứ cần để lướt; mọi thứ khác nằm trong drawer (teamDetails).
function stCard(s, i) {
  const v = s.verdict || {};
  const live = ST_ACTIVE.includes(s.status);
  const stages = stStages(s), was = stWas[s.id];
  stWas[s.id] = stages;
  const lastLine = s.last ? `${EV_ICON[s.last.kind] || "·"} <span class="s" title="${esc(s.last.summary)}">${esc(s.last.summary)}</span>`
    : `<span class="s">${s.status === "queued" ? "Queued" : "starting…"}</span>`;
  const since = live ? s.created_at : s.ended_at || s.updated_at;
  const m = stModel(s);
  const main = live ? stBtn("danger", `teamCancel(${i}, 't')`, "Cancel")
    : s.status === "passed" && stCanDiff(s) ? stBtn("secondary", `teamDiff(${i}, 't')`, "Diff") : "";
  const state = s.status === "cancelled" ? "cancelled" : s.cleaned ? "merged" : s.discarded ? "discarded" : "";
  return `<article class="st-card s-${esc(s.status)}" data-st="${esc(s.id)}">
    <div class="st-top"><span class="st-chip">${esc(s.kind === "handoff" ? "handoff" : s.playbook)}</span></div>
    <div class="st-title">${esc(s.title || s.brief.split("\n")[0] || s.id)}</div>
    ${live ? `<div class="st-live" id="tstl-${i}">${lastLine}</div>
    ${stProg(stages, was)}` : ""}
    ${s.status === "verifying" && s.done_when ? `<div class="st-box"><div>Done means</div><p>${stLines(s.done_when, 2)}</p></div>` : ""}
    ${s.status === "failed" && (v.findings || v.evidence || s.reason) ? `<div class="st-box bad"><div>${v.verdict ? "Verifier found" : "Stopped"}</div>
        <p>${stLines(v.findings || v.evidence || s.reason, 3)}</p></div>` : ""}
    ${m.line ? `<div class="st-line"${m.why ? ` title="Effort ${esc(m.why)}"` : ""}>${esc(m.line)}</div>` : ""}
    <div class="st-line">${stAttempt(s)}${since ? ` · <span class="st-age" data-since="${esc(since)}"${
      live ? ` title="Running for"` : ` data-ago="1" title="Finished"`}>${fmtAge(secsSince(since))}${live ? "" : " ago"}</span>` : ""}</div>
    <div class="st-acts">${main}<button class="secondary st-details" onclick="teamDetails(${i}, 't')" aria-controls="drawer">Details</button>${
      state ? `<span class="st-state">${state}</span>` : ""}</div></article>`;
}

// ── Chi tiết một việc, trong drawer bên phải ────────────────────────────────
// Mở từ card: drSt giữ chính việc đó (không phải vị trí), nên danh sách đổi thứ tự dưới drawer thì các
// nút Diff / Discard vẫn trỏ đúng việc.
function drFrom(s, sc) {
  if (sc !== "d") drSc = sc;
  drSt = s; drShow = false;
  $("dr-back").hidden = sc !== "d";
  return ++drSeq;
}

function teamDetails(i, sc) {
  const s = stOf(i, sc);
  if (!s) return;
  drFrom(s, sc);
  drShow = true; drHtml = "";
  $("dr-back").hidden = true;
  openRunId = null;
  drRender();
  $("dr-body").scrollTop = 0;
  $("drawer").classList.add("open");
  $("drawer-overlay").classList.add("open");
  $("drawer").focus({ preventScroll: true });
}
window.teamDetails = teamDetails;

// Việc đang mở vừa có bản mới: cập nhật tại chỗ, chỉ dựng lại khi có gì khác (giữ chỗ cuộn, vùng bôi đen).
function drRefresh(list) {
  const s = drSt && list.find((x) => x.id === drSt.id);
  if (!s) return;
  drSt = s;
  if (drShow) drRender();
}

function drRender() {
  const s = drSt, v = s.verdict || {}, m = stModel(s), live = ST_ACTIVE.includes(s.status);
  const acts = [
    s.session_id && stBtn("secondary", "teamRun('b')", "Builder run", "Open the builder's latest run"),
    s.verifier_id && stBtn("secondary", "teamRun('v')", "Verifier run", "Open the verifier's latest run"),
    stCanDiff(s) && stBtn("secondary", "teamDiff(0, 'd')", "Diff"),
    s.status === "passed" && stCanDiff(s) && stBtn("secondary", "teamCopyMerge(0, 'd')", "Copy merge", "Copy the merge command"),
    !live && s.worktree && !s.discarded && !s.cleaned
      && stBtn("secondary", "teamDiscard(0, 'd')", "Discard", "Remove the worktree and delete its branch"),
    live && drSc === "i" && stBtn("danger", "teamCancel(0, 'd')", "Cancel"),   // card của tab Team có nút này trên mặt
  ].filter(Boolean).join("");
  const facts = [
    ["Result", s.status === "passed" ? ["Director notified", s.cleaned ? "merged · cleaned up"
      : s.discarded ? "discarded, worktree and branch removed" : stCanDiff(s) && "waiting to merge"].filter(Boolean).join(" · ") : s.reason],
    ["Branch", s.branch ? s.branch + (s.discarded ? " (discarded)" : "") : s.status === "queued" ? "" : s.playbook === "investigate" ? "none, read-only"
      : s.kind === "subagent" ? "no worktree: the director's folder is not a git repository" : ""],
    [v.verdict === "PASS" ? "Verified commit" : "Checked commit", v.sha],
    ["Model", m.line + (m.why ? ` (${m.why})` : "")],
    ["Attempt", stAttempt(s).replace("Attempt ", "")],
    ["Reports to", s.director_name],
    ["Builder", s.session_name],
    ["Verifier", s.verifier_name],
    ["Runs", `${s.runs} · ${(s.tokens || 0).toLocaleString()} tokens`],
    ["Folder", s.worktree],
  ].filter(([, t]) => t).map(([k, t]) => `<dt>${k}</dt><dd>${esc(t)}</dd>`).join("");
  const sec = (h, t) => t ? `<section class="dr-sec"><h4>${h}</h4><pre>${esc(t)}</pre></section>` : "";
  const html = `${acts ? `<div class="dr-acts">${acts}</div>` : ""}<dl class="dr-facts">${facts}</dl>`
    + sec("Brief", s.brief) + sec("Done means", s.done_when)
    + sec(`Verifier result${v.verdict ? ` · ${esc(v.verdict)}` : ""}`, [v.findings, v.evidence && (v.findings ? "Evidence:\n" : "") + v.evidence].filter(Boolean).join("\n\n"))
    + sec("Builder's report", s.report);
  $("dr-title").textContent = s.title || s.id;
  $("dr-badge").innerHTML = badge(esc(s.status), ST_BADGE[s.status]);
  if (html !== drHtml) $("dr-body").innerHTML = drHtml = html;
}

// A workflow run: name, job, status, director, its steps in order (the current one highlighted; a step
// with a report opens to show it) and, while it runs, a Stop button.
const WF_BADGE = { running: "b-blue", done: "b-green", stopped: "b-red", cancelled: "b-gray" };
// Only when nothing at all is listed: a running run is always shown, so "No done runs" next to it reads as a bug.
function wfEmpty() {
  const v = $("wf-filter").value;
  return `<div class="hint wf-none">No ${v === "all" ? "" : esc(v) + " "}runs</div>`;
}
function wfCard(r, i) {
  const steps = r.steps.map((p, k) => {
    const head = `<span class="wf-head"><b>${esc(p.role)}</b><span class="hint">${esc(p.job)}</span></span>`;
    return `<li class="wf-step s-${esc(p.state)}"${p.state === "current" ? ` aria-current="step"` : ""}>${
      p.report ? `<details><summary>${head}</summary><pre>${esc(p.report)}</pre></details>` : `<div>${head}</div>`}${
      p.session_id ? `<div class="st-acts"><button class="secondary" onclick="teamWfRun(${i}, ${k})" title="Open this role's latest run">Run</button></div>` : ""}</li>`;
  }).join("");
  const since = r.status === "running" ? r.created_at : r.ended_at || r.created_at;
  return `<article class="st-card wf-${esc(r.status)}" data-st="${esc(r.id)}">
    <div class="st-top">${badge(esc(r.status), WF_BADGE[r.status])}<span class="st-chip">${esc(r.name)}</span>
      ${r.director_name ? `<span class="st-who" title="Director">${esc(r.director_name)}</span>` : ""}</div>
    <details class="wf-job"><summary><span class="st-title">${esc(r.job)}</span></summary><pre>${esc(r.job)}</pre></details>
    ${r.reason ? `<div class="st-box ${r.status === "stopped" ? "bad" : ""}"><div>${r.status === "stopped" ? "Stopped" : "Reason"}</div><p>${esc(r.reason)}</p></div>` : ""}
    ${r.status === "running" ? `<ol class="wf-steps">${steps}</ol>`
      : `<details><summary>${r.steps.length} role${r.steps.length === 1 ? "" : "s"}</summary><ol class="wf-steps">${steps}</ol></details>`}
    <div class="st-acts">${r.status === "running" ? `<button class="danger" onclick="teamWfStop(${i})">Stop</button>` : ""}
      <span class="st-state st-age" data-since="${esc(since)}"${r.status === "running" ? "" : ` data-ago="1"`}>${
      since ? fmtAge(secsSince(since)) + (r.status === "running" ? "" : " ago") : ""}</span></div>
  </article>`;
}

// A saved workflow (read-only), one line that opens to its roles in order with job and tool chips; a role's playbook loads on first open
// and is cached, so the periodic rebuild can show it again without a request.
const WF_PB = {};
const wfKey = (d) => d.director_id + "/" + d.name + "@" + d.updated_at;
function wfDefCard(d) {
  const steps = d.steps.map((p, k) => `<li class="wf-step"><b data-n="${k + 1}">${esc(p.role)}</b>
      <span class="hint">${esc(p.job)}</span>
      ${p.tools.length ? `<details><summary>Tools (${p.tools.length})</summary><div class="chips">${p.tools.map((t) => `<span class="chip" title="${esc(t)}">${esc(t)}</span>`).join("")}</div></details>`
        : `<div class="chips"><span class="hint">only the basics</span></div>`}
      <details data-k="${k}" ontoggle="wfPlaybook(this)"><summary>Playbook</summary>
        <pre>${esc((WF_PB[wfKey(d)] || [])[k] ?? "Loading…")}</pre></details></li>`).join("");
  return `<article class="st-card wf-def" data-st="${esc("def:" + d.director_id + "/" + d.name)}"
      data-dir="${esc(d.director_id)}" data-name="${esc(d.name)}" data-key="${esc(wfKey(d))}">
    <details><summary>${d.running ? badge("running", "b-blue") : badge("idle", "b-gray")}<b>${esc(d.name)}</b>
      <span class="wf-purpose">${esc(d.purpose)}</span></summary>
      <p class="hint">Director: ${esc(d.director_name)}</p>
      <ol class="wf-steps">${steps}</ol></details></article>`;
}

async function wfPlaybook(el) {
  const c = el.closest("[data-key]"), key = c.dataset.key, pre = el.querySelector("pre");
  if (!el.open) return;
  if (!WF_PB[key]) {
    try {
      WF_PB[key] = (await api(`/api/workflows/${encodeURIComponent(c.dataset.dir)}/${encodeURIComponent(c.dataset.name)}`)).steps.map((s) => s.playbook);
    } catch (e) { pre.textContent = "Could not load the playbook."; return; }
  }
  pre.textContent = WF_PB[key][+el.dataset.k] ?? "";
}
window.wfPlaybook = wfPlaybook;

function teamWfStop(i) {
  const r = (TEAM.workflows || [])[i];
  if (r && confirm(`Stop workflow "${r.name}"? The running role is killed; the director is told.`))
    teamDo(`/api/workflows/runs/${encodeURIComponent(r.id)}/cancel`);
}
window.teamWfStop = teamWfStop;

function teamWfRun(i, k) {
  const p = ((TEAM.workflows || [])[i] || {}).steps?.[k];
  if (p && p.session_id) openSessionRun(p.session_id);
}
window.teamWfRun = teamWfRun;

// Mỗi dòng là một khối riêng: khối nối bằng "\n" trong <pre> đẻ ra một dòng trống sau mỗi dòng có màu.
function diffHtml(text) {
  return !text ? "" : String(text).replace(/\n$/, "").split("\n").map((l) => {
    const cls = l.startsWith("+++") || l.startsWith("---") ? "" : l.startsWith("+") ? " df-add"
      : l.startsWith("-") ? " df-del" : l.startsWith("@@") ? " df-hunk" : "";
    return `<span class="df-l${cls}">${esc(l) || " "}</span>`;
  }).join("");
}

// Select của Graph / Reflect / Models: dựng lại từ dữ liệu mới nhưng GIỮ lựa chọn.
function teamForms() {
  const keep = (id) => $(id).value;
  // Lọc theo director chỉ có nghĩa khi hơn một người đang giao việc.
  const givers = TEAM.givers;
  const wd = keep("team-dir");
  $("team-dir").hidden = givers.length < 2;
  $("team-dir").innerHTML = `<option value="">All directors</option>` + givers.map((id) =>
    `<option value="${esc(id)}">${esc((TEAM.directors.find((d) => d.id === id) || {}).name || "removed agent")}</option>`).join("");
  $("team-dir").value = givers.includes(wd) ? wd : "";
  const names = TEAM.directors.map((d) => d.name);
  for (const id of ["tg-from", "tg-to"]) {
    const w = keep(id);
    $(id).innerHTML = names.map((n) => `<option>${esc(n)}</option>`).join("");
    if (w) $(id).value = w;
    else if (id === "tg-to" && names.length > 1) $(id).selectedIndex = 1;   // không mời nối A → A
  }
  $("tg-mode").value = TEAM.graph_mode;
  const tw = keep("tr-target");
  $("tr-target").innerHTML = TEAM.directors.map((d, di) => `<optgroup label="${esc(d.name)}">
      <option value="r:${di}">${esc(d.name)}'s role SKILL</option>
      ${TEAM.playbooks.map((p) => `<option value="p:${di}:${esc(p)}">${esc(p)} playbook (this repo)</option>`).join("")}
    </optgroup>`).join("");
  if (tw) $("tr-target").value = tw;
}

// Live: dòng "đang làm gì" của card nhích theo từng bước run, không đợi refresh cả tab.
function teamLive(ev) {
  const line = `${EV_ICON[ev.kind] || "·"} <span class="s" title="${esc(ev.summary)}">${esc(ev.summary)}</span>`;
  if (!TEAM || !teamVisible()) return;
  teamView.forEach((s, i) => {
    if (ev.session !== s.session_id && ev.session !== s.verifier_id) return;
    const el = document.getElementById(`tstl-${i}`);
    if (el) el.innerHTML = line;
  });
}

setInterval(() => {
  document.querySelectorAll("#tab-team:not([hidden]) .st-age[data-since], #insp-team .st-age[data-since]").forEach((el) => {
    if (el.dataset.since) el.textContent = fmtAge(secsSince(el.dataset.since)) + (el.dataset.ago ? " ago" : "");
  });
}, 5000);

async function teamDo(path, body, msgId) {
  try {
    const r = await api(path, "POST", body || {});
    await Promise.all([teamVisible() ? teamLoad() : null, selSid ? inspTeamLoad(selSid, true) : null]);
    return r;
  }
  catch (e) {
    let m = String(e);
    try { m = JSON.parse(m).error || m; } catch { /* text */ }
    if (msgId) showMsg(msgId, m, false); else alert(m);
    return null;
  }
}

const stOf = (i, sc) => sc === "d" ? drSt : (sc === "i" ? inspView : teamView)[i];

function teamRun(which) {
  if (!drSt) return;
  const s = drSt;
  drFrom(s, "d");
  openSessionRun(which === "v" ? s.verifier_id : s.session_id);
}
window.teamRun = teamRun;

async function teamDiff(i, sc) {
  const s = stOf(i, sc);
  if (!s) return;
  const my = drFrom(s, sc);
  openRunId = null;
  $("dr-title").textContent = `Diff · ${s.title || s.id} · ${s.branch}`;
  $("dr-badge").innerHTML = badge(esc(s.status), ST_BADGE[s.status]);
  $("dr-body").innerHTML = `<div class="empty">Reading the branch…</div>`;
  $("drawer").classList.add("open");
  $("drawer-overlay").classList.add("open");
  try {
    const d = await api(`/api/team/subtasks/${encodeURIComponent(s.id)}/diff`);
    if (my !== drSeq) return;
    $("dr-body").innerHTML = `<pre class="tm-pre">${esc(d.stat || "")}</pre>
      <pre class="tm-pre" style="max-height:none">${diffHtml(d.diff) || "No changes."}</pre>`;
  } catch (e) { if (my === drSeq) $("dr-body").innerHTML = `<div class="empty">${esc(e)}</div>`; }
}
window.teamDiff = teamDiff;

async function teamCopyMerge(i, sc) {
  const s = stOf(i, sc);
  if (!s) return;
  const cmd = `git merge --no-ff ${s.branch}`;
  try { await navigator.clipboard.writeText(cmd); toast("Copied", cmd); }
  catch { prompt("Copy the merge command:", cmd); }
}
window.teamCopyMerge = teamCopyMerge;

function teamCancel(i, sc) {
  const s = stOf(i, sc);
  if (s && confirm(`Cancel "${s.title || s.id}"? A running step is killed; the director is told.`))
    teamDo(`/api/team/subtasks/${encodeURIComponent(s.id)}/cancel`);
}
window.teamCancel = teamCancel;

function teamDiscard(i, sc) {
  const s = stOf(i, sc);
  if (s && confirm(`Remove the worktree and delete branch ${s.branch}? Commits that were not merged are lost.`))
    teamDo(`/api/team/subtasks/${encodeURIComponent(s.id)}/discard`);
}
window.teamDiscard = teamDiscard;

function teamGraphMode(mode) {
  if (mode === "enforced" && !(TEAM.edges || []).length
      && !confirm("Enforce a graph with no edges? Agents will not be able to signal each other at all "
                  + "(people and sub-agent results still get through)."))
    return void ($("tg-mode").value = "open");
  teamDo("/api/team/edges", { workspace_id: currentWS, mode }, "tg-msg");
}
window.teamGraphMode = teamGraphMode;

function teamEdgeAdd() {
  teamDo("/api/team/edges", { workspace_id: currentWS, from_role: $("tg-from").value, to_role: $("tg-to").value }, "tg-msg");
}
window.teamEdgeAdd = teamEdgeAdd;

function teamEdgeDel(i) {
  const e = TEAM.edges[i];
  if (e) teamDo("/api/team/edges", { workspace_id: currentWS, remove: true, ...e }, "tg-msg");
}
window.teamEdgeDel = teamEdgeDel;

async function teamEdgeLearn() {
  const r = await teamDo("/api/team/edges", { workspace_id: currentWS, learn: true }, "tg-msg");
  if (r) showMsg("tg-msg", r.added ? `Added ${r.added} edge${r.added === 1 ? "" : "s"}.` : "No new pairs in recent signals.", true);
}
window.teamEdgeLearn = teamEdgeLearn;

async function teamReflect() {
  const [k, di, pb] = $("tr-target").value.split(":");
  const d = TEAM.directors[+di];
  if (!d) return;
  const body = k === "r" ? { session_id: d.id } : { playbook: pb, director_id: d.id };
  const r = await teamDo("/api/team/reflect", body, "tr-msg");
  if (r) showMsg("tr-msg", `Reflecting (${r.id}) — the proposal appears here when it is ready.`, true);
}
window.teamReflect = teamReflect;

function teamDecide(i, approve) {
  const p = TEAM.proposals[i];
  if (!p) return;
  if (approve && !confirm(`Write the proposed version to\n${p.path}?`)) return;
  teamDo(`/api/team/proposals/${p.id}`, { approve }, "tr-msg");
}
window.teamDecide = teamDecide;
window.teamRender = teamRender;

// ── Board: backlog của một director ──────────────────────────────────────────
// Mỗi director (không phải phiên đội) có một board; picker chọn board nào. Board chỉ GIỮ việc; card gắn
// sub-agent tự đổi cột theo việc đó (board.py). Ở đây chỉ xem, sửa, chuyển cột và xoá; card do agent thêm
// (board_add). Id card là số nguyên. Share/Sync áp dụng cho board đang chọn.
const BD_COLS = [["todo", "To do"], ["in_progress", "In progress"], ["done", "Done"], ["dropped", "Dropped"]];
let BOARD = { agents: [], cards: [], open: {} }, bdOwner = "", bdShowDropped = false, bdEdit = 0,
  bdSeq = 0, bdOpen = 0, bdColsHtml = "", bdMHtml = "",   // bdOpen: card trong hộp thoại
  bdAt = new Map();   // id → cột ở lần dựng trước, để biết card nào vừa đổi cột
const boardVisible = () => !$("tab-board").hidden;
const bdQ = (o) => "?" + new URLSearchParams({ ...(currentWS ? { workspace_id: currentWS } : {}), ...o });

async function boardLoad() {
  const my = ++bdSeq;
  const agents = actSessions.filter((s) => !s.team);
  if (!agents.some((s) => s.id === bdOwner)) {
    // Mặc định: agent có nhiều card mở nhất, không ai có thì agent đầu tiên.
    const { open } = await api("/api/board" + bdQ({}));
    const score = (s) => open[s.id] || 0;
    bdOwner = agents.reduce((b, s) => (score(s) > score(b) ? s : b), agents[0] || {}).id || "";
  }
  const [r, share] = bdOwner ? await Promise.all([api("/api/board" + bdQ({ owner_id: bdOwner })),
    api("/api/board/share" + bdQ({ owner_id: bdOwner }))]) : [{ cards: [], open: {} }, null];
  if (my !== bdSeq) return;
  BOARD = { agents, cards: r.cards, open: r.open };
  SHARE = share;
  boardRender();
  shareRender();
}

// ── Share: board đi qua một git remote (board_sync.py). Sync bằng tay; kết quả cuối nằm ở SHARE.last.
let SHARE = null, bdSyncing = false;
function shareRender() {
  const has = !!(SHARE && SHARE.remote), l = SHARE && SHARE.last, st = $("bd-sync-st");
  $("bd-share").disabled = !SHARE;
  $("bd-sync").hidden = !has;
  $("bd-sync").disabled = bdSyncing;
  $("bd-sync").textContent = bdSyncing ? "Syncing…" : "Sync";
  $("bd-sync").setAttribute("aria-busy", bdSyncing);
  st.textContent = bdSyncing ? "Syncing…" : !l ? "" : l.error ? `Sync failed: ${l.error}`
    : `Synced ${new Date(l.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} · ${l.received} received, ${
      l.sent} sent${l.skipped ? ` · ${l.skipped} file(s) skipped` : ""}`;
  st.classList.toggle("err", !bdSyncing && !!(l && l.error));
}
async function boardSync() {
  bdSyncing = true;
  shareRender();
  let res;
  try { res = await api("/api/board/sync" + bdQ({}), "POST", { owner_id: bdOwner }); }
  catch (e) { res = { error: String(e) }; try { res = JSON.parse(e); } catch { /* text */ } }
  bdSyncing = false;
  if (SHARE) SHARE.last = { ...res, at: new Date().toISOString() };
  shareRender();
  boardLoad().catch((e) => console.error(e));
}
function shareOpen() {
  const who = BOARD.agents.find((s) => s.id === bdOwner);
  $("sh-title-t").textContent = `Share ${who ? who.name : "this agent"}'s board`;
  $("sh-name").value = SHARE ? SHARE.name : "";
  $("sh-remote").value = SHARE ? SHARE.remote : "";
  $("sh-msg").textContent = "";
  $("sh-modal").hidden = false;
  $("sh-name").focus();
}
function shareClose() { $("sh-modal").hidden = true; $("bd-share").focus(); }
async function shareSave() {
  const remote = $("sh-remote").value.trim();
  // The link is shown without credentials: unchanged, it is not sent back (a token in it stays).
  const body = { owner_id: bdOwner, name: $("sh-name").value, ...(SHARE && remote === SHARE.remote ? {} : { remote }) };
  try { SHARE = await api("/api/board/share" + bdQ({}), "POST", body); }
  catch (e) {
    let m = String(e);
    try { m = JSON.parse(m).error || m; } catch { /* text */ }
    return showMsg("sh-msg", m, false);
  }
  shareClose();
  shareRender();
}
window.boardSync = boardSync; window.shareOpen = shareOpen; window.shareClose = shareClose;
window.shareSave = shareSave;

// Ai giữ card: "người · agent". Chỉ card In progress có người giữ.
const bdWho = (c) => c.status === "in_progress" ? [c.claimed_by, c.claimed_agent].filter(Boolean).join(" · ") : "";
// Trạng thái của sub-agent gắn với card: [chữ trên mặt card, câu trong hộp thoại].
const BD_WORK = { queued: ["Queued", "a sub-agent will start on it soon"], running: ["Building", "a sub-agent is building it now"],
  fixing: ["Fixing", "a sub-agent is fixing it now"], verifying: ["Being checked", "a verifier is checking it now"],
  passed: ["Passed"], failed: ["Failed"] };
// Việc đã xong chỉ còn đáng nói khi card chưa xong: passed chờ merge, failed chờ người quyết.
function bdWork(c) {
  const st = c.task_status, open = c.status === "in_progress" || (c.status === "todo" && st === "failed");
  return (ST_ACTIVE.includes(st) || open) && BD_WORK[st] || [];
}
// Mặt card: số + tiêu đề, ai giữ, sub-agent đang làm tới đâu. Bấm mở hộp thoại #bd-modal: toàn bộ card và mọi nút.
function bdCard(c) {
  const who = bdWho(c), [word] = bdWork(c);
  return `<button type="button" class="st-card bd-card s-${c.status}" id="bd-c-${c.id}" data-card="${c.id}" onclick="boardOpen(${c.id})"
    aria-label="Card #${c.id}: ${esc([c.title, who && `held by ${who}`, word].filter(Boolean).join(", "))}"><span class="st-title" title="${
    esc(c.title)}"><span class="bd-num">#${c.id}</span> ${esc(c.title)}</span>${
    who || word ? `<span class="st-top">${who ? `<span class="bd-who" title="Held by ${esc(who)}"><i data-i="${
      esc([...who][0].toUpperCase())}"></i>Held by ${esc(who)}</span>` : ""}${word ? badge(word, ST_BADGE[c.task_status]) : ""}</span>` : ""}${
    ST_ACTIVE.includes(c.task_status) ? stProg(stStages({ status: c.task_status })) : ""}</button>`;
}

function bdDialog(c) {
  const who = bdWho(c), live = ST_ACTIVE.includes(c.task_status), editing = bdEdit === c.id;
  const mine = !c.created_by || c.created_by === (SHARE && SHARE.name);
  const by = c.source === "user" && mine ? "you" : c.created_by || (c.source === "agent" ? "an agent" : "");
  const line = [who && `${who} holds it`, live && bdWork(c)[1], by && `added by ${by}`].filter(Boolean).join(" · ");
  const task = c.subtask_id ? ` title="Sub-agent task ${esc(c.subtask_id)}"` : "";
  // Ghi chú tự động mở đầu bằng id của việc; khi việc đang chạy thì dòng trạng thái đã nói rồi.
  const auto = /^st_\w+/, note = live && auto.test(c.note) ? "" : (c.note || "").replace(auto, "Sub-agent task");
  const head = `<h3 id="bd-m-title"><span class="bd-num">#${c.id}</span>${editing
      ? `<input id="bd-e-title" maxlength="200" value="${esc(c.title)}" aria-label="Card title">`
      : `<span class="bd-m-t">${esc(c.title)}</span><span class="spacer"></span>`}
      <button type="button" id="bd-m-close" class="icon-btn" onclick="boardClose()" title="Close" aria-label="Close">${ic("x")}</button></h3>
    <div class="bd-status"${task}>${esc(who ? line : line.charAt(0).toUpperCase() + line.slice(1))}</div>`;
  if (editing) return `${head}<div class="page-form" style="padding:0">
      <textarea id="bd-e-body" rows="8" aria-label="Card details" placeholder="Details (optional)">${esc(c.body)}</textarea>
      <div class="st-acts"><button type="button" class="primary" onclick="boardSave(${c.id})" title="Save the title and details">Save</button>
        <button type="button" class="secondary" onclick="boardEditOpen(0)" title="Keep the card as it was">Cancel</button></div></div>`;
  return `${head}
    ${c.body ? `<div class="bd-body">${esc(c.body)}</div>` : ""}
    ${note ? `<div class="st-note">${esc(note)}</div>` : ""}
    <div class="st-acts"><label for="bd-m-move">Move to</label>
      <select id="bd-m-move" class="mini" onchange="boardMove(${c.id}, this.value)">${
        BD_COLS.map(([k, l]) => `<option value="${k}"${k === c.status ? " selected" : ""}>${l}</option>`).join("")}</select>
      <span class="spacer"></span>
      <button type="button" id="bd-m-edit" class="secondary" onclick="boardEditOpen(${c.id})" title="Edit the title and details">Edit</button>
      <button type="button" id="bd-m-del" class="danger" onclick="boardDelete(${c.id})" title="Delete this card">Delete</button>
    </div>`;
}

function boardRender() {
  const { agents, cards, open } = BOARD;
  const who = agents.find((s) => s.id === bdOwner);
  $("bd-head").hidden = !agents.length;
  $("bd-agent").innerHTML = agents.map((s) => `<option value="${esc(s.id)}"${
    s.id === bdOwner ? " selected" : ""}>${esc(s.name)}${open[s.id] ? ` · ${open[s.id]} open` : ""}</option>`).join("");
  $("bd-empty").hidden = !!cards.length;
  $("bd-empty-t").textContent = who ? `${who.name} has no cards yet` : "No agents in this workspace yet";
  $("bd-cols").hidden = !cards.length;
  const moved = cards.filter((c) => bdAt.has(c.id) && bdAt.get(c.id) !== c.status);
  bdAt = new Map(cards.map((c) => [c.id, c.status]));
  // Hộp thoại cũng được chụp, nếu không card đang trượt sẽ nằm ĐÈ lên nó.
  slideMoved(moved.length ? [...moved.map((c) => [`bd-${c.id}`, `#bd-c-${c.id}`]), ["bd-modal", "#bd-modal"]] : [], bdCols);
  bdDraw(false);
}
function bdCols() {
  const box = $("bd-cols");
  const cols = BD_COLS.map(([k, label]) => {
    const list = BOARD.cards.filter((c) => c.status === k), drop = k === "dropped";
    const name = `<span class="tb-dot ${k}"></span>${label} <span class="n">${list.length}</span>`;
    return `<div class="tb-col" data-col="${k}">${drop && !bdShowDropped
      ? `<button type="button" id="bd-fold" class="bd-rail" onclick="boardFold()" aria-expanded="false" title="Show dropped cards">${ic("chev", "sm")}${name}</button>`
      : `<div class="tb-head">${name}${drop ? `<button type="button" id="bd-fold" class="secondary" onclick="boardFold()" aria-expanded="true"
          title="Hide dropped cards">Hide</button>` : ""}</div><div class="bd-list">${list.map(bdCard).join("")}</div>`}</div>`;
  }).join("");
  // refresh chạy vài giây một lần: chỉ ghi DOM khi khác, và giữ focus + chỗ cuộn của từng cột
  if (cols === bdColsHtml) return;
  const f = box.contains(document.activeElement) ? document.activeElement.id : "";
  const tops = bdColsHtml ? [...box.querySelectorAll(".bd-list")].map((e) => e.scrollTop) : [];
  box.innerHTML = bdColsHtml = cols;
  box.classList.toggle("folded", !bdShowDropped);
  box.querySelectorAll(".bd-list").forEach((e, i) => { e.scrollTop = tops[i] || 0; });
  if (f && $(f)) $(f).focus({ preventScroll: true });
}
// force: vẽ lại cả khi đang gõ (chính người dùng vừa mở/đóng ô sửa).
function bdDraw(force) {
  if (!bdOpen) return;
  const c = BOARD.cards.find((x) => x.id === bdOpen);
  if (!c) return boardClose();   // xoá ở nơi khác
  if (!force && bdEdit) return;   // đang gõ trong hộp thoại: refresh không được xoá chữ
  const html = bdDialog(c);
  if (!force && html === bdMHtml) return;   // không đổi gì: giữ nguyên DOM (cuộn, danh sách Move to, chữ đang chọn)
  const a = document.activeElement, f = a && $("bd-m").contains(a) ? a.id : "";
  const b = $("bd-m").querySelector(".bd-body"), top = force ? 0 : b ? b.scrollTop : 0;
  $("bd-m").innerHTML = bdMHtml = html;
  const nb = $("bd-m").querySelector(".bd-body");
  if (nb) nb.scrollTop = top;
  ((f && $(f)) || $("bd-m-close")).focus();
}
function boardOpen(id) {
  bdOpen = id; bdEdit = 0;
  $("bd-m-msg").textContent = "";
  $("bd-modal").hidden = false;
  bdDraw(true);
}
function boardClose() {
  const id = bdOpen;
  bdOpen = bdEdit = 0;
  $("bd-modal").hidden = true;
  const el = $(`bd-c-${id}`) || $("bd-fold");   // card nằm trong Dropped đang gập
  if (el) el.focus();
}

async function boardDo(path, method, body) {
  try { await api(path, method, body); return true; }
  catch (e) {
    let m = String(e);
    try { m = JSON.parse(m).error || m; } catch { /* text */ }
    showMsg(bdOpen ? "bd-m-msg" : "bd-msg", m, false);
    return false;
  } finally { await boardLoad().catch(() => {}); }
}

function boardPick(id) {
  if (bdOpen) boardClose();
  bdOwner = id;
  bdColsHtml = "";   // board khác: cuộn lại từ đầu
  SHARE = null;   // the last board's link must not show, or be saved, under this one
  shareRender();
  boardLoad().catch((e) => console.error(e));
}
function boardFold() { bdShowDropped = !bdShowDropped; boardRender(); }
function boardMove(id, status) { boardDo(`/api/board/${id}` + bdQ({}), "POST", { status }); }
function boardEditOpen(id) {
  bdEdit = id;
  bdDraw(true);
  if (id) $("bd-e-title").focus();
}
async function boardSave(id) {
  const title = $("bd-e-title").value.trim();
  if (!title) return showMsg("bd-m-msg", "A card needs a title.", false);
  bdEdit = 0;
  await boardDo(`/api/board/${id}` + bdQ({}), "POST", { title, body: $("bd-e-body").value.trim() });
}
function boardDelete(id) {
  const c = BOARD.cards.find((x) => x.id === id);
  if (c && confirm(`Delete the card "${c.title}"?`)) { boardClose(); boardDo(`/api/board/${id}` + bdQ({}), "DELETE"); }
}
window.boardPick = boardPick; window.boardFold = boardFold;
window.boardMove = boardMove; window.boardEditOpen = boardEditOpen; window.boardSave = boardSave;
window.boardDelete = boardDelete;
window.boardOpen = boardOpen; window.boardClose = boardClose;

// ── Live updates (SSE) ───────────────────────────────────────────────────────

let debounce;
// Pane đang ẩn (đang xem tab workspace khác) hay tab trình duyệt ở nền: không ai nhìn thì chỉ
// đánh dấu, hiện lại mới refresh một lượt.
const unseen = () => document.hidden || (PANE && !!window.frameElement?.hidden);

function scheduleRefresh() {
  if (unseen()) { refreshDirty = true; return; }
  clearTimeout(debounce);
  debounce = setTimeout(refreshAll, 150);
}
document.addEventListener("visibilitychange", () => { if (refreshDirty && !unseen()) scheduleRefresh(); });

function connectSSE() {
  // Chỉ event của workspace này (+ event chung): không lọc thì mỗi pane refresh theo mọi workspace.
  const es = new EventSource("/api/events" + wsQuery());
  es.addEventListener("ready", () => $("conn").className = "pill live", $("conn").textContent = "live");
  es.onopen = () => { $("conn").className = "pill live"; $("conn").textContent = "live"; };
  es.onmessage = (m) => {
    let ev = null;
    try { ev = JSON.parse(m.data); } catch { /* keepalive */ }
    // Đồng hồ vá tại chỗ, KHÔNG refresh (xem meterLive).
    if (ev && ev.type === "meter") return meterLive(ev);
    if (ev && ev.type === "plan_usage") return renderPlan(ev.plan);
    if (ev && ev.type === "library") return;   // the skill list is on the shell's Librarian page
    if (ev && ev.type === "run_event") { appendLiveEvent(ev); teamLive(ev); }  // live, không refetch
    if (ev && ev.type === "team" && selSid && INSP_TEAM && INSP_TEAM.sid === selSid) inspTeamLoad(selSid, true);
    // run_event là từng bước của run, chỉ drawer cần (đã append ở trên). Refresh theo nó là 6
    // fetch + dựng lại canvas cho MỖI bước của mọi agent; đầu/cuối run đã có run_start/run.
    if (ev && ev.type !== "run_event") scheduleRefresh();
  };
  es.onerror = () => {
    $("conn").className = "pill dead"; $("conn").textContent = "reconnecting…";
    // EventSource auto-reconnects; refresh once connection likely back
  };
}

// ── Desktop notifications (shell only) ───────────────────────────────────────
function notifyFor(ev, wsLabel) {
  if (!ev || ev.type !== "team" || !ev.final || (ev.status !== "passed" && ev.status !== "failed")) return null;
  const what = ev.kind === "handoff" ? (ev.status === "passed" ? "Handoff verified" : "Handoff failed")
    : "Sub-agent " + ev.status;
  return { title: what, body: [ev.title, ev.director, wsLabel].filter(Boolean).join(" · "), tag: ev.subtask };
}

function notifyBlocker() {
  if (!window.isSecureContext) return "Not available: open Donezo on localhost or over https.";
  if (!("Notification" in window) || !navigator.locks) return "Not available: this browser cannot show desktop notifications.";
  return "";
}
const notifyOn = () => {
  try { return !notifyBlocker() && Notification.permission === "granted" && localStorage.getItem("orch-notify") === "1"; }
  catch { return false; }
};

let notifyStop = null;
function notifySync() {
  const why = notifyBlocker(), on = notifyOn(), box = $("notify-on");
  box.checked = on;
  box.disabled = !!why;
  $("notify-why").textContent = why || (Notification.permission === "denied"
    ? "Blocked by the browser: allow notifications for this site in the address bar." : "");
  if (!on) { notifyStop?.(); notifyStop = null; return; }
  if (notifyStop) return;
  const ac = new AbortController();
  let release = () => {};
  notifyStop = () => { ac.abort(); release(); };
  // One tab holds the stream: HTTP/1.1 allows 6 connections per origin, shared by every tab and pane.
  navigator.locks.request("orch-notify", { signal: ac.signal }, () => new Promise((done) => {
    const es = new EventSource("/api/events");   // unfiltered: every workspace, open or not
    es.onmessage = (m) => { try { notifyShow(JSON.parse(m.data)); } catch (e) { console.error(e); } };
    release = () => { es.close(); done(); };
  })).catch(() => {});                           // aborted while another tab held it
}

async function notifyShow(ev) {
  if (!notifyFor(ev) || !notifyOn()) return;
  // The shell only reloads its workspace list on Home, so ask when the name is needed.
  const list = await api("/api/workspaces").catch(() => WORKSPACES);
  const ws = list.find((w) => w.id === ev.workspace_id);
  const { title, body, tag } = notifyFor(ev, list.length > 1 ? ws?.name || ev.workspace_id : "");
  const n = new Notification(title, { body, tag, icon: "/logo.png" });
  n.onclick = async () => {
    window.focus();
    n.close();
    if (!WORKSPACES.some((w) => w.id === ev.workspace_id)) await refreshAll();
    openTeam(ev.workspace_id);
  };
}

async function notifyToggle(box) {
  const want = box.checked && !notifyBlocker();
  // Must be asked from the click itself, or the browser ignores it.
  if (want && Notification.permission !== "granted") await Notification.requestPermission();
  try { localStorage.setItem("orch-notify", want ? "1" : "0"); } catch { /* private mode */ }
  notifySync();
}
window.notifyToggle = notifyToggle;

// ── Mini view ───────────────────────────────────────────────────────────────
// Reads what Home reads (HOME, filled by refreshNow) and reuses the card's terminal as it is.
let miniPin = "";      // the agent picked here or by &agent=; "" = follow the main window
let miniKey = "";      // the picker's options, so a refresh never rebuilds an open list
// The desktop launcher overrides this to focus its own main window.
window.openMain = () => window.open("/?view=home", "_blank");

function lastAgent() { try { return localStorage.getItem(LAST_AGENT) || ""; } catch { return ""; } }
const miniPickAgent = (agents, pin, last) =>
  agents.find((s) => s.id === pin) || agents.find((s) => s.id === last) || agents[0] || null;
const miniAgent = () => miniPickAgent(HOME.sessions.filter((s) => !s.team), miniPin, lastAgent());

// One slot per agent seen, only the picked one shown. As with the cards, a terminal dies only when its
// slot leaves the DOM: switching agents must not kill a CLI that only this window holds.
function miniTerm(s) {
  const box = $("mini-term"), alive = new Set(HOME.sessions.map((x) => x.id));
  for (const el of [...box.children]) if (!alive.has(el.dataset.sid)) el.remove();
  let slot = s && [...box.children].find((el) => el.dataset.sid === s.id);
  if (s && !slot) {
    slot = box.appendChild(Object.assign(document.createElement("div"), { className: "term-slot", inert: true }));
    slot.dataset.sid = s.id;
  }
  const revealed = !!slot && slot.inert;
  for (const el of box.children) el.inert = el !== slot;
  attachTerms();
  const t = revealed && cvTerms[s.id];
  if (t) { if (document.hasFocus()) claimTerm(t); else scheduleFit(t); }   // the window may have changed size
}

function miniRender() {
  const agents = HOME.sessions.filter((s) => !s.team), s = miniAgent();
  const sel = $("mini-agent"), need = homeInbox().length;
  const key = JSON.stringify(agents.map((a) => [a.id, a.name, a.workspace_id, wsLabel(a.workspace_id)]));
  if (key !== miniKey) {
    miniKey = key;
    sel.replaceChildren(new Option("↺ Follow main window", ""));
    for (const w of WORKSPACES) {
      const own = agents.filter((a) => a.workspace_id === w.id);
      if (!own.length) continue;
      const g = Object.assign(document.createElement("optgroup"), { label: w.name || w.id });
      g.append(...own.map((a) => new Option(a.name, a.id)));
      sel.append(g);
    }
  }
  $("mini-need").hidden = !need;
  $("mini-need").textContent = `${need} need you`;
  $("mini-empty").hidden = !!agents.length;
  $("mini-term").hidden = sel.hidden = !s;
  miniTerm(s);
  const w = s && WORKSPACES.find((x) => x.id === s.workspace_id);
  const off = !!w && w.status !== "active", held = !!s && (s.status === "paused" || s.status === "stopped");
  const dead = !!s && !!cvTerms[s.id]?.dead;
  const n = s ? HOME.sessions.filter((x) => x.team && x.team.director === s.id && x.status === "running").length : 0;
  if (s) sel.value = s.id;
  $("mini-state").innerHTML = !s ? ""
    : (needsYou(HOME.signals).has(s.id) ? NEEDS_BADGE
      : off ? badge(esc(w.status), "b-amber") : badge(esc(s.status), STATUS_BADGE[s.status] || "b-gray"))
    + (dead ? " " + badge("disconnected", "b-red") : "");
  $("mini-run").hidden = !n;
  $("mini-run").textContent = `${n} running`;
  const act = $("mini-act"), label = off ? "Activate" : held ? "Resume" : dead ? "Reconnect" : "";
  act.hidden = !label;
  act.textContent = label;
  act.dataset.url = off ? `/api/workspaces/${encodeURIComponent(w.id)}/activate`
    : held ? `/api/sessions/${encodeURIComponent(s.id)}/resume` : "";
}

window.miniAct = () => {
  const url = $("mini-act").dataset.url, s = miniAgent();
  if (url) return act(url);
  if (s) { destroyTerm(s.id); miniRender(); }
};

function miniBoot() {
  miniPin = new URLSearchParams(location.search).get("agent") || "";
  applyTheme(themePref());
  window.addEventListener("storage", (e) => {
    if (e.key === "orch-theme") applyTheme(themePref());
    if (e.key !== LAST_AGENT || miniPin) return;
    if (HOME.sessions.some((s) => s.id === e.newValue)) miniRender(); else refreshAll();   // an agent made just now
  });
  window.addEventListener("focus", () => Object.values(cvTerms).forEach(claimTerm));
  $("mini-agent").addEventListener("change", (e) => { miniPin = e.target.value; miniRender(); });
  refreshAll();
  // Polled like Home: an SSE stream would take one of the 6 connections the main window needs.
  setInterval(() => { if (!document.hidden) refreshAll(); }, 3000);
}

// ── Boot ────────────────────────────────────────────────────────────────────
// Hai vai, hai đường khởi động. Xem chú thích PANE ở đầu file.
const qs = new URLSearchParams(location.search);

if (PANE) {
  // class .pane đã được gắn vào <html> từ script trong <head> (trước paint).
  currentWS = qs.get("ws") || "";
  $("ws-detail-view").hidden = false;
  if (document.documentElement.classList.contains("ws-loading")) {
    wsLoad = { pct: 0, cap: setTimeout(wsLoadEnd, loadCap(0)) };   // sessions never arrive → still lifts
    $("ws-detail-view").inert = true;
    $("ws-detail-view").setAttribute("aria-busy", "true");
  }
  $("hdr-ws").hidden = false;
  cvInit();
  // ?tab= thắng trạng thái đã lưu: mọi màn của dashboard đều phải mở lại được bằng một URL.
  try { switchTab(qs.get("tab") || localStorage.getItem("orch-tab." + currentWS) || "agents"); }
  catch { /* tab mặc định */ }
  // Shell nói chuyện xuống: 'show' = pane vừa hiện/đổi bề rộng (xterm phải fit lại,
  // display:none đo được 0×0); 'theme' = user vừa đổi theme ở shell.
  window.addEventListener("message", (e) => {
    if (e.origin !== location.origin) return;
    const m = e.data || {};
    if (m.t === "show") {
      fitAll();
      if (refreshDirty) scheduleRefresh();   // lúc ẩn đã bỏ qua refresh
    }
    else if (m.t === "theme") applyTheme(m.pref);
    else if (m.t === "tab") switchTab(m.tab);
    else if (m.t === "focus") paneFocus(m.sid);
  });
  // xterm nuốt phím: chặn Ctrl+K ở pha capture (terminal không nhận chữ "k") rồi nhờ shell mở palette.
  // Rời iframe là terminal mất focus bên trong; shell đóng palette thì focus lại iframe → trả về đây.
  let palFrom = null;
  window.addEventListener("keydown", (e) => {
    if (!palKey(e)) return;
    palFrom = document.activeElement;
    try { parent.postMessage({ t: "palette" }, location.origin); } catch { /* không có shell */ }
  }, { capture: true });
  window.addEventListener("focus", () => { if (palFrom?.isConnected) palFrom.focus(); palFrom = null; });
  paneFocus(window.frameElement?.dataset.focus);   // shell gửi lúc pane chưa load
  refreshAll();
  agyLiveLoad();      // model agy thật của máy này cho select model ở panel
  // SSE CHỈ ở pane. HTTP/1.1 giới hạn 6 kết nối mỗi origin và EventSource giữ kết nối
  // vĩnh viễn — shell mở thêm một cái nữa là 2 pane + shell = 3, phần còn lại cho fetch
  // mỏng đi thấy rõ. Shell poll thay thế (nó chỉ cần đếm session ở màn Home).
  if (!location.search.includes("nosse")) connectSSE();
} else if (MINI) {
  miniBoot();
} else {
  applyTheme(themePref());
  notifySync();
  window.addEventListener("storage", (e) => { if (e.key === "orch-notify") notifySync(); });
  window.addEventListener("focus", notifySync);
  const st = shellLoad();
  const fromUrl = (qs.get("ws") || "").split(",").filter(Boolean);
  OPEN = (fromUrl.length ? fromUrl : (st.open || [])).slice(0, MAX_PANES);
  CURGROUP = qs.get("g") || st.group || "";
  // URL có ws= mà không có view= là link tới một workspace — trang đã lưu không được đè lên nó.
  const view = qs.has("view") ? qs.get("view") : fromUrl.length ? "" : st.view;
  Object.assign(SUB, st.sub);
  ACTIVE = !OPEN.length ? -1
    : fromUrl.length ? 0
    : Math.min(st.active == null ? 0 : st.active, OPEN.length - 1);
  // Trang đã bỏ (?view=studio, state cũ đã lưu) → về Home, không lộ ra workspace bên dưới nó.
  if (view && !SUBS[view]) { ACTIVE = -1; shellSave(); }
  if (SUBS[view]) openPage(view, qs.get("view") === view ? qs.get("tab") : SUB[view]);
  // Pane báo lên: workspace của nó không còn → đóng tab; 'palette' = Ctrl+K bấm trong pane.
  window.addEventListener("message", (e) => {
    if (e.origin !== location.origin) return;
    if ((e.data || {}).t === "gone") closeWs(e.data.ws);
    else if ((e.data || {}).t === "palette") palOpen();
    else if ((e.data || {}).t === "librarian") openPage("librarian");
  });
  window.addEventListener("keydown", (e) => { if (palKey(e)) palOpen(); }, { capture: true });
  $("pal-kbd").textContent = /Mac|iP(hone|ad|od)/.test(navigator.platform) ? "⌘K" : "Ctrl K";
  $("pal-q").addEventListener("keydown", (e) => {
    const n = palRows.length;
    if (e.key === "Escape") { e.stopPropagation(); palClose(); }
    else if (e.key === "ArrowDown" && n) palHi(palSel < 0 ? 0 : (palSel + 1) % n);
    else if (e.key === "ArrowUp" && n) palHi(palSel <= 0 ? n - 1 : palSel - 1);
    else if (e.key === "Enter") palRun(palSel);
    else return;
    e.preventDefault();
  });
  $("pal-list").addEventListener("mousemove", (e) => {
    const o = e.target.closest(".pal-o");
    if (o && +o.dataset.n !== palSel) palHi(+o.dataset.n);
  });
  $("pal-list").addEventListener("click", (e) => {
    const o = e.target.closest(".pal-o");
    if (o) palRun(+o.dataset.n);
  });
  // Duyệt thư mục: click folder trong panel → đi sâu vào (path ở data-path, không inline).
  $("sp-dir").addEventListener("click", (ev) => {
    const it = ev.target.closest(".dir-item");
    if (!it) return;
    // Kết quả tìm: click là CHỌN luôn (đã là thư mục đích). Duyệt cây: click là đi vào.
    if (it.dataset.pick) { $("sp-cwd").value = it.dataset.path; closeDirBrowse(); }
    else browseDir(it.dataset.path);
  });
  refreshAll();
  loadTemplates();
  agyLiveLoad();      // model agy thật của máy này cho form spawn
  toolsBadge();
  lbrPrompt();
  // Màn Home hiện số session mỗi workspace — poll nhẹ, không cần SSE (xem trên).
  setInterval(() => { if (ACTIVE < 0 && !document.hidden) refreshAll(); }, 5000);
}
