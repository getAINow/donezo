#!/usr/bin/env python3
"""Static self-check for the dashboard.

The UI is vanilla JS wired together by string ids and inline onclick attributes, so a
rename breaks it silently: the page still loads, the button just does nothing. These four
checks catch exactly that class of breakage.

    python3 static/orchestrator/check_ui.py
"""
import re
import html
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# encoding="utf-8" BẮT BUỘC: không truyền thì read_text() theo locale, và trên Windows locale
# là cp1252 — index.html/app.js có comment tiếng Việt, gạch dài, ký tự khung nên vỡ ngay
# ở CI (UnicodeDecodeError), dù chạy tốt trên Linux.
HTML = (HERE / "index.html").read_text(encoding="utf-8")
JS = (HERE / "app.js").read_text(encoding="utf-8")

# Cùng lý do cho chiều ra: tên rule CSS in ra khi FAIL có thể chứa non-ASCII, console
# Windows mặc định cp1252 sẽ ném UnicodeEncodeError và giấu mất chính cái lỗi cần đọc.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):   # stream bị thay bằng thứ không reconfigure được
        pass

# Tên có sẵn của trình duyệt/JS + từ khoá — xuất hiện trong onclick nhưng không phải hàm của app.
BUILTIN = {
    "confirm", "alert", "prompt", "getElementById", "stopPropagation",
    "parseInt", "parseFloat", "String", "Number", "Boolean", "JSON",
    "if", "for", "while", "return", "typeof",
}

fails = []


def check(name, bad, hint):
    if bad:
        fails.append(f"{name}: {hint}\n    " + "\n    ".join(sorted(bad)))
    print(("FAIL " if bad else "ok   ") + name)


# 1 · Mọi $("id") trong JS phải tồn tại trong HTML.
html_ids = set(re.findall(r'id="([^"]+)"', HTML))
js_ids = set(re.findall(r'\$\("([^"]+)"\)', JS))
# Các id do chính JS sinh ra rồi mới truy vấn lại.
js_made = set(re.findall(r'\bid\s*=\s*"([\w-]+)"', JS)) | set(
    re.findall(r'<(?:svg|div|textarea|span)\s+id="([\w-]+)"', JS)
)
check("every $(\"id\") exists in index.html", js_ids - html_ids - js_made,
      "referenced by app.js but no such element")

# 2 · Mọi hàm gọi trong handler inline (onclick/onchange/oninput/onfocus/onmousedown…) phải
# được gán vào window ở app.js. KHÔNG chỉ onclick: ô chọn
# phiên chạy bằng onchange/onmousedown — sót attribute nào là loại đó không được kiểm, và một cái tên
# gõ sai ở đó im lặng y hệt onclick (element vẫn hiện, gõ vào thì không có gì xảy ra).
# KHÔNG neo ^: app.js gán nhiều hàm trên cùng một dòng.
exported = set(re.findall(r"\bwindow\.(\w+)\s*=", JS))
called = set()
for src in (HTML, JS):
    for body in re.findall(r'\bon[a-z]+="([^"]*)"', src):
        # ${...} chạy lúc render trong scope JS, không phải trong onclick → bỏ đi.
        # (?<![.\w$]) bỏ lời gọi phương thức (this.value.trim()) — chỉ còn hàm toàn cục.
        called |= set(re.findall(r"(?<![.\w$])([a-zA-Z_$][\w$]*)\s*\(",
                                 re.sub(r"\$\{[^}]*\}", "", body)))
check("every inline handler is exported", called - exported - BUILTIN,
      "called from an inline on*= handler but never assigned to window.*")

# 3 · Mọi icon <use href="#i-x"> phải có <symbol> tương ứng trong sprite.
symbols = set(re.findall(r'<symbol id="(i-[\w-]+)"', HTML))
used = set(re.findall(r'href="#(i-[\w-]+)"', HTML)) | {
    "i-" + n for n in re.findall(r'ic\("([\w-]+)"', JS)
}
check("every icon exists in the sprite", used - symbols, "no <symbol> with this id")

# 4 · Không màu hardcode ngoài khối token — hardcode là hỏng dark mode âm thầm.
style = HTML.split("<style>", 1)[1].split("</style>", 1)[0]
tokens_end = style.rindex("--ring:")
body_css = style[style.index("}", tokens_end):]
stray = set(re.findall(r"#[0-9a-fA-F]{3,8}\b", body_css)) | set(
    re.findall(r"rgba?\([^)]*\)", body_css)
)
# VS Code tự sơn nền của nó.
stray -= {"#1e1e1e"}
check("no hardcoded colors outside the token block", stray,
      "put it in :root / :root[data-theme=dark] instead")

# 5 · Mỗi .term-slot phải mang data-key riêng. Card agent và card editor của CÙNG một session
# dùng chung sổ cvTerms; trùng key là hai card cùng trỏ vào một xterm, và cái sau cướp host của
# cái trước — trên màn hình là một card bỗng trống trơn, không lỗi, không log.
slots = re.findall(r'<div class="term-slot"([^>]*)>', JS)
check("every terminal slot carries a data-key",
      {s.strip() for s in slots if "data-key" not in s},
      "attachTerms keys cvTerms by data-key; without it the agent terminal and the editor of the "
      "same session collide on one xterm")

# 6 · Bản xterm vendor phải còn miếng vá toạ độ chuột. Card nằm trong #world có transform:scale(k);
# bản gốc của xterm trộn pixel màn hình (getBoundingClientRect) với cell size dạng CSS, nên mọi
# mức zoom khác 100% là bôi chọn trúng nhầm dòng — lệch = hàng × |1-k|, càng xa mép trên càng sai.
# Nâng cấp xterm sẽ ghi đè im lặng: không có chốt này thì bug quay lại mà không ai biết.
XTERM = (HERE / "vendor" / "xterm.js").read_text(encoding="utf-8")
missing = set()
if "PATCHED-FOR-ORCHESTRATOR" not in XTERM:
    missing.add("marker comment")
if "/u-n,(t.clientY-s.top)/d-o]" not in XTERM:
    missing.add("the divide-by-scale expression in getCoordsRelativeToElement")
check("the vendored xterm keeps its mouse-coordinate patch", missing,
      "re-apply it after upgrading xterm, or selection breaks at every zoom level except 100%")

# 7 · Terminal sống qua mọi lần đổi cửa sổ. attachTerms hủy terminal của key không còn slot trong DOM,
# nên luật là: MỌI session render card + slot của nó, đang hiện hay không; ẩn = class/inert, không
# phải bỏ khỏi DOM. Hỏng im lặng: chỉ render card đang chọn là đổi cửa sổ = đóng WebSocket, mất scrollback.
gaps = set()
_at = JS[JS.index("function attachTerms()"):JS.index("function fillSignalForm(")]
if "if (!seen.has(key)) destroyTerm(key)" not in _at:
    gaps.add("attachTerms must destroy a terminal only when its key has no slot left in the DOM")
if re.search(r"inert|\.shown|selSid|visibility|hidden", _at):
    gaps.add("attachTerms must not look at whether a window is shown: hidden is not gone")
_rc = JS[JS.index("function renderCanvas("):JS.index("function cvInit(")]
if 'sessions.map((s) =>' not in _rc or re.search(r"sessions\.filter\([^)]*selSid", _rc):
    gaps.add("renderCanvas must render a card for EVERY session, not only the selected one")
if "el.inert = !shown" not in JS or '.node { position: absolute; inset: 0;' not in style:
    gaps.add("a hidden window stays in the DOM, stacked with a real size, inert so it gets no keys")
_ft = JS[JS.index("function fitTerm("):JS.index("function destroyTerm(")]
if 'closest("[inert]")' not in _ft or "c < 2 || r < 2" not in _ft:
    gaps.add("fitTerm must skip hidden windows and never send a resize under 2 cols/rows")
if "new ResizeObserver(" not in JS or "function scheduleFit(t)" not in JS:
    gaps.add("one debounced fit path: a ResizeObserver on the terminal host calls scheduleFit")
check("hiding a window never kills or resizes its terminal", gaps,
      "a terminal dies only when its slot leaves the DOM; every session keeps its slot")

# 7b · Opening a workspace with many agents must be fast: xterm measures glyphs via offsetWidth, a layout of
# the whole page, so 15 terminals opened in one frame froze it ~5 s (cost ~N²). Hidden cards skip layout; only
# the shown terminal starts at once, the rest one per idle period (they still all open: queued signals use them).
gaps = set()
if not re.search(r"\.node:not\(\.shown\)\s*\{[^}]*content-visibility:\s*hidden", style):
    gaps.add("hidden cards need .node:not(.shown) { content-visibility: hidden } so they skip layout")
if "startTerm(" in _at or "requestAnimationFrame(startTerms)" not in _at:
    gaps.add("attachTerms must hand starting to startTerms, never start terminals itself")
_st = JS[JS.index("function startTerms()"):JS.index("function attachTerms()")]
if _st.count("startTerm(") != 2 or not re.search(r'if \(t\.host\.closest\("\.node\.shown"\)\) startTerm\(t\)', _st) \
        or "requestIdleCallback(run" not in _st:
    gaps.add("startTerms starts only the shown terminal at once, the rest one per requestIdleCallback")
if "startTerms();" not in JS[JS.index("function markSelection()"):JS.index("function pairBudget(")]:
    gaps.add("markSelection must start the terminal of a card shown before its turn")
check("opening a workspace starts the shown terminal first, hidden ones staggered, hidden cards skip layout",
      gaps, "without it 15 agents freeze the page ~5 s (xterm glyph measuring lays out every card)")

# 7c · A pane's first load sits behind a loading screen until every terminal is ready: percent never goes back,
# 100 only when all are ready, 0 terminals = done at once, and a cap so a broken terminal never traps the user.
import json
import os
import subprocess
gaps = set()
_ls = JS[JS.index("const loadCap = "):JS.index("let wsLoad = null;")]
js = _ls + """const r = [loadStep(0, 0, 0, 0), loadStep(1, 3, 67, 0), loadStep(14, 15, 87, 0), loadStep(15, 15, 93, 0),
  loadStep(199, 200, 0, 0), loadStep(0, 4, 0, 11999), loadStep(0, 4, 0, 12000)];
let prev = 0, back = false; for (let i = 0; i <= 15; i++) { const s = loadStep(i, 15, prev, 0); back ||= s.pct < prev; prev = s.pct; }
console.log(JSON.stringify([...r.map((s) => [s.pct, s.done]), back]));"""
want = "[[100,true],[67,false],[93,false],[100,true],[99,false],[0,false],[0,true],false]"
try:
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20, env={**os.environ}).stdout.strip()
    if out != want:
        gaps.add(f"loadStep: percent never back, 100 only when all ready, 0 slots done, cap 10 s + 0.5 s each (got {out!r})")
except FileNotFoundError:
    pass   # no node: the structural checks below still run
# Readiness timing, simulated: no output → 5 s; a burst then quiet → 150 ms after it; a spinner that never
# goes quiet → 600 ms after its first output, not the 5 s fallback.
if "const settleIn = " not in JS:
    gaps.add("settleIn (pure readiness timing) is gone")
else:
    js = JS[JS.index("const settleIn = "):JS.index("function termSettle(")] + """
const sim = (msgs) => { let first = null, due = settleIn(5000, 0, 0, null);
  for (const m of msgs) { if (m >= due) break; first ??= m; due = m + settleIn(150, m, 0, first); } return Math.round(due); };
console.log(JSON.stringify([sim([]), sim([10, 20, 30]), sim(Array.from({length: 100}, (_, i) => 10 + 100 * i)), sim([4990])]));"""
    try:
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20, env={**os.environ}).stdout.strip()
        if out != "[5000,180,610,5000]":
            gaps.add(f"settleIn: ready 5 s after open with no output, 150 ms after output goes quiet, 600 ms after "
                     f"the first output even if it never goes quiet (got {out!r})")
    except FileNotFoundError:
        pass
_head = HTML[:HTML.index("</script>")]
if 'if (q.has("pane") && !q.has("empty")) document.documentElement.classList.add("ws-loading")' not in _head:
    gaps.add("the <head> script must cover a new pane (unless the shell says it is empty) before its first paint")
if re.search(r"classList\.(add|toggle)\([^)]*ws-loading", JS):
    gaps.add("app.js may only lift the loading screen: a pane shows it on its first load only, never again")
_bar = HTML[HTML.index('id="ws-load"'):][:600]
if not all(a in _bar for a in ('role="progressbar"', 'aria-valuemin="0"', 'aria-valuemax="100"', "aria-valuenow", "aria-label")):
    gaps.add("#ws-load needs a progressbar with aria-valuemin/max/now and a label")
if not re.search(r"prefers-reduced-motion: reduce\) \{ \.wl-bar > span \{ transition: none; \}", HTML):
    gaps.add("the bar must not animate with prefers-reduced-motion")
_ct = JS[JS.index("function connectTerm("):JS.index("function termSettle(")]
if "termReady(t)" not in _ct or "termSettle(t, 5000)" not in _ct or "termSettle(t, 150)" not in _ct \
        or "t.firstAt ??= performance.now()" not in _ct or "settleIn(ms, performance.now(), t.openAt, t.firstAt)" not in JS:
    gaps.add("connectTerm must mark a terminal ready on close, after its output goes quiet, 600 ms after its first "
             "output, or 5 s after it opened")
check("a new pane shows a loading screen until its terminals are ready, once", gaps,
      "a half-loaded workspace, a bar that goes back, or a screen that never lifts")

# 8 · Canvas tự do (pan, zoom, kéo, giãn, minimap, mũi tên, thanh chip) đã bỏ hẳn: bố cục cố định.
gaps = set(re.findall(r"\b(?:cvZoom|cvFit|applyView|snapPairs|layoutZones|applySize|refitNode|saveNodeGeom"
                      r"|redrawMinimap|mmInit|redrawEdges|renderWinBar)\b|win-chips|cv-toolbar|id=\"minimap\"",
                      JS + HTML))
check("the free canvas stays gone", gaps,
      "the workspace page is a fixed layout: one agent, a window list and the inspector")

# 8b · Grid (nhiều agent cạnh nhau) đã bỏ: chỉ một terminal tại một thời điểm.
gaps = set(re.findall(r"\b(?:toggleGrid|gridTiles|ag-mode)\b|world\.grid", JS + HTML))
check("the Grid view stays gone", gaps, "the Agents tab shows one agent's card; no Grid button or tile state")

# 10 · Màn Home dùng MỘT grid cho hai tầng (group / workspace của group). Hỏng im lặng ở đây là
# lọc bị bỏ đi: grid lại liệt kê MỌI workspace (hoặc sidebar thành một danh sách phẳng), trông vẫn chạy, nhưng group thành
# vô nghĩa — và ở máy nhiều workspace thì đó đúng là cái nó sinh ra để chữa.
gaps = set()
if "function renderHome()" not in JS:
    gaps.add("renderHome() — the one renderer both Home layers go through")
