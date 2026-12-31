#!/usr/bin/env python3
"""
Learning-Log Sync Studio — Interactive local web UI (127.0.0.1:8767).
Dry-run scanning by default; atomic writes + backup zip outside repo on apply.
"""

import datetime
import html
import json
import os
import re
import secrets
import threading
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_SOURCE = r"C:\Users\SID\Desktop\Synk\Project_LIFE\Rahadaine palace\04 journaling\1 Year"
BACKUP_DIR = Path(r"C:\Users\SID\Desktop\Synk\Project_LIFE\BACKUps")
DEFAULT_MIN_DATE = "2026-04-14"

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_DEST = str((REPO_ROOT / "01_Logs") if (REPO_ROOT / "01_Logs").exists() else (REPO_ROOT / "1_Logs"))

TOKEN = secrets.token_urlsafe(24)

MONTH_NAMES = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}
MONTH_NUM_TO_NAME = {v: k.capitalize() for k, v in MONTH_NAMES.items()}

LEGACY_FILENAME_RE = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)-([A-Za-z]+)\.md$", re.IGNORECASE)
ISO_FILENAME_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:\s+([A-Za-z]+))?\.md$", re.IGNORECASE)
TARGET_MONTH_DIR_RE = re.compile(r"^(?:(\d+)_)?([A-Za-z]+)$")
DATE_HEADER_RE = re.compile(r"^#\s*📅\s*[A-Za-z]+,\s*\d{1,2}\s+[A-Za-z]+\s+\d{4}\s*$")
DO_NOT_COPY_MARKER = "<!-- DO NOT COPY BELOW THIS LINE TO GITHUB -->"

SKIP_DIRS = {
    ".obsidian", ".git", ".trash", "Archive_Legacy_Logs",
    "98 Weekly reviews", "99 yearly reviews", "Archived years",
}


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end_idx is None:
        return {}, text
    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, "\n".join(lines[end_idx + 1:])


def infer_month_year_from_path(file_path: Path) -> tuple[int | None, int | None]:
    found_month, found_year = None, None
    for part in reversed(file_path.parents):
        name = part.name.strip()
        if found_year is None and re.fullmatch(r"20\d{2}", name):
            found_year = int(name)
        if found_month is None:
            lowered = name.lower()
            for m_name, m_num in MONTH_NAMES.items():
                if re.search(rf"\b{m_name}\b", lowered):
                    found_month = m_num
                    break
        if found_month is not None and found_year is not None:
            break
    return found_month, found_year


def resolve_true_date(file_path: Path, meta: dict[str, str], default_year: int = 2026) -> tuple[datetime.date | None, list[str]]:
    warnings: list[str] = []
    fm_date: datetime.date | None = None
    if "date" in meta and meta["date"]:
        try:
            fm_date = datetime.date.fromisoformat(meta["date"])
        except ValueError:
            warnings.append(f"Invalid frontmatter date '{meta['date']}'")

    m_iso = ISO_FILENAME_RE.match(file_path.name)
    if m_iso:
        candidate = datetime.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        abbr = m_iso.group(4)
        if abbr and abbr.lower() not in (candidate.strftime("%a").lower(), candidate.strftime("%A").lower()):
            warnings.append(f"Weekday mismatch: {candidate.isoformat()} is {candidate.strftime('%A')}")
        if fm_date and fm_date != candidate:
            warnings.append(f"Frontmatter date is {fm_date.isoformat()}, filename is {candidate.isoformat()}")
        return candidate, warnings

    m_leg = LEGACY_FILENAME_RE.match(file_path.name)
    if not m_leg:
        return None, warnings

    file_day = int(m_leg.group(1))
    file_weekday = m_leg.group(2).capitalize()
    folder_month, folder_year = infer_month_year_from_path(file_path)
    year = folder_year or (fm_date.year if fm_date else default_year)
    month = folder_month or (fm_date.month if fm_date else None)
    if month is None:
        return None, [f"Cannot infer month for {file_path.name}"]

    try:
        candidate = datetime.date(year, month, file_day)
    except ValueError as exc:
        return None, [f"Invalid date {year}-{month:02d}-{file_day:02d}: {exc}"]

    actual_weekday = candidate.strftime("%A")
    if actual_weekday.lower() != file_weekday.lower():
        warnings.append(f"Weekday mismatch: {candidate.isoformat()} is {actual_weekday}, filename says {file_weekday}")
    if fm_date and fm_date != candidate:
        warnings.append(f"Frontmatter date is {fm_date.isoformat()}, folder/name gives {candidate.isoformat()}")
    return candidate, warnings