if "wsOfGroup = (gid)" not in JS:
    gaps.add("wsOfGroup() — the filter that makes a group mean anything")
if "GROUPS.map((g) =>" not in JS or "all = wsOfGroup(g.id)" not in JS or "all.map((w) => row(" not in JS:
    gaps.add("renderShellTabs must list workspaces UNDER their group heading, not one flat list")
# Cả tiêu đề group là nút thu/mở (mũi tên nhỏ một mình thì người dùng bấm tên rồi tưởng hỏng).
if "class=\"sb-grp\" onclick=\"toggleGroupFold(" not in JS:
    gaps.add("the whole sidebar group heading must fold/unfold its workspaces")
if "renderWorkspaceGrid" in JS:
    gaps.add("renderWorkspaceGrid is gone — a call left behind renders the old flat list")
for fn in ("openGroup", "newGroup", "newWorkspace", "moveWsGroup"):
    if f"window.{fn} = {fn}" not in JS:
        gaps.add(f"{fn} must be exported — it is only reachable from an inline handler")
check("the Home screen keeps its group layer", gaps,
      "a group is a filter; drop the filter and it is decoration")

# 11 · Modal MCP ghi cho MỌI CLI đang cài, nên /api/mcp trả {clis, servers} chứ không còn là một
# mảng trần. Đọc nhầm shape thì modal hiện "Nothing registered yet" trên một máy đầy server.
gaps = set()
if 'const r = await api("/api/mcp");' not in JS or "r.servers" not in JS:
    gaps.add("mcpLoad must read r.servers — /api/mcp is {clis, servers}, not an array")
if "mcpClis = r.clis" not in JS:
    gaps.add("mcpClis — the per-row tags have nothing to compare against without it")
if "cli-tag" not in JS or ".cli-tag" not in style:
    gaps.add("the per-CLI tag that shows which CLIs actually have a server")
check("the MCP modal speaks for every CLI", gaps,
      "an agent on agy reads a different file than claude")

# 12 · Mọi card agent có nút editor, không cần cờ nào. Không còn chế độ dev.
gaps = set()
if "dev_mode" in JS or "DEV" in re.findall(r"\bDEV\b", JS):
    gaps.add("the DEV branch must stay gone: the buttons no longer depend on a server flag")
if "window.openEditor = openEditor" not in JS or "`openEditor('${id}')`" not in JS:
    gaps.add("the card must offer the editor button, and openEditor must be exported")
check("every agent card has the editor button", gaps,
      "no flag should decide who can open the editor")

# 12b · Card editor: những thứ chỉ hỏng khi người thật dùng.
gaps = set()
if 'registerOscHandler(52' not in JS or '"ed:"' not in JS:
    gaps.add("OSC 52 handler on ed: terminals — Ctrl+C in nvim never reaches the browser clipboard")
if "readText" in JS.split("registerOscHandler(52")[1].split("});")[0]:
    gaps.add("the OSC 52 handler must stay write-only: a program must not read the clipboard")
if "wireEditorTerm(t)" not in JS or "t.key.startsWith(\"ed:\")" not in JS:
    gaps.add("wireEditorTerm must only run on editor terminals, agents keep their own Ctrl+C/Ctrl+V")
if '"Symbols Nerd Font Mono"' not in style or "SymbolsNerdFontMono-Regular.woff2" not in style:
    gaps.add("@font-face for the icon font — without it the file tree draws empty boxes")
font = HERE / "vendor" / "fonts" / "SymbolsNerdFontMono-Regular.woff2"
if not font.is_file() or not (HERE / "vendor" / "fonts" / "SymbolsNerdFont-LICENSE.txt").is_file():
    gaps.add("the bundled icon font and its licence")
if 'document.fonts.load(\'12px "Symbols Nerd Font Mono"\'' not in JS:
    gaps.add("xterm must wait for the icon font or the first frame has empty boxes")
if "edView[st.session]" not in JS or 'i === 0 ? "on"' in JS:
    gaps.add("the highlighted tab must come from edView — the first tab must not win on re-render")
if "Source Control" not in JS or '"Files"' not in JS:
    gaps.add("the head tabs say Files and Source Control")
if "ed-status" not in JS or ".ed-status" not in style or "Downloading the editor" not in JS:
    gaps.add("text on the card during the first download, not a black rectangle")
check("the editor card keeps clipboard, icons, tab highlight and download text", gaps,
      "these only break in front of a real user")

# 13 · Ba control chủ app đã bỏ (Delegate a task, SKILL, duyệt thư mục); nút trình quản lý file
# của OS dời lên header card editor.
gaps = set()
if "Delegate a task" in HTML or "td-modal" in HTML:
    gaps.add("the Delegate a task button/dialog is back")
for gone in ("editSkill", "saveSkill", "openFolderCard", "closeFolderCard", "folderCardHtml", "folderGo", "teamDelegate"):
    if gone in JS:
        gaps.add(f"{gone} is back")
head = JS[JS.index("function editorCardHtml("):].split("${body}", 1)[0]
if "onclick=\"openFolder('${sid}')\"" not in head or "window.openFolder = openFolder" not in JS:
    gaps.add("the editor card head needs the exported openFolder( button")
check("removed controls stay gone, the editor head opens the file manager", gaps,
      "see the three removals")

# 14 · Form spawn phải đi HAI bước: group rồi mới workspace. Hỏng im lặng theo hai kiểu:
#   - quay lại danh sách phẳng mọi workspace của cả máy — vẫn spawn được, chỉ là dễ spawn nhầm
#     chỗ, đúng thứ group sinh ra để chữa;
#   - workspace lại có mặc định. Card 'default' đã bỏ khỏi form, nên không chọn mà vẫn gửi được
#     là agent rơi vào workspace fallback, nơi không hiện trên màn Home.
gaps = set()
if 'pickCard("group"' not in JS:
    gaps.add("the group step — without it the form is a flat list again")
if "wsOfGroup(spSel.group)" not in JS:
    gaps.add("the workspace list must be filtered by the picked group")
if "spSel = { group:" not in JS:
    gaps.add("spSel must carry the picked group")
if '!spSel.ws ? "Pick a workspace"' not in JS:
    gaps.add("workspace has no default any more, so the form must refuse an empty one")
if 'name: "default"' in JS:
    gaps.add("the 'default' workspace card is gone — a leftover puts it back in the picker")
if "wsOfGroup(g.id).length" not in JS:
    gaps.add("a group card must count the workspaces the grid actually shows, "
             "not the server's count of every row")
check("spawning goes through a group first", gaps,
      "a flat list of every workspace on the machine is what groups exist to replace")

# 15 · Ctrl+K phải mở palette ở MỌI chỗ, kể cả khi focus nằm trong terminal của pane. Hỏng im lặng:
#   - bỏ capture:true → xterm nhận phím trước, terminal gõ ra "k" (hoặc xoá dòng) và palette không mở;
#   - mất relay {t:"palette"} pane→shell → Ctrl+K chỉ chạy ở màn Home, trong workspace thì im;
#   - mất {t:"focus"} → chọn agent trong palette mở đúng workspace nhưng không chọn card nào.
gaps = set()
if 'addEventListener("keydown", (e) => { if (palKey(e)) palOpen(); }, { capture: true })' not in JS:
    gaps.add("the shell's capture-phase Ctrl+K listener")
if 'parent.postMessage({ t: "palette" }, location.origin)' not in JS \
        or "}, { capture: true });" not in JS[JS.index('t: "palette" }, location.origin)'):][:120]:
    gaps.add("the pane's capture-phase Ctrl+K relay to the shell")
if '(e.data || {}).t === "palette") palOpen()' not in JS:
    gaps.add("the shell's handler for the pane's {t:\"palette\"} message")
if 'm.t === "focus") paneFocus(m.sid)' not in JS or "paneFocus(window.frameElement?.dataset.focus)" not in JS:
    gaps.add("the pane's {t:\"focus\"} handler and its boot-time fallback for a pane not yet loaded")
if 'id="pal-btn"' not in HTML or 'onclick="palOpen()"' not in HTML:
    gaps.add("the sidebar 'Search or run…' button")
check("Ctrl+K opens the palette from anywhere, even a terminal", gaps,
      "xterm swallows keys, so the pane has to catch Ctrl+K before it and hand it to the shell")

# 16 · Hàng trong danh sách cửa sổ hiện cửa sổ đó qua focusNode; ghim cửa sổ đã bỏ hẳn. Regex chỉ bắt tên
# của tính năng đó: ghim HỘI THOẠI (resume_id, biến `pinned` trong danh sách phiên) dùng chữ khác.
gaps = set(re.findall(r'pinWindow|unpinWindow|applyPin|pinnedNid|rzw|\.pinned\b|"pinned"', JS + HTML))
if not re.search(r'''class="win-row[^>]*onclick="focusNode\('\$\{esc\(nid\)\}'\)"''', JS):
    gaps.add("the window-list row's onclick must be focusNode(nid)")
if 'aria-current' not in JS or 'id="win-list"' not in HTML:
    gaps.add("#win-list rows mark the selected one with aria-current")
check("window-list rows show the window, window pinning stays gone", gaps,
      "a row goes through focusNode; no second navigation or pin state")

# 17 · Ô tìm card và Studio đã bỏ hẳn. Sót mảnh nào là hỏng im lặng: một nút bấm không có gì xảy
# ra, hoặc một lời gọi tới route server không còn. Thứ còn lại: focusNode + chip, lối vào trang
# chỉ còn Settings. (?<![-\w]): "story-studio" trong placeholder là tên server ví dụ, không phải tính năng.
pat = (r'cv-find|find-pop|find-row|\b(?:findOpen|findFilter|findClose|findHold|findPick|findKey|findPos'
       r'|renderFindPop)\b|(?<![-\w])studio-(?:btn|view)\b|openPage\([\'"]studio'
       r'|\b(?:img|snd|sed|tts|lib)(?:[A-Z]\w*)\b|id="(?:img|snd|sed|tts|lib)-[\w-]+"'
       r'|/api/(?:images|sounds|tts)|/v1/images|\bi-(?:music|speak|library|image)\b')
gaps = set(re.findall(pat, JS + HTML))
if "window.focusNode = focusNode" not in JS or 'id="win-list"' not in HTML:
    gaps.add("focusNode and the window list stay: rows, Show and the palette use them")
if 'const SUBS = { settings: [' not in JS:
    gaps.add("SUBS must list every full-screen page (Settings, Librarian): it is what openPage trusts")
if "if (view && !SUBS[view]) { ACTIVE = -1; shellSave(); }" not in JS:
    gaps.add("a stale ?view=studio or stored shell state must land on Home")
check("the find box and Studio stay gone", gaps,
      "both were removed on purpose; plugins will bring such features back, not leftovers")

# 19 · Dismiss gọi route discard, mà có worktree thì discard xoá luôn nhánh: chỉ hàng không có worktree
# mới được có nút này.
gaps = set()
row = re.search(r"(.{0,80})<button[^>]*/discard'\)\">Dismiss</button>", JS)
if not row or "!t.worktree" not in row.group(1):
    gaps.add("the Home row's Dismiss must be guarded by !t.worktree")
if '"Reflect failed"' not in JS:
    gaps.add("the row title Reflect failed")
check("Home offers Dismiss only with no worktree", gaps,
      "Discard on a worktree row deletes a branch")
check("the Verify again button is gone", {w for w in ("Verify again", "teamReverify") if w in JS},
      "app.js must not offer Verify again")

# 20 · Spawn chạy lâu và server chỉ thấy trùng tên sau khi request đầu đăng ký xong: nút còn bấm được
# trong lúc chờ là tạo được hai agent cùng tên.
gaps = set()
spawn = JS[JS.index("async function spawnAgent()"):JS.index("window.spawnAgent = spawnAgent")]
if 'id="sp-submit"' not in HTML:
    gaps.add("the Create agent button needs id=sp-submit")
off, on = spawn.find('$("sp-submit").disabled = true'), spawn.find('finally { $("sp-submit").disabled = false; }')
if off < spawn.find("if (missing) return"):
    gaps.add("spawnAgent must disable sp-submit after the validation return")
if on < off:
    gaps.add("spawnAgent must re-enable sp-submit in finally")
check("Create agent is blocked while a spawn runs", gaps,
      "a second click during the request spawns a duplicate")

# 21 · Đồng hồ context/cache trên card + plan usage ở thanh trên: số liệu tới qua SSE và được vá
# TẠI CHỖ. Mất một mảnh là đồng hồ đứng im mà không lỗi gì — hoặc tệ hơn, mỗi lượt gọi API của run
# nền lại dựng lại cả canvas.
gaps = set()
if 'id="plan-usage"' not in HTML or ".ctx-meter" not in HTML:
    gaps.add("index.html needs #plan-usage and the .ctx-meter style")
if "${meterHtml(s)}" not in JS or 'class="ctx-meter" data-meter=' not in JS:
    gaps.add("agentCard must render the meter span (hidden when there is no data)")
if ('ev.type === "meter") return meterLive(ev)' not in JS
        or 'ev.type === "plan_usage") return renderPlan(ev.plan)' not in JS):
    gaps.add("the SSE handler must apply meter / plan_usage events and return before the refresh")
if "renderPlan(health.plan_usage)" not in JS:
    gaps.add("refresh must render plan usage from /health (reload shows it again)")
check("the context meter and plan usage update live", gaps,
      "the meter freezes, or every API call of a background run rebuilds the canvas")

# 22 · Tab Knowledge: chỉ đọc. Mất một mảnh dây là bấm tab không có gì; một api(..., "POST") lọt vào
# là cái tab "chỉ để xem" bắt đầu đổi dữ liệu.
gaps = set()
if 'id="tab-btn-knowledge"' not in HTML or 'id="tab-knowledge" hidden' not in HTML or 'id="kg-svg"' not in HTML:
    gaps.add("index.html needs #tab-btn-knowledge, a hidden #tab-knowledge and #kg-svg")
if not re.search(r'const TABS = \[[^\]]*"knowledge"', JS):
    gaps.add("TABS must list knowledge")
tabs = JS[JS.index("function switchTab("):JS.index("window.switchTab = switchTab")]
if '$("tab-knowledge").hidden = name !== "knowledge"' not in tabs or 'name === "knowledge") kgLoad()' not in tabs:
    gaps.add("switchTab must show #tab-knowledge and load it")
kgjs = JS[JS.index("const KG_R"):JS.index('window.addEventListener("resize", () => {\n  if (!kg')]
if re.search(r'api\([^)]*,\s*"(POST|PUT|DELETE|PATCH)"|\bact\(|method:', kgjs):
    gaps.add("the Knowledge code must only GET")