def clean_public_content(raw_text: str, true_date: datetime.date) -> str:
    _, body = parse_frontmatter(raw_text)
    lines = body.splitlines()
    out_lines: list[str] = []
    i, n = 0, len(lines)
    in_flowchart = False

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if DO_NOT_COPY_MARKER in line:
            break
        if stripped.startswith("# 📑") and "Master Flowchart" in stripped:
            in_flowchart = True
            i += 1
            continue
        if in_flowchart:
            if stripped == "# Learning & Skills Log (PUBLIC)":
                in_flowchart = False
                while out_lines and out_lines[-1].strip() in ("", "---"):
                    out_lines.pop()
                if out_lines:
                    out_lines.append("")
                out_lines.append(line)
            i += 1
            continue
        if stripped.startswith(">[!tip]"):
            i += 1
            while i < n and lines[i].lstrip().startswith(">"):
                i += 1
            continue
        if stripped.startswith(">[!note]") and "Rule" in stripped:
            i += 1
            while i < n and lines[i].lstrip().startswith(">"):
                i += 1
            continue
        if DATE_HEADER_RE.match(stripped):
            out_lines.append(f"# 📅 {true_date.strftime('%A')}, {true_date.day} {true_date.strftime('%B')} {true_date.year}")
            i += 1
            continue

        out_lines.append(line)
        i += 1

    while out_lines and out_lines[0].strip() == "":
        out_lines.pop(0)
    while out_lines and out_lines[-1].strip() in ("", "---"):
        out_lines.pop()

    cleaned: list[str] = []
    blank_count = 0
    for line in out_lines:
        if line.strip() == "":
            blank_count += 1
            if blank_count <= 1:
                cleaned.append("")
        else:
            blank_count = 0
            cleaned.append(line)
    return "\n".join(cleaned) + "\n"


def resolve_target_month_dir(year_dir: Path, year: int, month: int) -> Path:
    month_name = MONTH_NUM_TO_NAME[month]
    if year_dir.exists():
        for entry in year_dir.iterdir():
            if not entry.is_dir():
                continue
            m = TARGET_MONTH_DIR_RE.match(entry.name)
            if m and MONTH_NAMES.get(m.group(2).lower()) == month:
                return entry

    if year <= 2026 and year_dir.exists():
        numbered = []
        for entry in year_dir.iterdir():
            if entry.is_dir():
                m = TARGET_MONTH_DIR_RE.match(entry.name)
                if m and m.group(1) and MONTH_NAMES.get(m.group(2).lower()):
                    numbered.append((int(m.group(1)), MONTH_NAMES[m.group(2).lower()]))
        if numbered:
            ref_p, ref_m = max(numbered, key=lambda x: x[1])
            return year_dir / f"{ref_p + (month - ref_m)}_{month_name}"

    return year_dir / f"{month:02d}_{month_name}"


def target_filename_for(true_date: datetime.date) -> str:
    if true_date.year >= 2027:
        return f"{true_date.isoformat()}_{true_date.strftime('%A')}.md"
    return f"{true_date.day:02d}_{true_date.strftime('%A')}.md"


def find_existing_target(month_dir: Path, true_date: datetime.date) -> Path | None:
    if not month_dir.exists():
        return None
    if true_date.year >= 2027:
        matches = list(month_dir.glob(f"{true_date.isoformat()}*.md"))
        return matches[0] if matches else None
    for pat in (f"{true_date.day:02d}_*.md", f"{true_date.day}_*.md"):
        matches = list(month_dir.glob(pat))
        if matches:
            return matches[0]
    return None