if ('kg-looked_up' not in kgjs or 'id="kg-arrow-looked_up"' not in HTML or '.kg-l.kg-looked_up' not in HTML
        or '>Looked up</span>' not in HTML or "Searched, found nothing:" not in kgjs):
    gaps.add("looked_up links need their own class, arrow, legend entry and the agent's gaps on hover")
check("the Knowledge tab is wired and read-only", gaps,
      "the tab button does nothing, or the read-only graph writes data")

# 23 · Tab Board: backlog của một agent. Thiếu picker / một cột là tab mở ra mà không dùng được.
# Card do director thêm (board_add): không có ô thêm của người dùng, không có cột đề xuất.
gaps = set()
if not re.search(r'const TABS = \[[^\]]*"board"', JS):
    gaps.add("TABS must list board")
if 'id="tab-btn-board"' not in HTML or 'id="tab-board" hidden' not in HTML:
    gaps.add("index.html needs #tab-btn-board and a hidden #tab-board")
if '$("tab-board").hidden = name !== "board"' not in tabs or 'name === "board") boardLoad()' not in tabs:
    gaps.add("switchTab must show #tab-board and load it")
if 'id="bd-agent"' not in HTML or 'onchange="boardPick(' not in HTML:
    gaps.add("the Board tab needs its agent picker #bd-agent")
for gone in ('id="bd-add"', 'id="bd-title"', "boardAdd", '"proposed"', "boardDecide", "HOME.proposed",
             'id="board-proposed"', "bdTabCount", "for your decision"):
    if gone in JS or gone in HTML:
        gaps.add(f"{gone} must be gone: no user add form, no proposals")
if ('const BD_COLS = [["todo", "To do"], ["in_progress", "In progress"], ["done", "Done"], ["dropped", "Dropped"]];'
        not in JS):
    gaps.add("BD_COLS must be exactly To do, In progress, Done, Dropped")
if "Agents add cards with <code>board_add</code>" not in HTML:
    gaps.add("the empty board must say that agents add cards")
if 'id="bd-msg"' not in HTML:
    gaps.add("#bd-msg must stay: boardDo shows errors there when no card dialog is open")
if "if (boardVisible()) boardLoad()" not in JS:
    gaps.add("refresh (SSE) must reload an open Board tab")
check("the Board tab is wired: picker, four columns, no add form, no proposals", gaps,
      "the tab opens empty, a column is missing, or a removed feature is back")

# 23b · Board của một director: picker chọn board (không có "All agents"; mặc định board nhiều card mở nhất),
# card ghi ai giữ (người · agent); ai viết nó thì nằm trong hộp thoại.
gaps = set()
load = JS[JS.index("async function boardLoad("):JS.index("function shareRender(")]
render = JS[JS.index("function boardRender("):JS.index("function bdDraw(")]
if ("score(s) > score(b)" not in load or 'api("/api/board" + bdQ({ owner_id: bdOwner }))' not in load
        or 'api("/api/board/share" + bdQ({ owner_id: bdOwner }))' not in load):
    gaps.add("boardLoad must pick the board with most open cards and load that board's cards and share settings")
if "All agents" in JS or "All agents" in HTML or '$("bd-agent").innerHTML = agents.map(' not in render:
    gaps.add("the picker lists the directors' boards only: no All agents")
who = "".join(re.findall(r"\nconst bdWho = [^;]*;", JS))
face = JS[JS.index("function bdCard("):JS.index("function bdDialog(")]
if ('c.status === "in_progress" ? [c.claimed_by, c.claimed_agent].filter(Boolean).join(" · ")' not in who
        or "Held by ${esc(who)}" not in face or "created_by" in who + face):
    gaps.add("an in-progress card must say Held by person · agent; who wrote it belongs in the dialog only")
sh = JS[JS.index("async function boardSync("):JS.index("window.boardSync = boardSync")]
if ("Share ${who ? who.name" not in sh or sh.count("owner_id: bdOwner") != 2 or 'id="sh-title-t"' not in HTML):
    gaps.add("Share and Sync must act on the picked director's board, and the dialog must name it")
check("the Board tab shows one director's board; Share and Sync act on it; cards say who holds them", gaps,
      "the board mixes directors, or Share/Sync act on another board, or a held card does not say who holds it")

# 23c · Share: board đi qua git remote. Tên + link có nhãn, Sync ẩn khi chưa có link, kết quả hiện ra.
gaps = set()
m = HTML[HTML.index('<div id="sh-modal"'):HTML.index("</form>", HTML.index('<div id="sh-modal"'))]
for need in ('class="modal-overlay" hidden', 'role="dialog" aria-modal="true" aria-labelledby="sh-title"',
             '<label for="sh-name">Your name</label>', '<label for="sh-remote">Git remote link</label>',
             'placeholder="https://github.com/team/board.git"', "Everything on this board is sent to that remote.",
             'type="submit"', 'id="sh-msg"'):
    if need not in m:
        gaps.add(f"the Share dialog needs {need}")
head = HTML[HTML.index('<div id="tab-board"'):HTML.index('id="bd-cols"')]
for need in ('id="bd-share"', 'onclick="shareOpen()"', 'id="bd-sync"', 'onclick="boardSync()"', 'id="bd-sync-st"',
             'role="status"'):
    if need not in head:
        gaps.add(f"the Board tab head needs {need}")
sr = JS[JS.index("function shareRender("):JS.index("async function boardSync(")]
for need in ('$("bd-sync").hidden = !has;', '$("bd-sync").disabled = bdSyncing', "Syncing…", "received,", "sent", "Sync failed: ${l.error}"):
    if need not in sr:
        gaps.add(f"shareRender must show {need}")
if '!$("sh-modal").hidden) shareClose()' not in JS:
    gaps.add("Escape must close the Share dialog")
if "share" not in JS[JS.index("async function boardLoad("):JS.index("function shareRender(")]:
    gaps.add("boardLoad must load the share settings with the cards")
if "c.created_by" not in JS[JS.index("function bdDialog("):JS.index("function boardRender(")]:
    gaps.add("the card dialog must say who wrote the card (created_by)")
if "#bd-sync[hidden] { display: none; }" not in HTML:
    gaps.add("#bd-sync needs its own [hidden] rule: .team-head > button sets display")
check("the Board tab can be shared: name, remote link, Sync with progress and its result", gaps,
      "the Share dialog or the Sync button is missing or not wired")

# 24b · Card trong cột chỉ có số, tiêu đề, ai giữ, khâu đang làm (card dài làm cột không đọc lướt được); bấm mở
# #bd-modal giữ mọi nút.
gaps = set()
card = JS[JS.index("function bdCard("):JS.index("function bdDialog(")]
cards = JS[JS.index("function bdDialog("):JS.index("function boardRender(")]
if '#${c.id}' not in card or "esc(c.title)" not in card or 'onclick="boardOpen(${c.id})"' not in card:
    gaps.add("the compact card must show #<id> and the title and open the dialog on click")
if "return `<button" not in card or 'aria-label="Card #${c.id}' not in card:
    gaps.add("the compact card must be a button whose name has the number and title")
for bad in ("c.body", "c.note", "<select", "boardEditOpen", "boardDelete", "boardMove"):
    if bad in card:
        gaps.add(f"the compact card must not hold {bad}: it belongs in the dialog")
for need in ("#${c.id}", "esc(c.body)", "c.note", "esc(note)", "boardMove(${c.id}", "boardEditOpen(${c.id})",
             "boardDelete(${c.id})"):
    if need not in cards:
        gaps.add(f"the card dialog must hold {need}")
m = HTML[HTML.index('<div id="bd-modal"'):HTML.index("</div>", HTML.index('id="bd-m-msg"'))]
if ('class="modal-overlay" hidden' not in m or 'role="dialog" aria-modal="true" aria-labelledby="bd-m-title"' not in m
        or "event.target === this && !bdEdit) boardClose()" not in m):
    gaps.add("#bd-modal must use the modal-overlay dialog pattern; an overlay click closes it only when no form is open")
if ("if (cols === bdColsHtml) return;" not in JS or "if (!force && html === bdMHtml) return;" not in JS
        or "nb.scrollTop = top" not in JS):
    gaps.add("a refresh that changes no card must not rewrite #bd-cols or #bd-m, and a redraw keeps the body scroll")
if '!$("bd-modal").hidden) boardClose()' not in JS:
    gaps.add("Escape must close the card dialog")
if "if (!force && bdEdit) return;" not in JS:
    gaps.add("a live refresh must not redraw the dialog while the user types in it")
check("Board cards stay short; the card dialog holds the body and every action", gaps,
      "the columns are long again, or a card cannot be read or acted on")

# 24c · Nhìn lướt Board: card có sub-agent đang làm thì hiện khâu trên mặt, không lộ id st_…; hộp thoại nói mỗi thứ
# một lần. Chạy bdCard / bdDialog thật bằng node trên vài card mẫu.
def js_fn(name):
    m = re.search(r"\nfunction " + name + r"\(.*?\n}\n", JS, re.S)
    return m.group(0) if m else ""