def scan_logs(source_dir: Path, dest_dir: Path, date_from: str, date_to: str) -> dict:
    if not source_dir.exists():
        return {"error": f"Source folder not found: {source_dir}"}

    d_from = datetime.date.fromisoformat(date_from) if date_from else datetime.date(2000, 1, 1)
    d_to = datetime.date.fromisoformat(date_to) if date_to else datetime.date(2099, 12, 31)

    items = []
    seen_targets: set[tuple[int, int, str]] = set()

    for path in sorted(source_dir.rglob("*.md")):
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.parts):
            continue
        if not (LEGACY_FILENAME_RE.match(path.name) or ISO_FILENAME_RE.match(path.name)):
            continue

        raw_text = path.read_text(encoding="utf-8", errors="replace")
        meta, _ = parse_frontmatter(raw_text)
        if "type" in meta and meta["type"].lower() != "daily-log":
            continue

        true_date, warnings = resolve_true_date(path, meta)
        if true_date is None or true_date < d_from or true_date > d_to:
            continue

        t_name = target_filename_for(true_date)
        key = (true_date.year, true_date.month, t_name)
        if key in seen_targets:
            warnings.append(f"Duplicate source for {t_name}")
            continue
        seen_targets.add(key)

        month_dir = resolve_target_month_dir(dest_dir / str(true_date.year), true_date.year, true_date.month)
        existing = find_existing_target(month_dir, true_date)
        cleaned = clean_public_content(raw_text, true_date)

        dest_file = existing if existing else (month_dir / t_name)
        status = "new"
        existing_text = ""
        if existing:
            existing_text = existing.read_text(encoding="utf-8", errors="replace")
            status = "same" if existing_text == cleaned else "changed"

        items.append({
            "id": str(path),
            "date": true_date.isoformat(),
            "src_path": str(path),
            "src_name": path.name,
            "dest_path": str(dest_file),
            "dest_rel": str(dest_file.relative_to(dest_dir)) if dest_file.is_relative_to(dest_dir) else str(dest_file),
            "status": status,
            "warnings": warnings,
            "raw": raw_text,
            "cleaned": cleaned,
            "existing": existing_text,
        })

    items.sort(key=lambda x: x["date"], reverse=True)
    return {"items": items}