gaps = set()
js = """const esc = (s) => String(s ?? ""), ic = () => "", badge = (t) => `<b>${t}</b>`; let bdEdit = 0, SHARE = { name: "Robin" };
""" + "\n".join(re.findall(r"\nconst (?:ST_ACTIVE|ST_STAGES|ST_BADGE|BD_COLS|BD_WORK|bdWho) = [^;]*;", JS)) \
    + "".join(js_fn(n) for n in ("stStages", "stProg", "bdWork", "bdCard", "bdDialog")) + """
const c = (o) => ({ id: 6, title: "TITLE", body: "B", status: "in_progress", source: "user", created_by: "Robin", claimed_by: "Robin",
  claimed_agent: "planner", subtask_id: "st_1a2b", task_status: "running", note: "st_1a2b is working on it", ...o });
const free = { subtask_id: "", task_status: "", note: "" }, out = { run: bdCard(c()), plain: bdCard(c(free)),
  todo: bdCard(c({ ...free, status: "todo", created_by: "Kim" })), view: bdDialog(c()),
  failed: bdDialog(c({ status: "todo", task_status: "failed", note: "st_1a2b failed: no tests" })) };
bdEdit = 6; out.edit = bdDialog(c()); console.log(JSON.stringify(out));"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20, env={**os.environ})
    if r.returncode:
        gaps.add("bdCard / bdDialog do not run on sample cards: " + next((x for x in r.stderr.splitlines() if "Error" in x), "?"))
    else:
        out = json.loads(r.stdout)
        if 'class="st-prog"' not in out["run"] or "Building" not in out["run"] or "st_1a2b" in out["run"]:
            gaps.add("a card with a running sub-task needs the progress bar and a state word, and no st_ id")
        if "st-prog" in out["plain"] or "Held by Robin · planner" not in out["plain"]:
            gaps.add("a held card without a sub-task shows Held by, and no progress bar")
        if "bd-who" in out["todo"] or "Kim" in out["todo"]:
            gaps.add("a card nobody holds has no name line")
        for k in ("view", "edit"):
            if out[k].count("TITLE") != 1 or out[k].count("st_1a2b") > 1:
                gaps.add(f"the dialog ({k}) must say the title once and the sub-task id at most once")
        if "Robin · planner holds it · a sub-agent is building it now" not in out["view"]:
            gaps.add("the dialog's status line must say in words who holds the card and what the sub-agent does")
        if '<label for="bd-m-move">Move to</label>' not in out["view"] or ">Edit</button>" not in out["view"] \
                or ">Delete</button>" not in out["view"]:
            gaps.add("the dialog needs a visible Move to label, and Edit and Delete as words")
        if "Sub-agent task failed: no tests" not in out["failed"]:
            gaps.add("the dialog must keep the reason a sub-task failed")
except FileNotFoundError:
    pass   # no node: the other checks still run
if 'data-card="${c.id}"' not in card or '$(`bd-c-${id}`) || $("bd-fold")' not in js_fn("boardClose"):
    gaps.add("closing the dialog must put focus back on the card, or on the folded Dropped rail")
check("a Board card shows its sub-agent's progress; the dialog says each thing once", gaps, "bdCard, bdWork, bdDialog")

gaps = set()
cols = js_fn("bdCols")
if "#bd-cols.folded { grid-template-columns: repeat(3, minmax(0, 1fr)) 44px; }" not in HTML \
        or 'classList.toggle("folded", !bdShowDropped)' not in cols or 'class="bd-rail"' not in cols:
    gaps.add("a folded Dropped column must be a 44px rail, not a quarter of the board")
if 'aria-expanded="false"' not in cols or 'aria-expanded="true"' not in cols:
    gaps.add("the rail and the Hide button must say whether Dropped is open (aria-expanded)")
if not re.search(r"\.bd-list \{[^}]*overflow-y: auto", HTML) or "e.scrollTop = tops[i]" not in cols:
    gaps.add("each column must scroll on its own (.bd-list) and keep its place over a refresh")
if ".team-board[hidden] { display: none; }" not in HTML or "Nothing here" in cols + js_fn("boardRender"):
    gaps.add("an empty board must hide #bd-cols and show no Nothing here boxes")
if '$("bd-head").hidden = !agents.length' not in js_fn("boardRender") or HTML.count('id="bd-empty"') != 1:
    gaps.add("a workspace without agents shows one empty state and no empty picker")
if "slideMoved(" not in js_fn("boardRender") or "#tab-board, #bd-modal, #ws-list-view) *" not in HTML:
    gaps.add("a card slides to its new column, and all Board motion stops under prefers-reduced-motion")
check("Board layout: Dropped rail, columns that scroll, one empty state", gaps, "bdCols, boardRender, .bd-rail, .bd-list")
# Luật một-người-ghi ở SERVER (_WRITERS). Khoá cũ của trình duyệt đóng WS terminal giữa lượt người
# dùng đang gõ khi thấy signal/run, và khoá tới khi bấm 🔄 — chỉ chạy khi card đang hiện trên màn hình.
gaps = set()
card = JS[JS.index("function agentCard("):JS.index("function quickBtns(")]
if re.search(r"termLock|data-lock|\.ws\.close\(", card) or "termLock" in JS:
    gaps.add("agentCard still closes the terminal websocket or keeps a termLock")
if 'e.code === 4409' not in JS or "connectTerm(t)" not in JS[JS.index("e.code === 4409"):][:400]:
    gaps.add("startTerm must wait on the server's 4409 (busy) and reconnect by itself")
if "s.term_queue" not in card or "waiting" not in card:
    gaps.add("the card must show how many messages wait for the open terminal")
check("the terminal is never killed by the browser for a signal or a run", gaps,
      "the single-writer rule lives on the server")

# Đội chạy cố định Claude Opus 5.6 (team.TEAM_MODEL): picker model theo vai mà còn là người dùng
# chọn Gemini, server lặng lẽ bỏ qua, và /api/team/models đã không còn.
gaps = set()
for needle in ("team-models", "teamModel", "TEAM_ROLES", "TEAM.models", "/api/team/models", "Models per role"):
    if needle in JS or needle in HTML:
        gaps.add(f"{needle} is still in the dashboard")
if 'id="trs-models"' not in HTML or "TEAM.learned_effort" not in JS or "s.effort_line" not in JS:
    gaps.add("the Team tab must show the fixed model with the learned start, and each card its effort")
check("the dashboard knows the 5.6 models and lists builder models with commas",
      {x for x in ('name: "Sonnet 5.6"', 'name: "Opus 5.6"', 'join(", ")') if x not in JS}, "app.js model table")
check("the Team tab has no per-role model pickers", gaps,
      "sub-agents always run Claude Opus 5.6; only effort varies")

# Model 5.5 đã bỏ khỏi picker; agent cũ còn lưu id đó vẫn hiện "Opus 5.5" và dialog không đổi model của nó.
tabs = JS[JS.find("const MODEL_TABS"):JS.find("const AGY_FALLBACK")]
check("the picker lists the 5.6 models only; old 5.5 ids keep a readable label",
      {x for x in ('id: "claude-opus-5-6"', 'id: "claude-sonnet-5-6"') if x not in tabs}
      | {x for x in ('id: "claude-opus-5-5"', 'id: "claude-sonnet-5-5"') if x in tabs}
      | {x for x in ('"claude-opus-5-5": "Opus 5.5"', '"claude-sonnet-5-5": "Sonnet 5.5"', "LEGACY_MODELS[cur]")
         if x not in JS}, "MODEL_TABS, LEGACY_MODELS")

# Nút thu sidebar: rail hẹp (<900px) và rail người dùng chọn là MỘT bộ rule — chép riêng một khối
# cho class thu gọn thì sửa một bên là hai bên lệch nhau.
gaps = set()
if 'id="sb-toggle"' not in HTML or "aria-expanded" not in HTML[HTML.find('id="sb-toggle"'):][:300]:
    gaps.add("#sb-toggle button with aria-expanded is missing from the sidebar")
if 'localStorage.setItem("orch-sb-collapsed"' not in JS or 'getItem("orch-sb-collapsed")' not in HTML:
    gaps.add("the collapsed state must be saved under orch-sb-collapsed and applied before first paint")
if HTML.count(".sb-new span, .sb-search .kbd") != 1 or "sb-collapsed .sidebar" not in HTML:
    gaps.add("the rail label-hiding rule must exist once and cover the collapsed class")
check("the sidebar collapses to the shared icon rail and remembers it", gaps,
      "one toggle, one set of rail rules, one localStorage key")

# Mở workspace thứ ba từng thay luôn tab hiện hành — iframe bị bỏ, terminal của agent đang chạy chết theo.
gaps = set()
def fn(name):
    m = re.search(r"\nfunction " + name + r"\(.*?\n}\n", JS, re.S)
    return m.group(0) if m else ""
if "const runningIn = (wsId)" not in JS or "const nRun = runningIn(w.id)" not in JS:
    gaps.add("one runningIn(wsId) helper must count running agents, and wsCardHtml must use it")
if "OPEN[ACTIVE] = id" in fn("selectWorkspace") or "runningIn(" not in fn("selectWorkspace") \
        or "busyOpen(" not in fn("selectWorkspace"):
    gaps.add("selectWorkspace must replace only an idle pane and show the busy dialog when both are busy")
if "toggleSplit" in JS + HTML or 'id="split-btn"' in HTML or "SPLIT" in JS:
    gaps.add("split view is gone: no toggleSplit, split button or SPLIT state may come back")
if 'id="busy-modal" class="modal-overlay"' not in HTML or 'id="busy-ok"' not in HTML \
        or 'busyClose()' not in HTML[HTML.find('id="busy-modal"'):][:200] \
        or '!$("busy-modal").hidden) busyClose()' not in JS:
    gaps.add("#busy-modal must use the modal-overlay pattern and close with OK, Escape and an overlay click")
if fn("busyOpen").count("esc(wsName(") < 2:
    gaps.add("busyOpen must HTML-escape every workspace name")
check("opening a workspace never closes one with a running agent", gaps,
      "only an idle pane may be replaced; both busy = nothing changes and a dialog says why")

# Team tab: pipeline trước, workflow sau; hàng trên không lặp số đếm của cột; không có đoạn giải thích.
gaps = set()
tab = HTML[HTML.index('<div id="tab-team"'):HTML.index('<div id="tab-board"')]
if not 0 < tab.find('id="team-board"') < tab.find('id="team-wf"'):
    gaps.add("the sub-agent pipeline (#team-board) must come before the Workflows section")
if 'class="team-lead"' in tab or "in its own git worktree" in tab:
    gaps.add("the always-visible explanation paragraph is back")
for n in ("st.building", "st.verifying", "st.passed_24h", "st.failed_24h", "team-stat "):
    if n in fn("teamRender"):
        gaps.add(f"the top row repeats a column count ({n})")
if "sent_back_24h" not in fn("teamRender"):
    gaps.add("the top row must keep the sent-back-to-fix figure")
if "<article" not in fn("wfDefCard") or "<details><summary>" not in fn("wfDefCard").split("<article", 1)[-1]:
    gaps.add("a workflow definition must be one line that opens to its roles")
if "|| wfEmpty()" not in fn("teamRender"):
    gaps.add('"No … runs" may show only when no run is listed')
check("the Team tab starts with the pipeline and says each count once", gaps,
      "pipeline first, workflows below, no count pills, no explanation paragraph")

# Chưa giao việc nào: một trạng thái trống, không phải bốn cột rỗng.
gaps = set()
empty = tab[tab.find('id="team-empty"'):tab.find('id="team-pipe"')] if 'id="team-empty"' in tab else ""
if "when a director delegates work" not in empty or "<button" in empty:
    gaps.add("#team-empty is one sentence about directors, with no button")
if '$("team-head").hidden = $("team-pipe").hidden = !st.total' not in fn("teamRender") \
        or '$("team-empty").hidden = !!st.total' not in fn("teamRender"):
    gaps.add("teamRender must swap the top row and the pipeline for #team-empty when nothing was ever delegated")
if re.search(r"\.team-empty \{[^}]*display:", HTML):
    gaps.add(".team-empty may set display only under :not([hidden]), or it shows above a full pipeline")
if '$("team-main").hidden = ' not in fn("teamRender"):
    gaps.add("the lower half must hide when it has nothing to show")
check("an empty workspace shows one empty state on the Team tab", gaps, "one short text, no button")

# Mặt card chỉ có thứ để lướt; phần còn lại ở drawer. Chạy stCard thật bằng node trên vài việc mẫu.
gaps = set()
card = fn("stCard")
if "teamDetails(" not in card or "<details" in card:
    gaps.add("Details must open the drawer (teamDetails), not grow the card")
js = """const esc = (s) => String(s ?? ""), modelLabel = (m) => m, badge = (t) => t, EV_ICON = {}, ST_BADGE = {};
const fmtAge = () => "41 m", secsSince = () => 1;
""" + "\n".join(re.findall(r"\nconst (?:ST_ACTIVE|ST_STAGES|stAttempt|stBtn|stCanDiff|stWas|stLines) = [^;]*;", JS)) \
    + fn("stStages") + fn("stProg") + fn("stModel") + card + fn("diffHtml") + """
const s = (o) => ({ id: "st_1", kind: "subagent", playbook: "feature", title: "T", brief: "B", done_when: "D", attempts: 1, max_attempts: 3,
  model: "Opus", effort_line: "effort: medium → high (stepped up 1 level after a verifier FAIL)", branch: "orch/st_1", worktree: "/w/st_1",
  created_at: "x", ended_at: "x", verdict: { verdict: "PASS", sha: "abcdef123456" }, ...o });