def apply_sync(dest_dir: Path, selected_items: list[dict], overwrite: bool) -> dict:
    dest_resolved = dest_dir.resolve()
    to_write = []
    for item in selected_items:
        target = Path(item["dest_path"]).resolve()
        if not target.is_relative_to(dest_resolved):
            return {"error": f"Refusing write outside destination: {target}"}
        if target.exists() and not overwrite:
            continue
        to_write.append((target, item["cleaned"], item["date"]))

    backup_zip = None
    existing_targets = [t for t, _, _ in to_write if t.exists()]
    if existing_targets:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_zip = BACKUP_DIR / f"sync_backup_{ts}.zip"
        with zipfile.ZipFile(backup_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for t in existing_targets:
                zf.write(t, arcname=str(t.relative_to(dest_resolved)))

    written = []
    for target, content, d_str in to_write:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
        written.append({"date": d_str, "dest": str(target.relative_to(dest_resolved))})

    return {"written": written, "backup_zip": str(backup_zip) if backup_zip else None}


def pick_folder_dialog(initial: str) -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(initialdir=initial if Path(initial).exists() else None, title="Select Folder")
        root.destroy()
        return chosen or ""
    except Exception:
        return ""


HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Learning-Log Sync Studio</title>
<style>
:root { --bg:#161920; --panel:#1e222b; --card:#242934; --bd:#323846; --txt:#e5e9f0; --dim:#9aa3b2; --acc:#22b8c7; --ok:#4ade80; --warn:#e2c878; --err:#e07b7b; }
* { box-sizing:border-box; }
body { margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--txt); font-size:13.5px; }
header { display:flex; justify-content:space-between; align-items:center; padding:12px 18px; background:var(--panel); border-bottom:1px solid var(--bd); }
header h1 { margin:0; font-size:15px; font-weight:700; display:flex; align-items:center; gap:8px; }
.badge { font-size:11px; padding:2px 7px; border-radius:99px; font-weight:700; }
.wrap { max-width:1440px; margin:0 auto; padding:14px 18px; display:flex; flex-direction:column; gap:12px; }
.panel { background:var(--panel); border:1px solid var(--bd); border-radius:10px; padding:12px 14px; }
.grid-cfg { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
.row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
label { font-size:11.5px; color:var(--dim); font-weight:600; display:block; margin-bottom:4px; }
input[type=text], input[type=date] { background:var(--bg); color:var(--txt); border:1px solid var(--bd); border-radius:6px; padding:6px 9px; font-size:12.5px; }
input[type=text] { flex:1; min-width:220px; }
button { background:var(--card); color:var(--txt); border:1px solid var(--bd); border-radius:6px; padding:6px 11px; font-size:12px; font-weight:600; cursor:pointer; }
button:hover { border-color:var(--dim); }
button.primary { background:var(--acc); color:#0b1116; border-color:var(--acc); }
button.ok { background:var(--ok); color:#0b1116; border-color:var(--ok); }
button.active { background:var(--acc); color:#0b1116; border-color:var(--acc); }
.kpis { display:grid; grid-template-columns:repeat(4, minmax(120px, 1fr)); gap:10px; }
.kpi { background:var(--panel); border:1px solid var(--bd); border-radius:9px; padding:10px 12px; border-left:3px solid var(--acc); }
.kpi .val { font-size:20px; font-weight:800; line-height:1.1; }
.kpi .lbl { font-size:11.5px; color:var(--dim); margin-top:3px; }
.split { display:grid; grid-template-columns:430px 1fr; gap:12px; min-height:480px; }
.list-pane { display:flex; flex-direction:column; gap:8px; max-height:600px; overflow:hidden; }
.items { overflow-y:auto; display:flex; flex-direction:column; gap:5px; padding-right:4px; }
.item { display:flex; gap:8px; align-items:flex-start; padding:8px 10px; border-radius:7px; background:var(--card); border:1px solid transparent; cursor:pointer; }
.item:hover { border-color:var(--bd); }
.item.sel { border-color:var(--acc); background:color-mix(in srgb, var(--acc) 10%, var(--card)); }
.preview-pane { display:flex; flex-direction:column; gap:8px; }
pre { margin:0; padding:12px; background:var(--bg); border:1px solid var(--bd); border-radius:8px; overflow:auto; max-height:510px; white-space:pre-wrap; font-family:Consolas,monospace; font-size:12.5px; line-height:1.45; }
.toast { position:fixed; bottom:16px; right:16px; background:var(--card); border:1px solid var(--ok); padding:10px 14px; border-radius:8px; display:none; font-weight:600; z-index:99; }
@media (max-width:980px) { .grid-cfg, .split { grid-template-columns:1fr; } }
</style>
</head>
<body>
<header>
  <h1>Learning-Log Sync Studio <span class="badge" style="background:#22b8c722;color:var(--acc);">127.0.0.1</span></h1>
  <div class="row">
    <span id="statusTxt" style="color:var(--dim);font-size:12px;">Ready</span>
  </div>
</header>

<div class="wrap">
  <div class="panel" style="display:flex;flex-direction:column;gap:10px;">
    <div class="grid-cfg">
      <div>
        <label>Obsidian Source Folder</label>
        <div class="row">
          <input id="srcInput" type="text" value="__DEFAULT_SRC__" />
          <button id="btnBrowseSrc">Browse</button>
        </div>
      </div>
      <div>
        <label>Learning-Log Target (01_Logs)</label>
        <div class="row">
          <input id="destInput" type="text" value="__DEFAULT_DEST__" />
          <button id="btnBrowseDest">Browse</button>
        </div>
      </div>
    </div>
    <div class="row" style="justify-content:space-between;">
      <div class="row">
        <button class="preset" data-preset="since14">Since Apr 14</button>
        <button class="preset" data-preset="dec26">Dec 2026</button>
        <button class="preset" data-preset="last14">Last 14d</button>
        <button class="preset" data-preset="y2027">2027+</button>
        <input id="fromDate" type="date" value="__MIN_DATE__" />
        <span style="color:var(--dim);">→</span>
        <input id="toDate" type="date" value="2027-12-31" />
        <label style="display:inline-flex;align-items:center;gap:5px;margin:0 0 0 6px;cursor:pointer;">
          <input id="chkOverwrite" type="checkbox" /> Allow overwrite existing
        </label>
      </div>
      <div class="row">
        <button id="btnScan" class="primary">Scan (Dry-Run)</button>
        <button id="btnApply" class="ok">Sync Selected (0)</button>
      </div>
    </div>
  </div>

  <div class="kpis" id="kpis"></div>

  <div class="split">
    <div class="panel list-pane">
      <div class="row" style="justify-content:space-between;">
        <div class="row" id="filterBtns">
          <button data-f="actionable" class="active">Needs Sync</button>
          <button data-f="warn">Warnings</button>
          <button data-f="same">Synced</button>
          <button data-f="all">All</button>
        </div>
        <div class="row">
          <button id="btnSelAll">All</button>
          <button id="btnSelNone">None</button>
        </div>
      </div>
      <div class="items" id="itemList"></div>
    </div>

    <div class="panel preview-pane">
      <div class="row" style="justify-content:space-between;">
        <strong id="prevTitle">Select a day on the left to inspect</strong>
        <div class="row" id="tabBtns">
          <button data-t="cleaned" class="active">Cleaned Public Output</button>
          <button data-t="raw">Raw Obsidian Source</button>
          <button data-t="existing">Existing Target</button>
        </div>
      </div>
      <div id="warnBox" style="display:none;padding:7px 10px;border-radius:6px;background:#e2c87822;border:1px solid var(--warn);color:var(--warn);font-size:12px;"></div>
      <pre id="prevCode">Click "Scan (Dry-Run)" to load daily logs.</pre>
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
const TOKEN = "__TOKEN__";
let allItems = [];
let checkedIds = new Set();
let activeId = null;
let filterMode = "actionable";
let prevTab = "cleaned";

const $ = (id) => document.getElementById(id);
const toast = (msg, col = "var(--ok)") => {
  const t = $("toast");
  t.textContent = msg;
  t.style.borderColor = col;
  t.style.display = "block";
  setTimeout(() => { t.style.display = "none"; }, 3200);
};

async function api(path, payload = null) {
  const res = await fetch(path, {
    method: payload ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Sync-Token": TOKEN },
    body: payload ? JSON.stringify(payload) : null
  });
  return res.json();
}

function setPreset(p) {
  const now = new Date();
  const iso = (d) => d.toISOString().slice(0, 10);
  if (p === "since14") { $("fromDate").value = "2026-04-14"; $("toDate").value = "2027-12-31"; }
  else if (p === "dec26") { $("fromDate").value = "2026-12-01"; $("toDate").value = "2026-12-31"; }
  else if (p === "last14") { const s = new Date(now); s.setDate(s.getDate() - 14); $("fromDate").value = iso(s); $("toDate").value = iso(now); }
  else if (p === "y2027") { $("fromDate").value = "2027-01-01"; $("toDate").value = "2027-12-31"; }
  scan();
}

document.querySelectorAll(".preset").forEach(b => b.addEventListener("click", () => setPreset(b.dataset.preset)));
$("btnBrowseSrc").addEventListener("click", async () => {
  const r = await api("/api/browse", { initial: $("srcInput").value });
  if (r.path) $("srcInput").value = r.path;
});
$("btnBrowseDest").addEventListener("click", async () => {
  const r = await api("/api/browse", { initial: $("destInput").value });
  if (r.path) $("destInput").value = r.path;
});

function visibleItems() {
  return allItems.filter(it => {
    if (filterMode === "actionable") return it.status === "new" || it.status === "changed";
    if (filterMode === "warn") return it.warnings.length > 0;
    if (filterMode === "same") return it.status === "same";
    return true;
  });
}

function updateButtons() {
  const ow = $("chkOverwrite").checked;
  const count = allItems.filter(it => checkedIds.has(it.id) && (it.status === "new" || (ow && it.status === "changed"))).length;
  $("btnApply").textContent = `Sync Selected (${count})`;
}

function renderList() {
  const vis = visibleItems();
  const list = $("itemList");
  list.replaceChildren();
  for (const it of vis) {
    const row = document.createElement("div");
    row.className = "item" + (it.id === activeId ? " sel" : "");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = checkedIds.has(it.id);
    cb.addEventListener("click", (e) => {
      e.stopPropagation();
      if (cb.checked) checkedIds.add(it.id); else checkedIds.delete(it.id);
      updateButtons();
    });
    const info = document.createElement("div");
    info.style.flex = "1";
    const top = document.createElement("div");
    top.style.display = "flex";
    top.style.justifyContent = "space-between";
    const title = document.createElement("strong");
    title.textContent = `${it.date} · ${it.src_name}`;
    const bdg = document.createElement("span");
    bdg.className = "badge";
    const col = it.status === "new" ? "var(--ok)" : it.status === "changed" ? "var(--warn)" : "var(--dim)";
    bdg.style.color = col;
    bdg.style.background = "#ffffff10";
    bdg.textContent = it.status.toUpperCase();
    top.append(title, bdg);
    const sub = document.createElement("div");
    sub.style.fontSize = "11.5px";
    sub.style.color = "var(--dim)";
    sub.textContent = `→ ${it.dest_rel}`;
    info.append(top, sub);
    if (it.warnings.length) {
      const w = document.createElement("div");
      w.style.fontSize = "11px";
      w.style.color = "var(--warn)";
      w.textContent = `⚠ ${it.warnings.join(" | ")}`;
      info.appendChild(w);
    }
    row.append(cb, info);
    row.addEventListener("click", () => { activeId = it.id; renderList(); renderPreview(); });
    list.appendChild(row);
  }
  updateButtons();
}

function renderPreview() {
  const it = allItems.find(x => x.id === activeId);
  if (!it) {
    $("prevTitle").textContent = "No item selected";
    $("warnBox").style.display = "none";
    $("prevCode").textContent = "";
    return;
  }
  $("prevTitle").textContent = `${it.src_name}  →  ${it.dest_rel}`;
  if (it.warnings.length) {
    $("warnBox").style.display = "block";
    $("warnBox").textContent = "⚠ " + it.warnings.join(" · ");
  } else {
    $("warnBox").style.display = "none";
  }
  if (prevTab === "raw") $("prevCode").textContent = it.raw;
  else if (prevTab === "existing") $("prevCode").textContent = it.existing || "(Destination file does not exist yet)";
  else $("prevCode").textContent = it.cleaned;
}

function renderKpis() {
  const k = $("kpis");
  k.replaceChildren();
  const nNew = allItems.filter(x => x.status === "new").length;
  const nChg = allItems.filter(x => x.status === "changed").length;
  const nSame = allItems.filter(x => x.status === "same").length;
  const nWarn = allItems.filter(x => x.warnings.length > 0).length;
  for (const [lbl, val, col] of [
    ["New (Ready)", nNew, "var(--ok)"],
    ["Changed", nChg, "var(--warn)"],
    ["Up to Date", nSame, "var(--dim)"],
    ["Date Warnings", nWarn, nWarn ? "var(--err)" : "var(--acc)"]
  ]) {
    const c = document.createElement("div");
    c.className = "kpi";
    c.style.borderLeftColor = col;
    const v = document.createElement("div");
    v.className = "val";
    v.style.color = col;
    v.textContent = String(val);
    const l = document.createElement("div");
    l.className = "lbl";
    l.textContent = lbl;
    c.append(v, l);
    k.appendChild(c);
  }
}

async function scan() {
  $("statusTxt").textContent = "Scanning...";
  const r = await api("/api/scan", {
    source: $("srcInput").value,
    dest: $("destInput").value,
    from: $("fromDate").value,
    to: $("toDate").value
  });
  if (r.error) { toast(r.error, "var(--err)"); $("statusTxt").textContent = "Error"; return; }
  allItems = r.items || [];
  checkedIds = new Set(allItems.filter(x => x.status === "new").map(x => x.id));
  const vis = visibleItems();
  activeId = vis[0]?.id || allItems[0]?.id || null;
  $("statusTxt").textContent = `Scanned ${allItems.length} logs`;
  renderKpis();
  renderList();
  renderPreview();
}

$("btnScan").addEventListener("click", scan);
$("chkOverwrite").addEventListener("change", updateButtons);
$("btnSelAll").addEventListener("click", () => { visibleItems().forEach(x => checkedIds.add(x.id)); renderList(); });
$("btnSelNone").addEventListener("click", () => { visibleItems().forEach(x => checkedIds.delete(x.id)); renderList(); });

document.querySelectorAll("#filterBtns button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("#filterBtns button").forEach(x => x.classList.remove("active"));
  b.classList.add("active");
  filterMode = b.dataset.f;
  renderList();
  renderPreview();
}));

document.querySelectorAll("#tabBtns button").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("#tabBtns button").forEach(x => x.classList.remove("active"));
  b.classList.add("active");
  prevTab = b.dataset.t;
  renderPreview();
}));