const text = (h) => h.replace(/<[^>]*>/g, "|");
console.log(JSON.stringify({ all: ["passed", "failed", "verifying", "running", "cancelled"].map((x) => stCard(s({ status: x }), 0)).join(""),
  queued: stCard(s({ status: "queued", attempts: 0, branch: "", verdict: {} }), 0), plain: text(stCard(s({ status: "passed", model: "", effort_line: "effort: high" }), 0)),
  merged: stCard(s({ status: "passed", cleaned: 1 }), 0), diff: diffHtml("@@ -1 +1 @@\\n-a\\n+b\\n") }));"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20, env={**os.environ})
    if r.returncode:
        gaps.add("stCard does not run on sample tasks: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    else:
        out = json.loads(r.stdout)
        for bad in ("orch/st_", "Director notified", "Verified at", "abcdef1", "stepped up"):
            if bad in out["all"]:
                gaps.add(f"a card face still shows {bad!r}")
        if ">Opus · medium → high<" not in out["all"] or "Attempt 2 of 3 · " not in out["all"]:
            gaps.add("a card needs its model line and its attempt line")
        if ">Queued<" not in out["queued"] or 'class="now"' in out["queued"] or 'class="done"' in out["queued"]:
            gaps.add('a task that has not started must say "Queued" with no lit progress part')
        if "|high|" not in out["plain"]:
            gaps.add("an old task without a model must show the plain effort")
        if '<span class="st-state">merged</span>' not in out["merged"]:
            gaps.add('a merged task must say "merged" in its foot')
        if "\n" in out["diff"] or out["diff"].count("<span") != 3:
            gaps.add("diffHtml must give one block per line and no newline between them (a blank line in a <pre>)")
except FileNotFoundError:
    pass   # no node: the structural checks still run
check("a sub-task card face is short: no branch, commit or director line", gaps, "stCard, stModel, stStages, diffHtml")

gaps = set()
dr = fn("drRender")
for need in ('s.branch', '"Verified commit"', 's.session_name', 's.worktree', '"Builder run"', '"Verifier run"', '"Diff"', '"Copy merge"',
             '"Discard"', 'sec("Brief"', 'sec("Done means"', "Verifier result", '"Builder\'s report"'):
    if need not in dr:
        gaps.add(f"the details drawer must show {need}")
if '(drSt || teamVisible())) closeDrawer()' not in JS or ".st-details`" not in fn("closeDrawer"):
    gaps.add("Escape must close the drawer and focus must return to the card's Details button")
if '"d" ? drSt' not in JS:
    gaps.add("drawer buttons must act on the task it shows, never on a list position that a refresh can shift")
if "prefers-reduced-motion" not in fn("slideMoved") or "slideMoved(" not in fn("teamBoardMove") \
        or "::view-transition-group(*)" not in HTML:
    gaps.add("the column move must stay off under prefers-reduced-motion")
check("a card's Details open in the right-hand drawer", gaps, "teamDetails, drRender, closeDrawer")

# Director cần git: spawn trả needs_git → dialog phải hiện nút Set up git here, gọi /api/git/setup
# rồi thử spawn lại đúng một lần. Mất một mảnh là người dùng kẹt ở lỗi không có lối ra.
gaps = set()
if 'id="sp-git"' not in HTML or 'onclick="spGitSetup()">Set up git here</button>' not in HTML \
        or "Nothing is uploaded." not in HTML:
    gaps.add("index.html needs #sp-git with the Set up git here button and its explanation line")
if "if (j.needs_git)" not in spawn or '$("sp-git").hidden = false' not in spawn:
    gaps.add("spawnAgent must show #sp-git when the server answers needs_git")
setup = JS[JS.find("async function spGitSetup()"):JS.find("window.spawnAgent = spawnAgent")]
if '"/api/git/setup"' not in setup or setup.count("await spawnAgent()") != 1:
    gaps.add("spGitSetup must call /api/git/setup and then retry spawnAgent once")
check("a director without git gets a Set up git here button that retries the spawn", gaps,
      "the dialog must offer git setup and retry instead of a dead end")

# Team tab: the Workflows section exists only when there are runs, Stop only on a running one, and
# the cancel goes to the run endpoint. A step's report is a <details> inside the card's data-st, so
# keepOpen keeps it open across refreshes.
gaps = set()
if 'id="team-wf" class="team-wf"' not in HTML or 'id="team-wf-runs"' not in HTML:
    gaps.add("index.html needs #team-wf (hidden by default) with #team-wf-runs below the board")
if '$("team-wf").hidden = !wf.length && !defs.length' not in fn("teamRender") \
        or 'keepOpen($("team-wf-runs")' not in fn("teamRender") \
        or 'keepOpen($("team-wf-defs")' not in fn("teamRender"):
    gaps.add("teamRender must hide #team-wf without runs or definitions and render both through keepOpen")
if 'r.status === "running" ?' not in fn("wfCard") or "teamWfStop(" not in fn("wfCard") \
        or 'data-st="${esc(r.id)}"' not in fn("wfCard") or "<details>" not in fn("wfCard"):
    gaps.add("wfCard needs data-st, a details per step report and a Stop button only for a running run")
if 'id="wf-filter"' not in HTML or "wf_status" not in fn("teamUrl") or "teamWfRun(" not in fn("wfCard") \
        or "session_id" not in fn("wfCard") or "wfEmpty(" not in fn("teamRender"):
    gaps.add("the run cards need the #wf-filter select (sent as wf_status), a Run button per started step and the empty line")
if not re.search(r'<details class="wf-job">.*?\$\{esc\(r\.job\)\}.*?</details>', fn("wfCard")) \
        or re.search(r'</details>[^`]*\$\{esc\(r\.job\)\}', fn("wfCard")) \
        or "-webkit-line-clamp: 2" not in HTML:
    gaps.add("wfCard must fold the run's job in a details (two-line summary); never print it in full outside one")
# Saved workflows are read-only and untrusted text: every agent-written field goes through esc, the
# playbook loads on first open into a cache that survives the rebuild, and no run/edit/delete control.
d = fn("wfDefCard")
if 'id="team-wf-defs"' not in HTML or "data-st=" not in d or "<details" not in d or "button" in d \
        or "only the basics" not in d or "wfPlaybook" not in d or "WF_PB" not in d:
    gaps.add("wfDefCard needs #team-wf-defs, data-st, a playbook details, the only-the-basics wording and no buttons")
if not re.search(r"<details><summary>Tools \(\$\{p\.tools\.length\}\)</summary><div class=\"chips\">\$\{p\.tools\.map", d):
    gaps.add("wfDefCard must keep the tool chips inside a closed Tools details")
for field in ("p.role", "p.job", "t)", "d.name", "d.purpose", "d.director_name"):
    if f"esc({field}" not in d and f"esc({field[:-1]})" not in d:
        gaps.add(f"wfDefCard must escape {field}")
pb = JS[JS.find("async function wfPlaybook("):JS.find("window.wfPlaybook")]
if "textContent" not in pb or "innerHTML" in pb or "if (!el.open || WF_PB" in pb:
    gaps.add("wfPlaybook must put the playbook in with textContent")
if "confirm(" not in fn("teamWfStop") or "/api/workflows/runs/" not in fn("teamWfStop"):
    gaps.add("teamWfStop must confirm and POST /api/workflows/runs/<id>/cancel")
check("the Team tab shows workflow runs with a confirmed Stop", gaps,
      "runs hidden when none, steps in order, a report opens, Stop only while running")

# Update playbook: headings come from the agent's own SKILL (untrusted) and the action must not
# exist for team sessions, whose playbooks are generated.
gaps = set()
if 'id="pb-modal" class="modal-overlay"' not in HTML or 'id="pb-tpl"' not in HTML \
        or '!$("pb-modal").hidden) pbClose()' not in JS:
    gaps.add("#pb-modal must use the modal-overlay pattern with a template select and close on Escape")
if not re.search(r"\$\{s\.team \? \"\" : `[^`]*pbOpen\([^`]*Update playbook[^`]*`\}", JS):
    gaps.add("the inspector's Update playbook button must be hidden for team sessions")
pv = JS[JS.find("async function pbPreview("):JS.find("async function pbApply(")]
ap = JS[JS.find("async function pbApply("):JS.find("function pbClose(")]
if ".map(esc)" not in pv or "/playbook/update" not in pv \
        or "Already up to date" not in pv or "SKILL.md.bak" not in pv:
    gaps.add("pbPreview must escape every heading, say when nothing changes and name the .bak")
if "apply: true" not in ap or "toast(" not in ap:
    gaps.add("pbApply must POST apply and confirm with a toast")
check("Update playbook previews, escapes headings and skips team sessions", gaps,
      "preview first, esc on every heading, no button on sub-agents/verifiers")

# Signal map: sits between the window list and the inspector, opens the bigger view, a dot goes to focusNode.
gaps = set()
side = HTML[HTML.find('id="win-list"'):HTML.find('id="inspector"')]
if 'id="sig-map"' not in side or 'onclick="smOpen()"' not in side or "aria-label=" not in side:
    gaps.add("#sig-map must be a button with an aria-label between #win-list and #inspector, opening smOpen()")
if 'id="sm-modal" class="modal-overlay"' not in HTML or '!$("sm-modal").hidden) smClose()' not in JS:
    gaps.add("#sm-modal must use the modal-overlay pattern and close on Escape")
ev = JS[JS.find("function smModalEvent("):JS.find("window.smOpen")]
if 'focusNode("s:" + t.dataset.sid)' not in ev or "smClose(false)" not in ev:
    gaps.add("a dot or name in the bigger view closes it and calls focusNode")
if "renderSigMap();" not in JS[JS.find("function renderCanvas("):JS.find("function cvInit(")]:
    gaps.add("renderCanvas must update the map on every refresh")
if "if (smKey[id] !== html)" not in JS or "prefers-reduced-motion: reduce) {\n    .sm-e.run" not in HTML:
    gaps.add("the map must skip unchanged redraws (animation would restart) and stop moving under reduced motion")
dlg = HTML[HTML.find('id="sm-modal"'):][:800]
if "sm-list" in HTML + JS or "SIG_WORDS" in JS or "<ol" in dlg:
    gaps.add("the dialog shows the graph only: the recent-messages list lives in the Activity tab")
if "insp-msg" in HTML + JS or "inspSend" in HTML + JS:
    gaps.add("the inspector has no message box: the user types into the terminal")
check("signal map opens the bigger view, dots go to focusNode", gaps,
      "map button between list and inspector, dialog in the modal pattern, no restart on refresh")

# Cột phải thu thành rail: nút có aria-expanded, nhớ qua reload, đặt trước paint, không đụng nút Windows ≤1000px.
gaps = set()
if 'id="side-toggle"' not in HTML or "aria-expanded" not in HTML[HTML.find('id="side-toggle"'):][:300]:
    gaps.add("#side-toggle button with aria-expanded is missing")
if 'localStorage.setItem("orch-side-collapsed"' not in JS or 'getItem("orch-side-collapsed")' not in HTML:
    gaps.add("the collapsed column must be saved under orch-side-collapsed and applied before first paint")
narrow = HTML[HTML.find("#ag-side-btn { display: inline-flex"):][:200]
if "#side-toggle { display: none; }" not in narrow or "@media (min-width: 1001px) {\n    .side-collapsed .ag-side" not in HTML:
    gaps.add("at 1000px and below the Windows button is the only column control and the rail rules do not apply")
if "side-collapsed" in JS[JS.find("function focusNode("):JS.find("window.focusNode")]:
    gaps.add("selecting an agent must not expand the collapsed column")
check("the right column collapses to a status-dot rail and remembers it", gaps,
      "one toggle per width, state in localStorage, rail keeps a dot per agent")

# Tab Agents gọn: bản đồ signal gập sẵn, đội là hàng hai dòng, chữ hướng dẫn một dòng, inspector còn hai tab.
gaps = set()
if 'id="sm-toggle"' not in side or "aria-expanded=" not in side or 'onclick="smToggle()"' not in side:
    gaps.add("#sm-toggle must be a button with aria-expanded above the map")
if 'localStorage.setItem("orch-map-open"' not in JS or 'getItem("orch-map-open") === "1"' not in HTML:
    gaps.add("the open map must be saved under orch-map-open, applied before first paint, and closed by default")
if not re.search(r"\n  \.sm-fold \{[^}]*0fr[^}]*visibility: hidden", HTML) or ".map-open .sm-fold {" not in HTML:
    gaps.add("the folded map must take no height and be out of the Tab order")
if "sm-cap" in HTML + JS or "waiting for you" in fn("renderSigMap"):
    gaps.add("no caption under the map: the amber strip and the window list already say who waits")
check("the signal map folds into one row and remembers it", gaps, "the inspector loses 130px again")

gaps = set()
js = """const esc = (s) => String(s ?? ""), badge = (t) => t, ST_BADGE = {}, fmtAge = () => "41 m", secsSince = () => 1;
""" + "\n".join(re.findall(r"\nconst (?:ST_ACTIVE|ST_STAGES) = [^;]*;", JS)) + fn("stStages") + fn("stProg") + fn("inspTeamRow") + """
const s = (status) => inspTeamRow({ id: "st_1", title: "TITLE", brief: "B", status, attempts: 1, max_attempts: 3, created_at: "x", ended_at: "x" }, 0);
console.log(JSON.stringify([s("running"), s("passed")]));"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20)
    if r.returncode:
        gaps.add("inspTeamRow does not run on sample tasks: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    else:
        live, done = json.loads(r.stdout)
        if "teamDetails(0, 'i')" not in live or "st-details" not in live or live.count("<button") != 1:
            gaps.add("a row is one button that opens the details drawer (st-details: focus returns to it)")
        if ">TITLE<" not in live or "running" not in live or "st-prog" not in live or ">41 m<" not in live or "41 m ago" not in done:
            gaps.add("a row shows title, state, progress and age")
        if "Cancel" in live or "Attempt" in live:
            gaps.add("Cancel and the attempt count belong in the drawer")
except FileNotFoundError:
    pass   # no node: the structural checks still run
if "inspTeamRow" not in fn("inspTeamHtml") or "stCard(" in fn("inspTeamHtml"):
    gaps.add("the inspector must list rows, not the Team tab's cards")
if 'drSc === "i" && stBtn("danger", "teamCancel(0, \'d\')"' not in fn("drRender"):
    gaps.add("the drawer opened from the inspector must offer Cancel")
if "switchTab('team')" not in fn("inspTeamSec"):
    gaps.add("the section needs its Open Team tab link")
check("the inspector lists a director's team as compact rows", gaps, "the Team tab's cards are back in a 270px column")

gaps = set()
insp = fn("renderInspector")
if "History tab" in HTML + JS:
    gaps.add('there is no History tab, it is called "Activity"')
if '<details class="insp-help"' not in fn("pairBudget") or 'class="hint"' in fn("pairBudget"):
    gaps.add("the Signal budget help is one summary line with the rest inside a <details>")
danger = insp[insp.find("Danger zone"):]
hint = re.search(r'<div class="hint">([^<]*)</div>', danger)
if not hint or len(" ".join(hint.group(1).split())) > 50:
    gaps.add("the Danger zone hint must fit one line")
if "if(confirm('" not in danger or "cannot delete it" not in danger:
    gaps.add("Unregister must confirm and say there that the transcript stays")
check("the inspector's help is one line, the rest on demand", gaps, "paragraphs crowd a 290px column")

gaps = set()
if 'INSP_TABS = ["overview", "settings"]' not in JS or "insp-tab-work" in HTML:
    gaps.add("the inspector has two tabs: Overview and Settings")
over = insp[insp.find("overview: () =>"):insp.find("settings: () =>")]
for call, label in (("openSessionRun(", "Latest run"), ("viewCompact(", "Context summary"), ("pbOpen(", "Update playbook")):
    if not re.search(re.escape(call) + r"[^`]*?>\$\{ic\([^)]*\)\} " + label + "</button>", over):
        gaps.add(f"Overview needs the {label} button")
if ".insp-acts button:last-child:nth-child(odd) { grid-column: 1 / -1; }" not in HTML:
    gaps.add("with three buttons the last one fills its row, or the grid has a hole")
check("the inspector's Overview holds the run, context and playbook buttons", gaps, "an action from the old Work tab is gone")

gaps = set()
if '"swap"' in insp or 'classList.add("swap")' not in fn("inspTab"):
    gaps.add("only a tab click may animate the inspector, never a data refresh")
if "if (html !== worldHtml)" not in fn("renderCanvas"):
    gaps.add("a refresh that changes nothing must leave the cards alone (their pulsing dots restart)")
if ":is(#tab-team, #tab-agents, .drawer" not in HTML:
    gaps.add("all motion in the Agents tab must stop under prefers-reduced-motion")
if not re.search(r"#tab-agents :is\(button, \.agent-card\)[^{]*\{ transition: none; \}", HTML):
    gaps.add("buttons in the tab must not fade: a refresh rebuilds the one under the pointer and replays the fade")
check("the Agents tab does not animate on hover, on refresh or under reduced motion", gaps, "the inspector flickers every few seconds")

# The picker's list is written into the card by hand, so the "unchanged cards stay" skip must not keep it.
gaps = set()
if not re.search(r'\nasync function fillTermSessions\((?:(?!\n}\n).)*worldHtml = "";', JS, re.S):
    gaps.add("a filled session picker must be redrawn by the next refresh")
if not re.search(r"\nasync function showCliSessions\((?:(?!\n}\n).)*renderCanvas\(", JS, re.S):
    gaps.add("a reloaded session list must reach the pickers at once")
check("a deleted CLI session leaves the card's session picker", gaps, "the picker offers a session that no longer exists")

gaps = set()
wl = fn("renderWinList")
if "s.subtasks?.active" not in wl or 'class="win-run"' not in wl or "${running} running</span>" not in wl:
    gaps.add("renderWinList must render the .win-run badge from s.subtasks.active")
if not re.search(r'aria-label="[^\n]*\$\{running \? `, \$\{running\} running`', wl):
    gaps.add("the row's aria-label must include the running text")
check("the window list badges agents with running sub-agents", gaps,
      "badge from subtasks.active, also in the row's accessible name")

check("the inspector Overview has no Session or Tools row",
      set(re.findall(r"<span>(?:Session|Tools)</span>", JS)),
      "users never set these values and cannot read them")

check("the inspector Overview has no Brain heading and keeps the model select",
      set(re.findall(r"<h4>Brain</h4>", JS))
      | ({"Model select missing"} if "<label>Model ${modelSel(s, id)}</label>" not in JS else set()),
      "the heading was removed on request; the selects stay")

# Needs you shows the server's calendar day by default; older rows sit behind a toggle that survives re-render.
gaps = set()
import subprocess
fnjs = JS[JS.index("const isToday"):JS.index("let INBOX_OLDER")]
js = fnjs + """const f = (a, b) => isToday(a, b);
console.log(JSON.stringify([f("2026-11-23T00:10:00", "2026-11-23T08:00:00"), f("2026-11-22T23:50:00", "2026-11-23T00:05:00"),
  f("2026-11-22T23:59:59", "2026-11-22T23:59:59"), f("2020-01-01T00:00:00", "")]));"""
try:
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20, env={**__import__("os").environ, "TZ": "America/Los_Angeles"}).stdout.strip()
    if out != "[true,false,true,true]":
        gaps.add(f"isToday must compare the server's date prefix (got {out!r})")
except FileNotFoundError:
    pass   # no node: the structural checks below still run
if "isToday(rowTime(r), HOME.now)" not in JS or "now: health.now" not in JS:
    gaps.add("homeInbox must filter by the server's now from /health")
if "INBOX_OLDER" not in JS.split("function renderInbox()")[1][:3000] or "toggleOlder" not in JS:
    gaps.add("renderInbox must show Show older / Hide older from INBOX_OLDER")
check("Needs you shows today by the server's clock, older rows behind a toggle", gaps,
      "a week-old failure buries today's; a browser-clock day is wrong across zones")

# Vạch chia terminal | companion: một % cho cả workspace, capture trên #world (refresh giữa lúc kéo
# thay .split), lưu lúc thả, refresh không nạp đè giá trị đang kéo, ẩn dưới 800px.
gaps = set()
rc = JS[JS.find("function renderCanvas("):JS.find("function cvInit(")]
si = JS[JS.find("function splitInit("):JS.find("function cvInit(")]
if '(comps.length ? splitHtml() : "") + agentCard(' not in rc or "if (!splitDrag) setSplit(st.split" not in rc:
    gaps.add("renderCanvas must put splitHtml() before the card (xterm keeps Tab) and not reload the split mid-drag")
sh = JS[JS.find("function splitHtml("):JS.find("function splitInit(")]
if not all(a in sh for a in ('role="separator"', 'tabindex="0"', 'aria-orientation="vertical"', "aria-valuenow", "aria-label")):
    gaps.add("the divider needs role=separator, tabindex, aria-orientation, aria-valuenow and a label")
if "world.setPointerCapture(" not in si or "cvSave({ split: splitPct })" not in si \
        or "ArrowLeft" not in si or '"Home"' not in si or '"dblclick"' not in si:
    gaps.add("splitInit must capture on #world, save on release, and handle arrows, Home and double-click")
if "--split" not in HTML or ".split { display: none; }" not in HTML[HTML.find("@media (max-width: 800px)"):]:
    gaps.add("the layout must read --split and hide the divider below 800px")
if "split" in JS[JS.find("function fitTerm("):JS.find("function destroyTerm(")]:
    gaps.add("the drag must refit through scheduleFit, not by calling fitTerm itself")
check("the terminal | side card divider drags, keys and persists one split", gaps,
      "one % on #world, pointer capture on #world, saved with cvSave, hidden when stacked")

# Desktop notifications: only a final outcome notifies, only the shell, permission only from the switch's click.
gaps = set()
nf = JS[JS.index("function notifyFor("):JS.index("function notifyBlocker(")]
js = nf + """const e = (o) => ({ type: "team", subtask: "st_1", title: "T", director: "D", kind: "subagent", final: true, ...o });
console.log(JSON.stringify([notifyFor(e({status: "passed"}), ""), notifyFor(e({status: "failed"}), "W"),
  notifyFor(e({status: "passed", kind: "handoff"}))?.title, notifyFor(e({status: "failed", kind: "handoff"}))?.title,
  ...["queued", "running", "verifying", "fixing", "cancelled"].map((s) => notifyFor(e({status: s}))),
  notifyFor(e({status: "passed", final: undefined})), notifyFor(e({status: "failed", final: undefined})),
  notifyFor({type: "signal", status: "failed", final: true}), notifyFor(null)]));"""
want = ('[{"title":"Sub-agent passed","body":"T · D","tag":"st_1"},{"title":"Sub-agent failed","body":"T · D · W",'
        '"tag":"st_1"},"Handoff verified","Handoff failed",null,null,null,null,null,null,null,null,null]')
try:
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20,
                         env={**os.environ}).stdout.strip()
    if out != want:
        gaps.add(f"notifyFor must notify on final outcomes only (got {out!r})")
except FileNotFoundError:
    pass   # no node: the structural checks below still run
toggle = JS[JS.index("async function notifyToggle("):JS.index("window.notifyToggle")]
if JS.count("requestPermission") != 1 or "requestPermission" not in toggle or 'onchange="notifyToggle(this)"' not in HTML:
    gaps.add("permission must be requested only by notifyToggle, the switch's handler")
boot = JS[JS.index("if (PANE) {\n  // class .pane"):]
pane, shell = boot.split("\n} else {\n", 1)
if "notify" in pane or "notifySync();" not in shell or "if (PANE || !SUBS[view]) return;" not in JS:
    gaps.add("only the shell may start notifications, or two panes notify twice")
check("desktop notifications: final outcomes only, shell only, permission from the switch", gaps,
      "one notification per outcome, asked for by a click")

# 23 · Skill library (Librarian page): read-only, and agent-written text is escaped. A lost piece = a control that
# changes a skill without the librarian, or an <img> in a skill body that runs in the dashboard.
gaps = set()
for need in ('id="skill-list"', 'id="skill-empty"', "Skill library", "No skills yet", '<details id="skill-gone"'):
    if need not in HTML:
        gaps.add(f"index.html needs {need}")
lib = JS[JS.index("let SKILLS = "):JS.index('window.addEventListener("resize", () => {\n  if (!kg')]
if re.search(r'api\([^)]*,\s*"(POST|PUT|DELETE|PATCH)"|method:|<button[^>]*onclick|<a |<input|<textarea|<select|<form', lib):
    gaps.add("the library view must only GET and draw no action, link or field")
if [b for b in re.findall(r"<button[^>]*", lib) if "data-ver=" not in b and "data-skill=" not in b]:
    gaps.add("the only buttons the library draws open a skill or switch its version")
page = HTML[HTML.index('id="librarian-view"'):HTML.index('<div id="ws-detail-view"')]
if re.findall(r'onclick="(\w+)', page) != ["lbrCreate", "lbrReconnect"] or len(re.findall(r"<button|<a |<input|<select|<textarea", page)) != 2:
    gaps.add("the page holds two controls of its own: Create the librarian and Reload the terminal")
know = HTML[HTML.index('<div id="tab-knowledge"'):HTML.index('<div id="tab-history"')]
if 'id="skill-list"' not in page or "skill-" in know.replace("skill-ptr", ""):
    gaps.add("the skill list lives on the Librarian page, not in the Knowledge tab")
if "Skills shared across workspaces are on the" not in know or "lbrOpen()" not in know:
    gaps.add("the Knowledge tab keeps one line pointing to the Librarian page")
enter = JS[JS.index("const PAGE_ENTER = {"):JS.index("const PAGE_LEAVE = {")]
if 'ev.type === "library") return skillLoad()' not in JS or "skillLoad()" not in enter[enter.index("librarian:"):]:
    gaps.add("the library must load with the Librarian page and on the SSE library event")
if "marked" in lib or "DOMPurify" in lib:
    gaps.add("skill text is shown as escaped plain text, never rendered as markdown/HTML")
check("skill library: read-only, loaded with the Librarian page and on the library event", gaps,
      "the view gains a control that changes the library, or never loads")

# 23b · What a skill row, the drawer and the Removed line say: the real drawing functions on invented data.
gaps = set()
js = r"""process.env.TZ = "UTC"; const els = {}, painted = {}, $ = (id) => els[id] ||= { innerHTML: "", hidden: false, contains: () => false, classList: { add() {}, remove() {} }, focus() {}, addEventListener() {} };
const document = { querySelector: () => null, activeElement: null }, homePaint = (id, html) => { painted[id] = html; }, esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
const ago = () => "9d", lbrErr = String; let drSeq = 0, drHtml = "", answer; const api = async () => answer, closeDrawer = () => {};
""" + lib + r"""
const X = "<img src=x>", u = (o) => ({ agent: "ann" + X, version: 2, action: "take", reason: "", ts: "2026-01-05T10:11:12", ...o });
const k = (o) => ({ name: "small-step", version: 3, when_to_use: "When you change code" + X, saved_at: "2026-01-02T03:04:05Z", saved_by: "librarian (workspace _library)", uses: [], ...o });
const text = (v) => `---\nname: small-step\ndescription: "When \\"it\\" breaks${X}"\n---\n\nBody of ${v}${X}\n---\nlast line\n`;
const reply = (v) => ({ text: text(v), versions: [1, 2], current: 3, source: { version: v, saved_at: "2026-01-02T03:04:05Z", saved_by: "", sources: ["decision 4" + X], rationale: "Why" + X } });
(async () => {
  const used = k({ uses: [u(), u({ agent: "bob" }), u({ agent: "cy", action: "decline", reason: "No need" + X })] });
  SKILLS = [used]; skillRender([{ name: "old-one", removed_at: "2026-01-03T00:00:00Z" }]);
  const out = { card: skillCard(used), free: skillCard(k()), other: skillCard(k({ saved_by: "archivist (workspace ws_1a2b)" })), gone: [els["skill-gone"].hidden, els["skill-gone-n"].textContent, painted["skill-gone-list"]] };
  skillRender([]); out.none = els["skill-gone"].hidden;
  skillOpen = "small-step"; answer = reply(1); await skillFetch(1); out.old = [els["dr-badge"].innerHTML, els["dr-body"].innerHTML];
  answer = reply(3); await skillFetch(0); out.now = [els["dr-badge"].innerHTML, els["dr-body"].innerHTML];
  console.log(JSON.stringify(out));
})();"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20, env={**os.environ})
    if r.returncode or not r.stdout:
        gaps.add("the library does not draw on sample data: " + next((x for x in r.stderr.splitlines() if "Error" in x), "?"))
    else:
        o = json.loads(r.stdout)
        plain = lambda h: re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", h)).replace("&quot;", '"').strip()
        if "<img" in r.stdout:
            gaps.add("agent-written text reaches the page unescaped")
        if not o["card"].startswith("<button") or 'title="2026-01-02 03:04"' not in o["card"] or "small-step v3 9d" not in plain(o["card"]):
            gaps.add("a row is a button with the name, version and relative time, the full date in the tooltip")
        if "librarian" in o["card"] or "by archivist" not in plain(o["other"]) or "workspace" in o["other"]:
            gaps.add("who saved a skill shows only when it was not the librarian, and without the workspace id")
        if "Used by 2" not in plain(o["card"]) or "Not used yet" not in plain(o["free"]):
            gaps.add("a row says how many agents took the skill (a decline is not a use)")
        old, now = plain(o["old"][1]), plain(o["now"][1])
        if any(re.search(r"^(name|description): ", x, re.M) for x in (o["old"][1], o["now"][1])) or 'When "it" breaks' not in now or "Body of 3" not in now or "last line" not in now:
            gaps.add("the drawer shows the text without its file header, and nothing else is cut")
        if not all(x in now for x in ("decision 4", "Why", "ann", "bob", "No need", "9d ago")):
            gaps.add("the drawer keeps Sources, Rationale, Taken by and Declined by, with relative dates")
        if "Version 1 of 3, not the current one" not in o["old"][0] or 'data-ver="0">Back to current' not in o["old"][0] or o["now"][0]:
            gaps.add("only an earlier version says it is not the current one and offers Back to current")
        if [re.findall(r'aria-pressed="true" data-ver="(\d)"', x[1]) for x in (o["old"], o["now"])] != [["1"], ["3"]]:
            gaps.add("the version on show must be marked, and only that one")
        if o["gone"][:2] != [False, "Removed (1)"] or "old-one" not in o["gone"][2] or 'title="2026-01-03 00:00"' not in o["gone"][2] or "<button" in o["gone"][2] or o["none"] is not True:
            gaps.add("Removed (n) lists names and dates with no button, and hides when nothing is removed")
except FileNotFoundError:
    pass   # no node: the structural checks still run
if '"Escape" && skillOpen) closeDrawer()' not in JS or "skillRow(sk)?.focus()" not in js_fn("closeDrawer") or "skillOpen) closeDrawer()" not in JS[JS.index("const PAGE_LEAVE = {"):JS.index("function pageLeave(")]:
    gaps.add("the drawer closes on Escape and when the page is left, and focus returns to the row")
if ".skill-row::after" not in HTML:
    gaps.add("a row needs the arrow that says it opens")
check("skill rows, the details drawer and the Removed line say what they should", gaps, "skillCard, skillBody, skillFetch, skillRender")

# 23c · The page fills the window: the list scrolls inside itself, the terminal never leaves the view.
gaps = set()
if not re.search(r"#librarian-view \.page-wrap \{[^}]*height: 100%", HTML) or not re.search(r"\.lbr-cols \{[^}]*min-height: 0", HTML) \
        or not re.search(r"\.skill-list \{[^}]*overflow-y: auto", HTML):
    gaps.add("the page must fit the window and only the list scroll")
if page.count("<p") != 2 or 'id="lbr-sum"' not in page or '$("lbr-sum").hidden = !r.exists' not in JS:
    gaps.add("one explanation, shown only when there is a librarian to talk to (the other <p> is inside Removed)")
if ".drawer, #librarian-view, #tab-board" not in HTML:
    gaps.add("motion on this page stops under prefers-reduced-motion")
check("the Librarian page fits the window and explains itself once", gaps, ".lbr-cols, .skill-list, #lbr-sum")

# 24 · Librarian: a page in the sidebar and the palette, its terminal mounted in the shell (it is in no
# workspace a pane could open), and the dialog asked only by the top window. In a pane it would show
# once per open workspace, and twice over the same Create button.
gaps = set()
for need in ('id="lbr-btn" class="sb-item" data-view="librarian"', 'id="librarian-view" class="page"',
             'id="lbr-term" class="term-slot"', "Create the librarian", "Create your librarian?",
             "Don't show this again", "The librarian turns what your agents learned into skills",
             "It changes nothing without asking you."):
    if need not in HTML:
        gaps.add(f"index.html needs {need}")
side = HTML[HTML.index('id="tools-btn"'):HTML.index('id="ws-tabs"')]
if 'id="lbr-btn"' not in side:
    gaps.add("the Librarian entry sits between Settings and the workspace list")
if 'A("Librarian", "book", "", () => openPage("librarian"))' not in JS:
    gaps.add("the command palette needs a Librarian action")
if "lbrPrompt();" not in shell or "lbrPrompt" in pane:
    gaps.add("only the top window (never a ?pane=1 iframe) asks to create the librarian")
prompt = JS[JS.index("async function lbrPrompt("):JS.index("async function lbrStoreOff(")]
if "r.exists || !r.prompt" not in prompt or '.modal-overlay:not([hidden])' not in prompt:
    gaps.add("the dialog shows only with no librarian, the prompt on, and no other modal open")
if '!$("lbr-modal").hidden) lbrNotNow()' not in JS or 'onkeydown="lbrTrap(event)"' not in HTML:
    gaps.add("the dialog closes on Escape (= Not now) and keeps Tab inside")
if 'api("/api/librarian/prompt", "POST", { show: false })' not in JS:
    gaps.add("Don't show this again is stored on the server, per computer")
if "startTerm(t)" not in JS[JS.index("async function lbrLoad("):JS.index("function lbrReconnect(")]:
    gaps.add("the Librarian page mounts the agent card's terminal component")
check("librarian: page, palette, terminal, dialog in the top window only", gaps,
      "the librarian cannot be made or talked to, or the dialog shows in every pane")

# 25 · Leave-site prompt: only when a terminal is connected or a dialog holds typed text, asked once by the
# top window for itself and its panes (a pane asking would also prompt when the shell re-points its iframe).
gaps = set()
unl = JS[JS.index("window.unsaved = "):JS.index("function perfPageStats(")]
if JS.count('addEventListener("beforeunload"') != 1 or 'if (window === top) window.addEventListener("beforeunload"' not in unl:
    gaps.add("exactly one beforeunload listener, registered by the top window only")
if "readyState === 1" not in unl or ".modal-overlay:not([hidden])" not in unl or "[data-typed]" not in unl:
    gaps.add("unsaved() must check open terminal sockets and typed text in an open modal")
if "if (!allWins().some(" not in unl or unl.index("return;") > unl.index("e.preventDefault()") \
        or "e.returnValue = true" not in unl:
    gaps.add("the handler must return early when nothing would be lost, then preventDefault + returnValue")
check("closing the tab asks only when a terminal or typed text would be lost", gaps,
      "the prompt shows always, never, or once per pane")

# The "older playbook" mark: a sibling of the row button that opens the Update playbook preview.
gaps = set()
wl = fn("renderWinList")
if "!s.playbook_outdated" not in wl:
    gaps.add("renderWinList must show the mark only when s.playbook_outdated")
if not re.search(r'''<button class="icon-btn on win-up"[\s\S]*?onclick="pbOpen\('\$\{esc\(s\.id\)\}', this\.dataset\.name\)"''', wl):
    gaps.add("the mark is its own button and calls pbOpen")
if "${row}${side}${up}</div>" not in wl:
    gaps.add("the mark and companions sit after the row button, never nested in it")
if 'title="${tip}" aria-label="${tip}"' not in wl or "older than its template. Click to review the update." not in wl:
    gaps.add("the mark needs the tooltip and aria-label text")
if "refreshAll()" not in JS[JS.index("async function pbApply("):JS.index("function pbClose(")]:
    gaps.add("applying the update must refresh the list so the mark goes away")
if ".side-collapsed .icon-btn.win-up" not in HTML:
    gaps.add("the mark needs its collapsed-rail position")
check("the window list marks agents whose playbook is outdated", gaps,
      "playbook_outdated -> mark -> Update playbook preview")

# One agent = one line: an open editor is an icon button beside the agent's row, not a row.
gaps = set()
wl = fn("renderWinList")
if 'class="icon-btn win-comp" data-nid="${esc(c.nid)}"' not in wl or "onclick=\"focusNode('${esc(c.nid)}')\"" not in wl:
    gaps.add("each open companion is an icon button with data-nid that goes through focusNode")
if 'aria-label="${c.kind} of ${esc(s.name)}"' not in wl or 'title="${c.kind} of ${esc(s.name)}' not in wl:
    gaps.add("the companion button needs a title and aria-label naming the agent")
if 'querySelectorAll(".win-row, .win-comp")' not in fn("markSelection"):
    gaps.add("markSelection must mark the selected companion button")
if re.search(r'name: "(editor|folder)"|win-row\.ed|class="win-row\$', JS + HTML):
    gaps.add("editor/folder must not render as rows of their own")
if not re.search(r"\.side-collapsed \.ag-side :is\([^)]*\.win-comp", HTML):
    gaps.add("the collapsed rail hides the companion buttons")
check("the window list keeps one line per agent, the editor as an icon", gaps,
      "companions are .win-comp buttons inside the agent's .win-item")

# Home for people who do not code: run the real drawing functions on invented data and read what they show.
def js_const(name):
    m = re.search(r"\nconst " + name + r" = .*?;\n(?=[a-z/\n])", JS, re.S)
    return m.group(0) if m else ""


js = """const esc = (s) => String(s ?? ""), ic = (n) => `<i ${n}>`, badge = (t) => `<b>${t}</b>`, ago = () => "1m", els = {}, painted = {};
const $ = (id) => els[id] ||= { innerHTML: "", hidden: false }, homePaint = (id, html) => { painted[id] = html; };
const document = { addEventListener() {} }, OPEN = [], INBOX_OPEN = new Set(); let CURGROUP = "", GROUPS, WORKSPACES, HOME;
const GREEN = { id: "grp_default", name: "Green" }, BLUE = { id: "g2", name: "Blue" };
""" + "".join(js_const(n) for n in ("wsOfGroup", "groupGrid", "groupActs", "moreMenu", "runningIn", "lastDir", "wsFolders", "isToday", "rowTime",
                                    "inboxTitle", "nameOf", "wsLabel", "waitingApproval", "needsYou")) \
    + "".join(fn(n) for n in ("renderHome", "groupHtml", "wsCardHtml", "homeRows", "inboxRow", "workName", "renderWorking")) + """
const renderInbox = () => {}, w = (o) => ({ id: "ws_1a2b", name: "shop", group_id: "grp_default", status: "active", sessions: 2, root_dir: "/home/robin/x/ws_1a2b", ...o });
const s = (o) => ({ id: "s1", name: "writer", workspace_id: "ws_1a2b", status: "idle", cwd: "/home/robin/work/storefront", ...o });
const sg = { id: 7, requires_approval: 1, status: "pending", from_session: "s2", to_session: "s1", workspace_id: "ws_1a2b", message: "word ".repeat(100), created_at: "2020-01-01" };
HOME = { sessions: [], signals: [], subtasks: [], now: "2026-01-02" }; WORKSPACES = []; GROUPS = [GREEN];
renderHome(); const fresh = [els["home-empty"].hidden, els["home-cols"].hidden];
WORKSPACES = [w(), w({ id: "ws_3c", name: "spring", status: "suspended" })]; HOME.signals = [sg];
HOME.sessions = [s(), s({ id: "s2", name: "boss", status: "running" }),
  s({ id: "s3", name: "sub-1a2b3c4d-feature", team: true, status: "running" }), s({ id: "s4", name: "page", workspace_id: "ws_3c" })];
HOME.subtasks = [{ id: "st_1", session_id: "s3", title: "Refund page", brief: "", status: "running", workspace_id: "ws_1a2b" }];
renderHome(); renderWorking(); const one = painted["home-ws"], used = [els["home-empty"].hidden, els["home-cols"].hidden];
GROUPS = [GREEN, BLUE]; renderHome();
console.log(JSON.stringify({ fresh, used, one, two: painted["home-ws"], card: wsCardHtml(WORKSPACES[0]), off: wsCardHtml(WORKSPACES[1]),
  row: inboxRow({ ws: "ws_1a2b", sg }), short: inboxRow({ ws: "ws_1a2b", sg: { ...sg, message: "Send it" } }), work: painted["home-working"] }));"""
home = None
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20, env={**os.environ})
    err = next((x for x in r.stderr.splitlines() if "Error" in x), "?")
    home = json.loads(r.stdout) if not r.returncode else {}
except FileNotFoundError:
    pass   # no node: the structural checks below still run
seen = lambda h: re.sub(r"<[^>]*>", "|", re.sub(r'<div class="more-pop">.*?</div></details>', "", h, flags=re.S))


def check_home(name, rules, hint, extra=()):
    """rules: (is it right, given the drawn screen; what is wrong when it is not)."""
    bad = {why for good, why in extra if not good}
    if home == {}:
        bad.add("Home does not draw on sample data: " + err)
    elif home:
        bad |= {why for good, why in rules if not good(home)}
    check(name, bad, hint)


check_home("a workspace card shows a folder name, never an id or a path", [
    (lambda o: "ws_" not in seen(o["card"]) and "/" not in seen(o["card"]), "the card face shows a ws_ id or a path"),
    (lambda o: "storefront" in seen(o["card"]), "the card must name its project folder"),
    (lambda o: "/home/robin/x/ws_1a2b" in o["card"] and 'title="/home/robin/work/storefront"' in o["card"], "the full paths belong in the tooltips")],
    "wsCardHtml, wsFolders")
check_home("a card's status agrees with its chips", [
    (lambda o: "needs you" in seen(o["card"]) and "2 running" in seen(o["card"]), "a waiting message (of any day) and running agents must both show"),
    (lambda o: "idle" not in seen(o["card"]), "a card with a waiting message must not read idle"),
    (lambda o: "suspended" in seen(o["off"]) and "idle" not in seen(o["off"]), "a suspended workspace shows Suspended only")], "wsCardHtml")