$("btnApply").addEventListener("click", async () => {
  const ow = $("chkOverwrite").checked;
  const chosen = allItems.filter(it => checkedIds.has(it.id) && (it.status === "new" || (ow && it.status === "changed")));
  if (!chosen.length) { toast("No actionable files checked.", "var(--warn)"); return; }
  const r = await api("/api/apply", { dest: $("destInput").value, items: chosen, overwrite: ow });
  if (r.error) { toast(r.error, "var(--err)"); return; }
  toast(`Synced ${r.written.length} file(s)!` + (r.backup_zip ? " Backup saved." : ""));
  await scan();
});

scan();
</script>
</body>
</html>
"""


class StudioHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _check_host_and_token(self, require_token: bool = True) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return False
        if require_token and self.headers.get("X-Sync-Token") != TOKEN:
            self.send_error(403)
            return False
        return True

    def _send_json(self, data: dict, code: int = 200) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._check_host_and_token(require_token=False):
            return
        if urlparse(self.path).path == "/":
            page = (
                HTML_PAGE
                .replace("__TOKEN__", TOKEN)
                .replace("__DEFAULT_SRC__", html.escape(DEFAULT_SOURCE))
                .replace("__DEFAULT_DEST__", html.escape(DEFAULT_DEST))
                .replace("__MIN_DATE__", DEFAULT_MIN_DATE)
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        self.send_error(404)

    def do_POST(self):
        if not self._check_host_and_token(require_token=True):
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        path = urlparse(self.path).path

        if path == "/api/browse":
            self._send_json({"path": pick_folder_dialog(body.get("initial", ""))})
        elif path == "/api/scan":
            res = scan_logs(Path(body.get("source", DEFAULT_SOURCE)), Path(body.get("dest", DEFAULT_DEST)), body.get("from", ""), body.get("to", ""))
            self._send_json(res)
        elif path == "/api/apply":
            res = apply_sync(Path(body.get("dest", DEFAULT_DEST)), body.get("items", []), bool(body.get("overwrite", False)))
            self._send_json(res)
        else:
            self.send_error(404)


def main() -> None:
    port = 8767
    server = ThreadingHTTPServer(("127.0.0.1", port), StudioHandler)
    url = f"http://127.0.0.1:{port}/"
    print(f"Learning-Log Sync Studio running at {url}  (Ctrl+C to stop)")
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        server.server_close()


if __name__ == "__main__":
    main()