check_home("rename, delete and move wait behind one named More control", [
    (lambda o: not re.search(r"Rename|Delete|Move to|trash|edit", seen(o["two"]) + re.sub(r'<div class="more-pop">.*?</div></details>', "", o["two"], flags=re.S)),
     "an action sits on the face of a card or group row"),
    (lambda o: all(x in o["two"] for x in ("renameWs(", "deleteWs(", "moveWsGroup(", "renameGroup(", "deleteGroup(")), "an action is missing from the menus"),
    (lambda o: 'aria-label="More actions for shop"' in o["two"] and 'aria-label="More actions for Blue"' in o["two"], "each More control needs a name of its own")],
    "moreMenu, groupActs", [(".more:not([open]) > .more-pop { display: none; }" in HTML, "the closed menu must be hidden")])
check_home("New workspace is a small control on the group row, not a tile", [
    (lambda o: "newWorkspace('g2')" in o["two"] and "newWorkspace('grp_default')" in o["two"], "each group row needs New workspace for its own group"),
    (lambda o: "ws-new" not in o["two"], "the full-card tile is back")], "groupActs", [(".ws-new" not in HTML, "the tile's style is back")])
check_home("with one group its name shows once", [
    (lambda o: seen(o["one"]).count("Green") == 1 and "grp-h" not in o["one"], "the only group must be the section heading, with no row below"),
    (lambda o: "grp-h" in o["two"] and "Blue" in seen(o["two"]), "two groups need a row each")], "renderHome")
check_home("a message waiting for approval can be read in full on Home", [
    (lambda o: ">Show all<" in o["row"] and o["row"].count("word ") >= 99, "a long message needs its whole text and a Show all button"),
    (lambda o: "Show all" not in o["short"] and "inbox-msg cut" not in o["short"], "a short message is never cut"),
    (lambda o: "/api/signals/7/approve" in o["row"] and 'class="primary"' in o["row"] and "/api/signals/7/deny" in o["row"], "Approve (primary) and Deny must stay")],
    "inboxRow, inboxText")
check_home("Working now names a sub-agent by its task", [
    (lambda o: "Refund page" in seen(o["work"]) and "sub-" not in seen(o["work"]) and "boss" in seen(o["work"]), "show the task title, not sub-…")], "workName")
check_home("a fresh install has one empty state with one action", [
    (lambda o: o["fresh"] == [False, True], "nothing made yet: show #home-empty and hide the columns"),
    (lambda o: o["used"] == [True, False], "with a workspace: show the columns and hide #home-empty")], "renderHome",
    [(re.search(r'<div id="home-empty"[^>]*>(?:(?!</div>).)*<button class="primary" onclick="newAgent\(\)"', HTML, re.S), "the empty state needs its New agent button"),
     ("No groups yet" not in HTML + JS, "the default group always exists: no 'No groups yet' text"),
     (re.search(r'id="inbox".*id="home-working".*id="home-ws"', HTML, re.S), "on a narrow window Working now comes before the workspaces")])

# The New agent dialog, drawn the same way.
js = """const esc = (s) => String(s ?? ""), ic = () => "", els = {}, $ = (id) => els[id] ||= { innerHTML: "" }, AGY_LIVE = {}, CURGROUP = "";
const GROUPS = [{ id: "g", name: "Work" }, { id: "g2", name: "Later" }], WORKSPACES = [{ id: "ws_1a2b", name: "shop", group_id: "g", status: "active" }];
const renderSpawnEffort = () => {}; let spTab, SP_TEMPLATES = ["director", "agent"].map((name) => ({ name, description: "ACTIVATE on EVERY <ROLE_NAME>" }));
let spSel = { group: "g", ws: "", template: "", model: "" };
""" + "".join(js_const(n) for n in ("wsOfGroup", "MODEL_TABS", "MODEL_CUSTOM", "SP_PLAYBOOKS")) + fn("pickCard") + fn("renderSpawnPickers") + """
const html = () => Object.values(els).map((e) => e.innerHTML).join("\\n"); renderSpawnPickers(); const a = html(); spTab = "agy"; renderSpawnPickers();
const b = html(); spSel.group = "g2"; renderSpawnPickers(); console.log(JSON.stringify({ shown: a + b, empty: els["sp-ws-cards"].innerHTML }));"""
gaps = set()
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20, env={**os.environ})
    if r.returncode:
        gaps.add("the dialog's pickers do not draw on sample data: " + next((x for x in r.stderr.splitlines() if "Error" in x), "?"))
    else:
        out = json.loads(r.stdout)
        text = re.sub(r"<[a-z/][^>]*>", "|", out["shown"])
        gaps |= {f"the dialog shows {bad!r}" for bad in ("ws_", "claude-", "agy:", "ACTIVATE", "ROLE_NAME") if bad in text}
        if "shop" not in text or "Opus" not in text or "director" not in text:
            gaps.add("the workspace, model and playbook names must still show")
        if "spNewWorkspace()" not in out["empty"]:
            gaps.add("a group without a workspace needs a way to make one, or a first-time user is stuck")
except FileNotFoundError:
    pass   # no node: the structural checks still run
if not re.search(r"#na-modal \.na-foot \{ position: sticky;", HTML):
    gaps.add("the Create button must stay in view: a sticky footer")
if 'startsWith("ws_")' not in fn("spAutoCwd"):
    gaps.add("Project folder must not fill in a folder named after a workspace id")
check("the New agent dialog shows names, not ids, and keeps Create in view", gaps, "renderSpawnPickers, .na-foot, spAutoCwd")

# 24 · Settings: the five sections, drawn by their real functions on invented data. What a person sees = the HTML with
# tags, tooltips and everything inside a closed <details> removed.
def js_cut(start, end):
    a = JS.find(start)
    return JS[a:JS.index(end, a)] if a >= 0 else ""


js = r"""process.env.TZ = "UTC"; const window = {}, els = {}, document = { activeElement: null, addEventListener() {} };
const $ = (id) => els[id] ||= { innerHTML: "", textContent: "", hidden: false, classList: { toggle() {} }, addEventListener() {} };
const homePaint = (id, html) => { $(id).innerHTML = html; }, keepOpen = (box, f) => f(), ic = (n) => `<svg ${n}></svg>`, ago = () => "3d", showMsg = () => {}, mcpErr = String;
const toolsMark = () => {}; let answer; const api = async () => answer;
""" + js_const("pl") + js_const("lastDir") + "".join(js_fn(n) for n in ("badge", "esc", "shortDateTime", "perfPaint")) \
    + js_cut("const fmtMB", "\n// Số đo của trang này") \
    + (js_cut("const TOOL_WHAT", "function toolsMark(") or js_cut("function toolRows(", "function toolsMark(")) \
    + js_cut("async function toolsLoad(", "\nfunction toolsOpen(") \
    + js_cut("const MCP_STATE", "async function mcpListClick(") + js_cut("let unregRows", "\nfunction unregOpen(") \
    + js_cut("async function unregLoad(", "\n// i bỏ trống") + r"""
const html = (...ids) => ids.map((i) => $(i).innerHTML || $(i).textContent).join("\n");
const srv = (o) => ({ name: "design-notes", type: "http", url: "https://notes.example.com/mcp", token_hint: "••••9KdR", clis: ["claude"], checkable: true, ...o });
const perf = (n) => ({ system: { cpu: 10, ram_used: 15e9, ram_total: 16e9 }, server: { cpu: 1, ram: 1e8, uptime: 90, lag_ms: 340 }, zombies: 1,
  processes: Array.from({ length: n }, (_, i) => ({ kind: "terminal", agent: "bob", workspace: "shop", session: "s" + i, pid: i, ram: 5e8, cpu: 1, age: 60, processes: 1 })) });
const gone = (o) => ({ name: "scraper", id: "x1", workspace: "shop", workspace_id: "w", cwd: "/home/robin/work/old-project", in_use: [], running: false, last: "2026-01-02T03:04:05Z", runs: 2, transcripts: 1, bytes: 9000, preview: "Task", ...o });
(async () => {
  const out = {};
  mcpStatus = { "design-notes": { state: "rejected", detail: "HTTP 401" }, one: { state: "connected", tools: 1 }, far: { state: "unreachable", detail: "timeout" }, open: { state: "rejected" } };
  answer = { clis: ["claude", "agy"], builtins: [], servers: [srv(), srv({ name: "one", clis: ["claude", "agy"] }), srv({ name: "far" }), srv({ name: "open", token_hint: "" }), srv({ name: "files", type: "stdio", url: "", command: "files-mcp", checkable: false })] };
  await mcpLoad(false); out.mcp = html("mcp-list");
  const tool = (name, o) => ({ name, command: name, what: "Used by `" + name + "`", note: "", path: "", required: true, site: "https://example.com/" + name, install: "sudo apt install ffmpeg", ...o });
  answer = { tools: [tool("ffmpeg"), tool("ffprobe"), tool("SoX", { install: "", required: false }), tool("ImageMagick", { install: "", path: "/usr/bin/magick" })], missing: 2 };
  await toolsLoad(); out.tools = html("tools-sum", "tools-fix", "tools-list");
  perfPaint(perf(1), { refreshes: 1, terms: 1 }); out.perf1 = html("perf-tips", "perf-sum"); out.perfPage = html("perf-page"); out.perfRows = html("perf-rows");
  perfPaint(perf(6), { refreshes: 2, terms: 2 }); out.perf6 = html("perf-tips", "perf-sum");
  answer = { agents: [gone()] }; await unregLoad(); out.gone = html("unreg-rows"); out.all1 = $("unreg-all").hidden;
  answer = { agents: [gone(), gone({ in_use: ["bob"] }), gone()] }; await unregLoad(); out.all2 = $("unreg-all").hidden;
  answer = { agents: [] }; await unregLoad(); out.none = html("unreg-rows");
  console.log(JSON.stringify(out));
})();"""
sets, err = {}, ""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20, env={**os.environ})
    sets = json.loads(r.stdout) if r.returncode == 0 and r.stdout else {}
    err = next((x for x in r.stderr.splitlines() if "Error" in x), "?")
except FileNotFoundError:
    sets = None   # no node: the structural checks still run


def shut(h):
    """What shows before anything is opened."""
    h = re.sub(r"(<details\b[^>]*>\s*<summary\b.*?</summary>).*?</details>", r"\1", h, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", h)).strip()


def check_set(name, rules, hint, extra=()):
    bad = {why for good, why in extra if not good}
    if sets == {}:
        bad.add("Settings does not draw on sample data: " + err)
    elif sets:
        bad |= {why for good, why in rules if not good(sets)}
    check("Settings: " + name, bad, hint)


sec = {k: v for v, k in re.findall(r'(<section [^>]*data-sub="([a-z]+)".*?</section>)', HTML, re.S)}
nav = re.findall(r'data-sub="(\w+)"', HTML[HTML.index('class="set-nav"'):HTML.index('class="set-body"')])
check_set("General is first and opens when no section is named", [], "SUBS, openPage, .set-nav", [
    (nav[0] == "general" and nav == re.findall(r'"(\w+)"', re.search(r"settings: \[(.*?)\]", JS).group(1)), "the menu and SUBS.settings list the same sections, General first"),
    ("sub = SUBS[view][0]" in js_fn("openPage") and "SUB[view]]" not in js_fn("openPage"), "openPage without a section goes to the first one, not the last one used"),
    (" hidden>" not in sec["general"].split("\n")[0] and " hidden>" in sec["connections"].split("\n")[0], "General is the section the page starts with")])
check_set("the Add a server fields keep a label and a gap", [], "#mcp-modal .set-form", [
    (all(re.search(rf'<label for="{i}">[^<]+</label>\s*<input id="{i}"', sec["connections"]) for i in ("mcp-name", "mcp-url", "mcp-token")), "each field needs its own visible <label for>, a placeholder goes away when you type"),
    (re.search(r"\.set-form \{[^}]*gap: 12px", HTML), "the fields must not touch")])
check_set("Connections speaks plainly until the help is opened", [], "#mcp-modal", [
    (not [w for w in ("claude mcp add", "agy mcp add", "user scope", "tools/list", "bearer") if w in shut(sec["connections"]).lower() + " ".join(re.findall(r'placeholder="([^"]*)"', sec["connections"])).lower()],
     "command names and MCP terms belong in the help that opens")])
check_set("a server row shows its name, one status and who uses it", [
    (lambda o: o["mcp"].count("<details") == 5 and not re.search(r"https?:|\bhttp\b|\bstdio\b|9KdR|files-mcp", shut(o["mcp"])), "type, address, command and token tail wait in the details"),
    (lambda o: all(x in o["mcp"] for x in ("https://notes.example.com/mcp", "9KdR", "stdio", "files-mcp", "HTTP 401")), "the details must still hold type, address, token tail and the problem"),
    (lambda o: all(x in shut(o["mcp"]) for x in ("Token refused", "Needs a token", "Can't reach it", "Connected · 1 tool ", "Starts with the agent")), "one status in plain words, with the right plural"),
    (lambda o: "✓ Claude" in shut(o["mcp"]) and "Gemini off" in shut(o["mcp"]) and "agy" not in shut(o["mcp"]), "Claude and Gemini by name, on or off readable without colour"),
    (lambda o: o["mcp"].count("data-mcp-rm=") == 5 and o["mcp"].count("data-mcp-check=") == 4, "Remove on every row, Check on every row that can be checked")], "mcpRow, mcpChip")
check_set("missing media tools share one install block", [
    (lambda o: o["tools"].count("sudo apt install ffmpeg") == 1, "tools with the same command share one line"),
    (lambda o: o["tools"].lower().count("other ways to install") == 1, "other ways to install shows once"),
    (lambda o: "`" not in o["tools"] and "/usr/bin" not in shut(o["tools"]) and "/usr/bin/magick" in o["tools"], "no backticks, and a path only in the tooltip"),
    (lambda o: "https://example.com/SoX" in o["tools"], "a tool without a known command still links to its site")], "toolFix, toolRows", [
    (re.search(r"\.set-body :is\(a, \.set-link\) \{ color: var\(--accent\)", HTML), "links use the accent colour, not the browser's blue")])
check_set("Performance says each fact once", [
    (lambda o: "1 terminal open" in shut(o["perf1"]) and "6 terminals open" in shut(o["perf6"]) and "1 terminals" not in o["perf1"] + o["perfPage"], "1 terminal, 6 terminals"),
    (lambda o: o["perf6"].count("340 ms") == 1 and o["perf6"].count("14.0 GB") == 1, "the numbers stand in the lines below the tips, once"),
    (lambda o: "This page" not in o["perf6"] and "1 redraw in" in o["perfPage"], "the page's own numbers have their own line"),
    (lambda o: 'data-sid="s0"' in o["perfRows"] and "perfAgent(" in o["perfRows"], "a name opens its agent")], "perfPaint, perfAgent", [
    (re.search(r'<details class="insp-help"><summary>[^<]+</summary><div id="perf-page">', HTML), "#perf-page sits behind a line that opens"),
    ("palFocusAgent(s)" in JS[JS.find("async function perfAgent("):][:300], "perfAgent uses the app's own way to open an agent")])
check_set("a removed agent's workspace, folder and date cannot overlap", [
    (lambda o: "old-project" in shut(o["gone"]) and "/home" not in shut(o["gone"]) and 'title="/home/robin/work/old-project"' in o["gone"], "the folder's last part shows, the full path is its tooltip"),
    (lambda o: "3d ago" in shut(o["gone"]) and 'title="2026-01-02 03:04"' in o["gone"], "a relative date with the full one in its tooltip")], "unregLoad, .unreg-table", [
    (re.search(r"\.unreg-table td:first-child :is\(b, div, \.hint\) \{[^}]*display: block;[^}]*text-overflow: ellipsis", HTML), "text-overflow does nothing on an inline element: the cut-off rule needs display: block")])
check_set("Delete all is a quiet button beside the heading", [
    (lambda o: o["all1"] is True and o["all2"] is False, "it shows only with two or more rows that can be deleted"),
    (lambda o: shut(o["none"]) == "No removed agents.", "one sentence when there is nothing")], "#unreg-all, .set-body", [
    (not [h for h in re.findall(r"<h3.*?</h3>", "".join(sec.values()), re.S) if "<button" in h], "a button inside a heading takes the heading's text size"),
    (re.search(r"\.set-body :is\(\.primary, \.secondary, \.danger:not\(\.icon-btn\)\) \{[^}]*font-size: 11\.5px", HTML), "one button size on the whole screen")])

# 25 · A name is text, never code. The browser HTML-decodes an on*= attribute before running it, so esc() does not
# protect a JS string: "Robin's shop" broke the button, and a crafted name ran in the dashboard. Names go in data-*.
gaps = set()
for body in re.findall(r'\bon[a-z]+="((?:\$\{[^}]*\}|[^"$])*)"', JS):
    if re.search(r"\$\{[^}]*(?:name|Name|title|cwd|path|val\b)[^}]*\}", body):
        gaps.add("user text inside a handler: " + body[:80])
if re.search(r"(?:confirm|allowMore)\([^`\n]*\$\{esc\(", JS):   # quickBtns builds its handlers as strings
    gaps.add("quickBtns puts escaped text into a handler")
js = js_fn("esc") + """const ic = () => "", badge = (t) => t, OPEN = [], HOME = { sessions: [], signals: [] };
const needsYou = () => new Set(), homeRows = () => [], isToday = () => 1, rowTime = () => "";
const NAMES = ["Robin's shop", 'say "hi"', "back\\\\slash", "a <b> c", "salt & pepper", "x');window.__pwned=1;('"];
let GROUPS, WORKSPACES = [];
""" + "".join(js_const(n) for n in ("wsOfGroup", "groupActs", "moreMenu", "runningIn", "lastDir", "wsFolders")) + js_fn("wsCardHtml") + """
console.log(JSON.stringify(NAMES.map((n) => {
  GROUPS = [{ id: "g1", name: n }, { id: "g2", name: n }];
  return [n, groupActs(GROUPS[0]) + wsCardHtml({ id: "ws_1", name: n, group_id: "g1", status: "active", sessions: 1, root_dir: "" })];
})));"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20)
    for name, drawn in json.loads(r.stdout) if r.returncode == 0 else [("", "")]:
        codes = [html.unescape(h) for h in re.findall(r'\son[a-z]+="([^"]*)"', drawn)]
        if not codes:
            gaps.add("the menus do not draw: " + r.stderr[-300:])
        if any(name in c or "__pwned" in c for c in codes):
            gaps.add(f"a handler carries the name {name!r} as JS source")
        if drawn and [html.unescape(v) for v in re.findall(r'data-name="([^"]*)"', drawn)] != [name] * 3:
            gaps.add(f"Rename/Delete must read {name!r} from data-name")
except FileNotFoundError:
    pass   # no node: the structural checks above still run
check("no user text reaches an inline handler as code", gaps, "pass it in data-* and read this.dataset")

# 26 · Ctrl+K names a sub-agent by its task, like Home; the raw session name still finds it.
js = """const HOME = { sessions: [{ id: "s", name: "sub-1a2b3c4d-feature", team: { role: "subagent" }, status: "running", workspace_id: "w" }],
  subtasks: [{ session_id: "s", title: "Add the price filter" }] }, WORKSPACES = [], GROUPS = [];
const homeInbox = () => [], wsLabel = () => "shop", themePref = () => "", newWorkspace = 0, newAgent = 0, goHome = 0, mcpOpen = 0,
  toolsOpen = 0, perfOpen = 0, unregOpen = 0;
""" + "".join(js_fn(n) for n in ("workName", "palItems", "palScore")) + """
const it = palItems()[0]; console.log(JSON.stringify([it.label, palScore(it, "price"), palScore(it, "sub-1a2b")]));"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20)
    got = json.loads(r.stdout) if r.returncode == 0 else r.stderr[-300:]
    check("the palette shows a sub-agent by its task title", set() if got == ["Add the price filter", 1, 1] else {str(got)},
          "palItems: label workName(s), keep s.name searchable")
except FileNotFoundError:
    pass

# 27 · The workspace tabs stay centred in the top bar whatever the title and the right-hand items measure.
bar = HTML.split('<div id="hdr-ws"', 1)[1].split('<div id="attn"', 1)[0]
check("the workspace tabs are centred in the top bar",
      {what for what, ok in (
          ("#hdr-ws: three columns, equal flexible sides", re.search(
              r"#hdr-ws:not\(\[hidden\]\) \{ display: grid; grid-template-columns: minmax\([^,]+, 1fr\) auto minmax\([^,]+, 1fr\)", style)),
          ("title, tabs, one right-hand group, no spacer", 'class="pb-right"' in bar and 'class="spacer"' not in bar),
      ) if not ok},
      "see the #hdr-ws rule in index.html")

# 28 · The mini view (/?mini=1): only a status row and one agent's terminal. check_single_writer.py
# case 21 covers the shared PTY behind it.
head = HTML.split("</head>", 1)[0]
check("the mini view shows nothing of the dashboard but its own block",
      {what for what, ok in (
          ("<head> marks <html class=mini> before paint", 'classList.add("mini")' in head),
          ("everything but #mini is hidden", ".mini body > :not(#mini) { display: none !important; }" in style),
          ("#mini is hidden everywhere else", "#mini, #mini [hidden] { display: none; }" in style),
          ("the card's terminal says it is the mini view", '(MINI ? "&mini=1" : "")' in JS),
          ("Reload restarts a PTY another window shares", '"&restart=1"' in JS),
          ("selecting an agent in the dashboard is remembered",
           "noteAgent(sid)" in JS.split("\nfunction focusNode(", 1)[-1].split("\n}\n", 1)[0]
           and "noteAgent(card.dataset.sid)" in JS),
          ("one openMain() the desktop launcher can override", "window.openMain = " in JS),
          ("switching agents keeps the other terminals", "destroyTerm" not in (js_fn("miniTerm") if "function miniTerm(" in JS else "destroyTerm")),
          ("agent names reach the picker as text", "new Option(a.name, a.id)" in JS),
      ) if not ok},
      "see the Mini view section of app.js and the .mini rules in index.html")
pick = re.search(r"const miniPickAgent = .*?;\n", JS, re.S)
js = (pick.group(0) if pick else "") + """const a = [{ id: "x" }, { id: "y" }, { id: "z" }];
console.log([miniPickAgent(a, "z", "y"), miniPickAgent(a, "", "y"), miniPickAgent(a, "gone", "gone"),
  miniPickAgent([], "z", "y")].map((s) => s && s.id).join());"""
try:
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=20)
    check("the mini view shows &agent=, else the last selected agent, else the first",
          set() if r.stdout.strip() == "z,y,x," else {r.stdout.strip() or r.stderr[-300:]}, "see miniPickAgent")
except FileNotFoundError:
    pass

if fails:
    print("\n" + "\n\n".join(fails))
    sys.exit(1)
print("\nall checks passed")
