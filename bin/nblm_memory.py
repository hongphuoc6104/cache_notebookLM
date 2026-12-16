#!/usr/bin/env python3
"""nblm-memory v3 — NotebookLM Universal Project Memory, Cache & Knowledge Bus.

Two notebooks per project (see .notebooklm.json):
  memory : CHAT / PLAN / ISSUE / BUG / DECISION / EXP / DOC / CODE / NOTE / INDEX
  docs   : REF  (scientific/technical references — kept clean for citation)

4-Tier Quota & Token Optimization:
  Tier 0 : .nblm/brief.md auto-injected at SessionStart (0 RPC)
  Tier 1 : Local archive (.nblm/archive/), cached source guides (.nblm/guides/),
           and query deduplication cache (.nblm/query_cache.json) (0 RPC)
  Tier 2 : Grounded passage search (`nblm source search --json`) (0 LLM quota)
  Tier 3 : Grounded Q&A & strict claim verification (`ask`, `verify`)

Multi-Agent Bus:
  - Cross-process advisory lock on .nblm/.lock (fcntl on POSIX, msvcrt on Windows)
  - Agent attribution via --agent or $AGY_AGENT_ROLE
  - Resilient offline/rate-limit queue (.nblm/outbox.jsonl + `flush`)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import contextlib
import csv
import datetime as dt
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

try:
    import fcntl  # type: ignore[import-not-found]
except ImportError:
    fcntl = None

try:
    import msvcrt  # type: ignore[import-not-found]
except ImportError:
    msvcrt = None

_REG_LOCK = threading.Lock()
_PROFILE_OVERRIDE: str | None = None

PLUGIN = Path(__file__).resolve().parent.parent
NBLM_WRAP = str(PLUGIN / "bin" / "nblm_wrap.py")
NBLM_CDP_PY = str(PLUGIN / "bin" / "nblm_cdp.py")
NBLM_ACCOUNTS_PY = str(PLUGIN / "bin" / "nblm_accounts.py")
NBLM = NBLM_WRAP  # backward-compat alias
NBLM_CDP = NBLM_CDP_PY  # backward-compat alias
DEFAULT_REPO_URL = "https://github.com/hongphuoc6104/cache_notebookLM.git"

KIND_EMOJI = {
    "INDEX": "📇", "CHAT": "💬", "PLAN": "🗺️", "ISSUE": "❓", "BUG": "🐞",
    "DECISION": "⚖️", "EXP": "🧪", "DOC": "📘", "CODE": "💻", "REF": "📚", "NOTE": "📝",
}
KINDS = list(KIND_EMOJI)
SNAPSHOT_KINDS = {"DOC", "CODE", "REF"}
DOCS_KINDS = {"REF"}
STATUSES = ["open", "in-progress", "blocked", "resolved", "done", "accepted", "superseded", "wontfix"]
OPEN_STATUSES = {"open", "in-progress", "blocked"}

TEXT_EXT = {
    ".md", ".txt", ".py", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".sh", ".bash", ".zsh", ".js", ".jsx", ".ts", ".tsx", ".css", ".scss", ".tex", ".bib",
    ".log", ".sql", ".xml", ".rs", ".go", ".java", ".c", ".cpp", ".h", ".hpp", ".r", "",
}
CONVERTIBLE_EXT = {".docx", ".pptx", ".xlsx", ".odt", ".csv", ".tsv", ".html", ".htm", ".ipynb"}
NATIVE_BINARY_EXT = {".pdf", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".epub"}
SKIP_DIRS = {".git", ".nblm", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".mypy_cache", ".pytest_cache"}
FORBIDDEN_FILENAMES = {
    "storage_state.json", "cdp_config.json", ".env", ".env.local", ".env.production",
    ".env.development", "id_rsa", "id_ed25519", "credentials.json", "secrets.json",
}
FORBIDDEN_EXTS = {".pem", ".key", ".p12", ".pfx", ".keystore"}

MAX_APPEND = 300_000
ADD_MAX = 100_000
ROTATE_CHARS = 350_000
CACHE_TTL = 600
QUERY_CACHE_TTL = 86_400
SOURCE_SOFT_WARN = 250
SOURCE_HARD_LIMIT = 300

_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"(?i)\b(authorization:\s*bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED_BEARER]"),
    (re.compile(r"\b(__Secure-1PSID(?:TS)?|__Secure-3PSID(?:TS)?|SID|HSID|SSID|APISID|SAPISID)=[^\s;\"']+"), r"\1=[REDACTED_COOKIE]"),
]


# ------------------------------------------------------------------ utils ---
def now() -> str:
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")


def stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def slug(s: str) -> str:
    return (re.sub(r"[^\w\-]+", "-", s.strip(), flags=re.UNICODE).strip("-")[:60]) or "untitled"


def kind_label(k: str) -> str:
    return f"{KIND_EMOJI[k]} {k}"


def status_label(s: str) -> str:
    return f"status: {s}"


def current_agent(explicit: str | None = None) -> str:
    return (explicit or os.environ.get("AGY_AGENT_ROLE") or "main").strip() or "main"


def redact_secrets(text: str) -> str:
    """Strip credentials, tokens, cookies, and private keys before storage/upload."""
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def is_forbidden_file(path: Path) -> bool:
    name = path.name.lower()
    return name in FORBIDDEN_FILENAMES or path.suffix.lower() in FORBIDDEN_EXTS or name.startswith(".env.")


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:max(0, limit - 1)].rstrip() + "…"


def _acquire_file_lock(fh) -> None:
    if fcntl is not None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return
    if msvcrt is not None:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
        deadline = time.monotonic() + 60.0
        while True:
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)


def _release_file_lock(fh) -> None:
    if fcntl is not None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return
    if msvcrt is not None:
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextlib.contextmanager
def project_lock(root: Path):
    """Cross-process advisory lock protecting .nblm state and same-source writes."""
    lock_path = root / ".nblm" / ".lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as f:
        _acquire_file_lock(f)
        try:
            yield
        finally:
            _release_file_lock(f)


def _subproc_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if _PROFILE_OVERRIDE:
        env["NBLM_PROFILE"] = _PROFILE_OVERRIDE
    if extra:
        env.update(extra)
    return env


def run_cli(
    exe: str | list[str],
    args: list[str],
    stdin: str | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> str:
    cmd = [*exe, *args] if isinstance(exe, list) else [exe, *args]
    r = subprocess.run(
        cmd,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subproc_env(env),
    )
    if check and r.returncode != 0:
        label = Path(cmd[1] if len(cmd) > 1 and cmd[0] == sys.executable else cmd[0]).name
        raise RuntimeError(f"{label} {' '.join(str(a) for a in args[:3])}… failed:\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
    return r.stdout


def run(args: list[str], stdin: str | None = None, check: bool = True) -> str:
    return run_cli([sys.executable, NBLM_WRAP], ["--quiet", *args], stdin=stdin, check=check)


def run_json(args: list[str], stdin: str | None = None):
    out = run([*args, "--json"], stdin=stdin)
    idx = [i for i in (out.find("{"), out.find("[")) if i >= 0]
    if not idx:
        raise RuntimeError(f"Unexpected output: {out[:300]}")
    return json.loads(out[min(idx):])


def _load_accounts_mod():
    bin_dir = str(PLUGIN / "bin")
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    import nblm_accounts  # type: ignore[import-not-found]
    return nblm_accounts


def mask_email(email: str | None) -> str | None:
    if not email or not isinstance(email, str):
        return None
    s = email.strip()
    if not s:
        return None
    if "@" not in s:
        return s[:2] + "***" if len(s) > 2 else "***"
    local, domain = s.split("@", 1)
    if len(local) <= 1:
        masked = "*"
    elif len(local) == 2:
        masked = local[0] + "*"
    else:
        masked = f"{local[:2]}***{local[-1]}"
    return f"{masked}@{domain}"


def _active_account_info(root: Path | None = None) -> dict:
    """Return active profile, masked email (never raw email), and binding source."""
    cwd = root or Path.cwd().resolve()
    profile = "default"
    source = "fallback"
    email: str | None = None

    env_prof = (os.environ.get("NBLM_PROFILE") or "").strip()
    proj_prof = ""
    if root and (root / ".notebooklm.json").is_file():
        try:
            cfg = json.loads((root / ".notebooklm.json").read_text(encoding="utf-8"))
            acc = cfg.get("account")
            if isinstance(acc, dict):
                proj_prof = str(acc.get("profile") or "").strip()
            elif isinstance(acc, str):
                proj_prof = acc.strip()
        except Exception:
            pass

    if _PROFILE_OVERRIDE:
        profile, source = _PROFILE_OVERRIDE, "flag"
    elif env_prof:
        profile, source = env_prof, "env"
    elif proj_prof:
        profile, source = proj_prof, "project"
    else:
        try:
            acc_mod = _load_accounts_mod()
            profile = acc_mod.resolve_profile(cwd)
            source = "default" if profile else "fallback"
            profile = profile or "default"
        except Exception:
            profile, source = "default", "fallback"

    try:
        acc_mod = _load_accounts_mod()
        nb_home = acc_mod.notebooklm_home()
        acc_file = nb_home / "accounts.json"
        if acc_file.is_file():
            data = json.loads(acc_file.read_text(encoding="utf-8"))
            profiles_map = data.get("profiles") if isinstance(data, dict) else None
            if isinstance(profiles_map, dict) and profile in profiles_map:
                entry = profiles_map[profile]
                email = entry.get("email") if isinstance(entry, dict) else (entry if isinstance(entry, str) else None)
            elif isinstance(data, dict) and isinstance(data.get("accounts"), dict) and profile in data["accounts"]:
                entry = data["accounts"][profile]
                email = entry.get("email") if isinstance(entry, dict) else (entry if isinstance(entry, str) else None)
        if not email:
            for c in acc_mod.discover(include_browsers=False):
                if c.get("nblm_profile") == profile and c.get("email"):
                    email = c["email"]
                    break
    except Exception:
        pass

    return {
        "profile": profile,
        "email_masked": mask_email(email),
        "source": source,
    }


# ------------------------------------------------------- universal converter ---
def _table_md(rows: list[list[str]], max_rows: int = 300) -> str:
    if not rows:
        return "(empty table)"
    width = max(len(r) for r in rows)
    norm = [[c.replace("\n", " ").replace("|", "\\|").strip() for c in (r + [""] * (width - len(r)))] for r in rows[:max_rows]]
    lines = ["| " + " | ".join(norm[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    if len(rows) > max_rows:
        lines.append(f"\n*(Showing {max_rows} of {len(rows)} rows)*")
    return "\n".join(lines)


def _extract_docx(path: Path) -> str:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    body = root.find("w:body", ns)
    if body is None:
        return ""
    blocks: list[str] = []
    for child in body:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            txt = "".join(t.text or "" for t in child.findall(".//w:t", ns)).strip()
            if txt:
                pstyle = child.find("./w:pPr/w:pStyle", ns)
                val = (pstyle.attrib.get(f"{{{ns['w']}}}val", "") if pstyle is not None else "")
                if val.startswith("Heading") and val[-1:].isdigit():
                    blocks.append(f"{'#' * min(6, int(val[-1]))} {txt}")
                else:
                    blocks.append(txt)
        elif tag == "tbl":
            rows = []
            for tr in child.findall("./w:tr", ns):
                row = ["".join(t.text or "" for t in tc.findall(".//w:t", ns)).strip() for tc in tr.findall("./w:tc", ns)]
                rows.append(row)
            blocks.append(_table_md(rows))
    return "\n\n".join(blocks)


def _extract_pptx(path: Path) -> str:
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        slides = sorted(
            [n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)],
            key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)),
        )
        parts: list[str] = []
        for idx, sname in enumerate(slides, 1):
            sroot = ET.fromstring(zf.read(sname))
            texts = [t.text.strip() for t in sroot.findall(".//a:t", ns) if t.text and t.text.strip()]
            note_name = f"ppt/notesSlides/notesSlide{idx}.xml"
            notes = ""
            if note_name in zf.namelist():
                nroot = ET.fromstring(zf.read(note_name))
                ntexts = [t.text.strip() for t in nroot.findall(".//a:t", ns) if t.text and t.text.strip()]
                if ntexts:
                    notes = "\n\n**Speaker Notes:** " + " ".join(ntexts)
            parts.append(f"## Slide {idx}\n\n" + "\n".join(texts) + notes)
    return "\n\n".join(parts)


def _col_idx(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha())
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch.upper()) - 64)
    return max(0, idx - 1)


def _extract_xlsx(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")) for si in sroot]
        sheets = sorted([n for n in zf.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)])
        out: list[str] = []
        for sname in sheets:
            root = ET.fromstring(zf.read(sname))
            rows: list[list[str]] = []
            for row_el in root.iter():
                if not row_el.tag.endswith("}row"):
                    continue
                row: list[str] = []
                for c in row_el:
                    if not c.tag.endswith("}c"):
                        continue
                    ci = _col_idx(c.attrib.get("r", "A1"))
                    while len(row) <= ci:
                        row.append("")
                    ctype = c.attrib.get("t", "")
                    val_el = next((x for x in c if x.tag.endswith("}v")), None)
                    val = val_el.text if val_el is not None and val_el.text is not None else ""
                    if ctype == "s" and val.isdigit():
                        val = shared[int(val)] if int(val) < len(shared) else val
                    elif ctype == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter() if x.tag.endswith("}t"))
                    row[ci] = val
                if any(cell.strip() for cell in row):
                    rows.append(row)
            out.append(f"## {Path(sname).stem} ({len(rows)} rows)\n\n" + _table_md(rows))
    return "\n\n".join(out)


def _extract_odt(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("content.xml"))
    paras = ["".join(el.itertext()).strip() for el in root.iter() if el.tag.endswith(("}p", "}h"))]
    return "\n\n".join(p for p in paras if p)


def _extract_csv(path: Path, delim: str) -> str:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        rows = list(csv.reader(f, delimiter=delim))
    header_info = f"# Table: {path.name} ({len(rows)} rows)\n\n"
    return header_info + _table_md(rows)


def _extract_json_summary(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    ext = path.suffix.lower()
    if len(raw) <= 150_000:
        return raw
    lines = [f"# Dataset Summary: {path.name}", f"- File size: {len(raw):,} chars"]
    if ext == ".jsonl":
        recs = [ln for ln in raw.splitlines() if ln.strip()]
        lines.append(f"- Total JSONL records: {len(recs):,}")
        keys = set()
        for ln in recs[:20]:
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    keys.update(obj.keys())
            except Exception:
                pass
        if keys:
            lines.append(f"- Sample keys: {', '.join(sorted(keys)[:40])}")
        lines.append("\n## First 10 records\n```json\n" + "\n".join(recs[:10]) + "\n```")
        if len(recs) > 10:
            lines.append("\n## Last 5 records\n```json\n" + "\n".join(recs[-5:]) + "\n```")
    else:
        try:
            obj = json.loads(raw)
            if isinstance(obj, list):
                lines.append(f"- Top-level JSON array length: {len(obj):,}")
                lines.append("\n## Sample (first 5 items)\n```json\n" + json.dumps(obj[:5], indent=2, ensure_ascii=False)[:40000] + "\n```")
            elif isinstance(obj, dict):
                lines.append(f"- Top-level keys ({len(obj)}): {', '.join(list(obj.keys())[:50])}")
                lines.append("\n## Excerpt\n```json\n" + json.dumps(obj, indent=2, ensure_ascii=False)[:60000] + "\n```")
        except Exception:
            lines.append("\n## Excerpt\n" + raw[:60000])
    return "\n".join(lines)


def _extract_html(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    try:
        from markdownify import markdownify as md
        cleaned = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", "", raw, flags=re.I)
        return md(cleaned, heading_style="ATX").strip()
    except Exception:
        cleaned = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", raw, flags=re.I)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        return re.sub(r"\s+", " ", html_lib.unescape(cleaned)).strip()


def _extract_ipynb(path: Path) -> str:
    nbj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    chunks: list[str] = []
    for idx, c in enumerate(nbj.get("cells", []), 1):
        ctype = c.get("cell_type", "code")
        src = "".join(c.get("source", []))
        if not src.strip():
            continue
        block = f"### Cell {idx} [{ctype}]\n{src}"
        outs = []
        for o in c.get("outputs", []):
            if o.get("output_type") == "stream":
                outs.append("".join(o.get("text", [])))
            elif o.get("output_type") in ("execute_result", "display_data"):
                txt = (o.get("data") or {}).get("text/plain")
                if txt:
                    outs.append("".join(txt) if isinstance(txt, list) else str(txt))
            elif o.get("output_type") == "error":
                outs.append(f"{o.get('ename')}: {o.get('evalue')}")
        if outs:
            block += "\n\n**Output:**\n```\n" + _clip("\n".join(outs), 2000) + "\n```"
        chunks.append(block)
    return "\n\n".join(chunks)


def convert_file_to_text(path: Path) -> str:
    """Convert any supported document, code, notebook, or structured data file into clean text/Markdown."""
    if is_forbidden_file(path):
        raise RuntimeError(f"Refusing to read secret/sensitive file: {path.name}")
    ext = path.suffix.lower()
    if ext == ".docx":
        return _extract_docx(path)
    if ext == ".pptx":
        return _extract_pptx(path)
    if ext == ".xlsx":
        return _extract_xlsx(path)
    if ext == ".odt":
        return _extract_odt(path)
    if ext == ".csv":
        return _extract_csv(path, ",")
    if ext == ".tsv":
        return _extract_csv(path, "\t")
    if ext in (".json", ".jsonl"):
        return _extract_json_summary(path)
    if ext in (".html", ".htm"):
        return _extract_html(path)
    if ext == ".ipynb":
        return _extract_ipynb(path)
    return path.read_text(encoding="utf-8", errors="replace")


def _iter_bundle_files(root_dir: Path) -> list[Path]:
    """List text/convertible files in a directory, respecting .gitignore when inside a git repo."""
    if (root_dir / ".git").exists() or subprocess.run(
        ["git", "-C", str(root_dir), "rev-parse", "--is-inside-work-tree"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).returncode == 0:
        r = subprocess.run(
            ["git", "-C", str(root_dir), "ls-files", "--cached", "--others", "--exclude-standard"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode == 0:
            files = []
            for rel in sorted(r.stdout.splitlines()):
                fp = root_dir / rel
                if fp.is_file() and not any(p in SKIP_DIRS for p in fp.relative_to(root_dir).parts) and not is_forbidden_file(fp):
                    if fp.suffix.lower() in (TEXT_EXT | CONVERTIBLE_EXT) and fp.stat().st_size < 2_000_000:
                        files.append(fp)
            return files
    files = []
    for fp in sorted(root_dir.rglob("*")):
        if not fp.is_file():
            continue
        if any(p in SKIP_DIRS for p in fp.relative_to(root_dir).parts):
            continue
        if is_forbidden_file(fp):
            continue
        if fp.suffix.lower() in (TEXT_EXT | CONVERTIBLE_EXT) and fp.stat().st_size < 2_000_000:
            files.append(fp)
    return files


# --------------------------------------------------------------- project ---
class Project:
    def __init__(self, root: Path, cfg: dict):
        self.root, self.cfg = root, cfg
        nbs = cfg.get("notebooks") or {}
        if not nbs and cfg.get("notebook_id"):
            nbs = {"memory": {"id": cfg["notebook_id"]}, "docs": {"id": cfg["notebook_id"]}}
        self.nbs = nbs
        self.nblm_dir = root / ".nblm"
        self.reg_path = self.nblm_dir / "registry.json"
        self.qcache_path = self.nblm_dir / "query_cache.json"
        self.outbox_path = self.nblm_dir / "outbox.jsonl"
        self.guides_dir = self.nblm_dir / "guides"
        self.reg = json.loads(self.reg_path.read_text(encoding="utf-8")) if self.reg_path.exists() else {}
        self.reg.setdefault("notebooks", {})
        self.reg.setdefault("items", {})

    @staticmethod
    def find() -> "Project":
        d = Path.cwd().resolve()
        for p in [d, *d.parents]:
            f = p / ".notebooklm.json"
            if f.exists():
                return Project(p, json.loads(f.read_text(encoding="utf-8")))
        raise SystemExit("No .notebooklm.json found (run `nblm-memory bootstrap` in the project root).")

    def save_reg(self):
        self.nblm_dir.mkdir(parents=True, exist_ok=True)
        with _REG_LOCK:
            tmp = self.reg_path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(self.reg, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.reg_path)

    def nb_for(self, kind: str) -> str:
        return self.nbs["docs" if kind in DOCS_KINDS else "memory"]["id"]

    def nbreg(self, nb: str) -> dict:
        return self.reg["notebooks"].setdefault(nb, {"fetched": 0, "sources": {}, "labels": {}})

    # ---- query cache (4-tier optimization)
    def _load_qcache(self) -> dict:
        try:
            return json.loads(self.qcache_path.read_text(encoding="utf-8")) if self.qcache_path.exists() else {}
        except Exception:
            return {}

    def _save_qcache(self, data: dict):
        self.nblm_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.qcache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.qcache_path)

    def qcache_get(self, key: str) -> str | None:
        qc = self._load_qcache()
        ent = qc.get(key)
        if not ent:
            return None
        if time.time() - ent.get("ts", 0) > QUERY_CACHE_TTL:
            return None
        return ent.get("answer")

    def qcache_set(self, key: str, nb: str, answer: str):
        qc = self._load_qcache()
        qc[key] = {"ts": time.time(), "nb": nb, "answer": answer}
        if len(qc) > 200:
            qc = dict(sorted(qc.items(), key=lambda kv: kv[1].get("ts", 0))[-200:])
        self._save_qcache(qc)

    def invalidate_qcache(self, nb: str | None = None):
        if not self.qcache_path.exists():
            return
        qc = self._load_qcache()
        if nb is None:
            qc = {}
        else:
            qc = {k: v for k, v in qc.items() if v.get("nb") != nb}
        self._save_qcache(qc)

    # ---- outbox queue
    def queue_outbox(self, op: dict):
        self.nblm_dir.mkdir(parents=True, exist_ok=True)
        with self.outbox_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(op, ensure_ascii=False) + "\n")

    def outbox_count(self) -> int:
        if not self.outbox_path.exists():
            return 0
        return sum(1 for ln in self.outbox_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())

    # ---- sources cache
    def sources(self, nb: str, refresh: bool = False) -> dict:
        r = self.nbreg(nb)
        if refresh or time.time() - r.get("fetched", 0) > CACHE_TTL:
            rows = run_json(["source", "list", "-n", nb])["sources"]
            r["sources"] = {s["id"]: {"title": s["title"], "status": s["status"], "type": s.get("type")}
                            for s in rows}
            r["fetched"] = time.time()
            for sid in list(self.reg["items"]):
                if self.reg["items"][sid].get("nb") == nb and sid not in r["sources"]:
                    del self.reg["items"][sid]
            self.save_reg()
        return r["sources"]

    def by_title(self, nb: str, title: str) -> str | None:
        for attempt in (0, 1):
            for sid, s in self.sources(nb, refresh=attempt == 1).items():
                if s["title"] == title:
                    return sid
            if time.time() - self.nbreg(nb).get("fetched", 0) < 30:
                break
        return None

    def remember(self, nb: str, sid: str, title: str, kind: str, chars: int | None = None, **kw):
        self.nbreg(nb)["sources"][sid] = {"title": title, "status": "processing", "type": "text"}
        it = self.reg["items"].setdefault(sid, {})
        it.update({"nb": nb, "title": title, "kind": kind, "updated": now(), **{k: v for k, v in kw.items() if v is not None}})
        if chars is not None:
            it["chars"] = chars
        self.save_reg()

    def forget(self, nb: str, sid: str):
        self.nbreg(nb)["sources"].pop(sid, None)
        self.reg["items"].pop(sid, None)
        self.save_reg()

    # ---- labels
    def labels(self, nb: str, refresh: bool = False) -> dict:
        r = self.nbreg(nb)
        if refresh or not r.get("labels_fetched"):
            data = run_json(["label", "list", "-n", nb])
            r["labels"] = {l["name"]: {"id": l["id"], "members": l.get("source_ids", [])} for l in data["labels"]}
            r["labels_fetched"] = time.time()
            self.save_reg()
        return r["labels"]

    def ensure_label(self, nb: str, name: str, emoji: str | None = None) -> str:
        labs = self.labels(nb)
        if name not in labs:
            args = ["label", "create", name, "-n", nb] + (["--emoji", emoji] if emoji else [])
            d = run_json(args)
            labs[name] = {"id": d["id"], "members": []}
            self.save_reg()
        return labs[name]["id"]

    def tag(self, nb: str, sid: str, kind: str, status: str | None):
        lid = self.ensure_label(nb, kind_label(kind))
        run(["label", "add", lid, sid, "-n", nb])
        if status:
            self.set_status(nb, sid, status)

    def set_status(self, nb: str, sid: str, status: str):
        labs = self.labels(nb)
        for name, l in labs.items():
            if name.startswith("status: ") and name != status_label(status) and sid in l["members"]:
                run(["label", "remove", l["id"], sid, "-n", nb])
                l["members"].remove(sid)
        lid = self.ensure_label(nb, status_label(status))
        run(["label", "add", lid, sid, "-n", nb])
        labs[status_label(status)]["members"].append(sid)
        self.reg["items"].setdefault(sid, {})["status"] = status
        self.save_reg()

    # ---- primitive writes
    def add_text(self, nb: str, title: str, text: str) -> str:
        first, rest = text[:ADD_MAX], text[ADD_MAX:]
        d = run_json(["source", "add", first, "--type", "text", "--title", title, "-n", nb, "--timeout", "120"])
        sid = (d.get("source") or d).get("id") or self.by_title(nb, title)
        for i in range(0, len(rest), MAX_APPEND):
            run(["source", "append", sid, "-n", nb, "-"], stdin=rest[i:i + MAX_APPEND])
        self.invalidate_qcache(nb)
        return sid

    def append(self, nb: str, sid: str, text: str):
        for i in range(0, len(text), MAX_APPEND):
            run(["source", "append", sid, "-n", nb, "-"], stdin=text[i:i + MAX_APPEND])
        self.invalidate_qcache(nb)

    def fulltext(self, nb: str, sid: str) -> str:
        return run(["source", "fulltext", sid, "-n", nb])

    def chars_of(self, nb: str, sid: str) -> int:
        it = self.reg["items"].setdefault(sid, {})
        if "chars" not in it:
            try:
                it["chars"] = len(self.fulltext(nb, sid))
            except Exception:
                it["chars"] = 0
            self.save_reg()
        return it["chars"]

    def cache_guide(self, nb: str, sid: str, title: str) -> Path | None:
        try:
            g = run_json(["source", "guide", sid, "-n", nb])
        except Exception:
            return None
        self.guides_dir.mkdir(parents=True, exist_ok=True)
        gp = self.guides_dir / f"{sid}.json"
        payload = {"id": sid, "nb": nb, "title": title, "cached_at": now(), "guide": g}
        gp.write_text(json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")
        return gp

    # ---- local mirror + index + brief cache
    def mirror(self, kind: str, title: str, body: str, sub: str = "", replace: bool = False) -> Path:
        p = self.nblm_dir / "archive" / kind / sub / f"{dt.date.today()}_{slug(title)}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if replace else "a"
        with p.open(mode, encoding="utf-8") as f:
            f.write(body.rstrip() + "\n")
        return p

    def build_brief(self, max_chars: int = 3500) -> Path:
        """Synthesize compact local context cache .nblm/brief.md from local files (0 RPCs)."""
        self.nblm_dir.mkdir(parents=True, exist_ok=True)
        archive = self.nblm_dir / "archive"
        sections: list[str] = []

        mem_id = (self.nbs.get("memory") or {}).get("id", "")
        docs_id = (self.nbs.get("docs") or {}).get("id", "")
        mem_srcs = self.nbreg(mem_id).get("sources", {}) if mem_id else {}
        docs_srcs = self.nbreg(docs_id).get("sources", {}) if docs_id else {}

        warnings: list[str] = []
        if len(mem_srcs) >= SOURCE_SOFT_WARN:
            warnings.append(f"Memory notebook at {len(mem_srcs)}/{SOURCE_HARD_LIMIT} sources — run `nblm-memory compact --apply`")
        if len(docs_srcs) >= SOURCE_SOFT_WARN:
            warnings.append(f"Docs notebook at {len(docs_srcs)}/{SOURCE_HARD_LIMIT} sources — consider consolidating references")
        ob = self.outbox_count()
        if ob:
            warnings.append(f"{ob} pending item(s) in `.nblm/outbox.jsonl` — run `nblm-memory flush`")
        if warnings:
            sections.append("> [!WARNING]\n> " + " | ".join(warnings))

        core_path = self.nblm_dir / "brief_core.md"
        if core_path.exists():
            core = core_path.read_text(encoding="utf-8", errors="replace").strip()
            if core:
                sections.append("## Core Context\n" + _clip(core, 1500))

        open_rows = []
        for sid, it in self.reg.get("items", {}).items():
            st = it.get("status")
            if st in OPEN_STATUSES and (not mem_srcs or sid in mem_srcs):
                title = mem_srcs.get(sid, {}).get("title") or it.get("title", "?")
                upd = (it.get("updated") or "")[:10]
                open_rows.append((STATUSES.index(st), title, st, upd))
        if open_rows:
            lines = [f"- [{st}] {title}" + (f" ({upd})" if upd else "")
                     for _, title, st, upd in sorted(open_rows)[:12]]
            sections.append("## Open / Active Items\n" + "\n".join(lines))

        dec_lines = _summarize_archive_kind(archive / "DECISION", limit=5, line_cap=180)
        if dec_lines:
            sections.append("## Key Decisions\n" + "\n".join(dec_lines))

        ne_files = sorted(
            [p for k in ("EXP", "NOTE") for p in (archive / k).glob("*.md") if p.is_file()],
            key=lambda p: p.stat().st_mtime, reverse=True,
        )[:5]
        ne_lines = [l for l in (_summarize_archive_file(p, line_cap=180) for p in ne_files) if l]
        if ne_lines:
            sections.append("## Latest Notes & Experiments\n" + "\n".join(ne_lines))

        chat_files = sorted(
            [p for p in (archive / "CHAT").glob("*.md") if p.is_file()],
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
        sess_lines: list[str] = []
        for cf_path in chat_files:
            txt = cf_path.read_text(encoding="utf-8", errors="replace")
            chunks = re.split(r"(?=^### Session )", txt, flags=re.M)
            for ch in reversed([c.strip() for c in chunks if c.strip().startswith("### Session ")]):
                first_line, _, rest = ch.partition("\n")
                summary = " ".join(l.strip() for l in rest.splitlines() if l.strip() and not l.strip().startswith("---"))
                sess_lines.append(f"- {first_line[4:].strip()}: {_clip(summary, 220)}")
                if len(sess_lines) >= 3:
                    break
            if len(sess_lines) >= 3:
                break
        if sess_lines:
            sections.append("## Recent Sessions (last 3)\n" + "\n".join(sess_lines))

        header_txt = (
            f"# Project Context Cache — {self.cfg.get('project', self.root.name)}\n"
            f"Updated: {now()} | Memory: {mem_id[:8] or 'offline'} ({len(mem_srcs)}/{SOURCE_HARD_LIMIT}) | "
            f"Docs: {docs_id[:8] or 'offline'} ({len(docs_srcs)}/{SOURCE_HARD_LIMIT})\n"
        )
        body = header_txt + "\n" + "\n\n".join(sections) + "\n"
        if len(body) > max_chars:
            body = body[:max_chars - 16].rstrip() + "\n...(truncated)\n"
        brief_path = self.nblm_dir / "brief.md"
        tmp = brief_path.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(brief_path)
        return brief_path

    def index_line(self, line: str):
        nb = self.nbs["memory"]["id"]
        title = f"[INDEX] Log {dt.date.today():%Y-%m}"
        sid = self.by_title(nb, title)
        entry = f"- {now()} | {line}\n"
        if sid:
            self.append(nb, sid, entry)
        else:
            sid = self.add_text(nb, title, f"# {title}\n\nChronological log of every memory save.\n\n{entry}")
            self.remember(nb, sid, title, "INDEX")
            self.tag(nb, sid, "INDEX", None)


def _summarize_archive_file(path: Path, line_cap: int = 180) -> str:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    title = path.stem
    body_lines: list[str] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith("# "):
            title = s[2:].strip()
            continue
        if s.startswith(("- Project:", "- Kind:", "- Created:", "- Status:", "- Tags:", "- Origin:", "- Agent:", "---", "## Update ")):
            continue
        body_lines.append(s)
        if sum(len(x) for x in body_lines) >= line_cap:
            break
    summary = _clip(" ".join(body_lines), line_cap)
    return f"- {title}: {summary}" if summary else f"- {title}"


def _summarize_archive_kind(kind_dir: Path, limit: int = 5, line_cap: int = 180) -> list[str]:
    if not kind_dir.exists():
        return []
    files = sorted([p for p in kind_dir.glob("*.md") if p.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [_summarize_archive_file(p, line_cap=line_cap) for p in files]


# --------------------------------------------------------------- helpers ---
def header(p: Project, kind: str, title: str, tags: list[str], origin: str | None, status: str | None, agent: str | None = None) -> str:
    lines = [f"# [{kind}] {title}", "", f"- Project: {p.cfg.get('project', '')}", f"- Kind: {kind}", f"- Created: {now()}"]
    if agent:
        lines.append(f"- Agent: {agent}")
    if status:
        lines.append(f"- Status: {status}")
    if tags:
        lines.append(f"- Tags: {', '.join(tags)}")
    if origin:
        lines.append(f"- Origin: {origin}")
    return "\n".join(lines) + "\n\n"


def update_block(body: str, status: str | None, agent: str | None = None) -> str:
    st = f" — status: {status}" if status else ""
    ag = f" (by {agent})" if agent and agent != "main" else ""
    return f"\n\n---\n## Update {now()}{ag}{st}\n\n{body.strip()}\n"


def read_input(a) -> tuple[str, str | None]:
    if getattr(a, "file", None):
        p = Path(a.file).expanduser().resolve()
        if p.is_dir():
            parts = []
            for f in _iter_bundle_files(p):
                parts.append(f"\n\n===== FILE: {f.relative_to(p)} =====\n\n" + convert_file_to_text(f))
            return redact_secrets("".join(parts)), str(p)
        return redact_secrets(convert_file_to_text(p)), str(p)
    if getattr(a, "text", None) and a.text != "-":
        return redact_secrets(a.text), None
    return redact_secrets(sys.stdin.read()), None


def next_part_title(p: Project, nb: str, base: str) -> tuple[str, str | None]:
    srcs = p.sources(nb)
    parts = {s["title"]: sid for sid, s in srcs.items()
             if s["title"] == base or s["title"].startswith(base + " (part ")}
    if not parts:
        return base, None

    def num(t):
        m = re.search(r"\(part (\d+)\)$", t)
        return int(m.group(1)) if m else 1

    t = max(parts, key=num)
    return t, parts[t]


INDEX_TEMPLATE = """# [INDEX] Project Memory Index

Project: {project}
Memory notebook: {mem_title} ({mem})
Docs notebook (references only): {docs_title} ({docs})
Initialized: {ts}

## Purpose
Long-term memory of the project: conversation history, transcripts, plans, issues, bugs,
decisions, experiment results, project docs and code snapshots. Scientific/technical references
live in the docs notebook. Agents MUST check `.nblm/brief.md` / `recall` before starting
and save back after.

## Source naming convention (title prefix) + labels
- [INDEX]    this file + monthly "[INDEX] Log YYYY-MM"
- [CHAT]     conversation summaries & transcripts (auto "(part N)")
- [PLAN]     plans / roadmaps (status label)
- [ISSUE]    open problems / questions / blockers (status label)
- [BUG]      errors: symptom, traceback, root cause, fix (status label)
- [DECISION] design / methodology decisions + rationale (ADR)
- [EXP]      experiment configs + quantitative results
- [DOC]      project docs & architecture snapshots (snapshot)
- [CODE]     code snapshots (snapshot)
- [NOTE]     anything else
- [REF]      references -> stored in the DOCS notebook (snapshot)
"""


def resolve_nb(key: str) -> dict:
    hits = [n for n in run_json(["list"])["notebooks"] if n["id"].startswith(key) or n.get("title") == key]
    if len(hits) != 1:
        raise SystemExit(f"Notebook {key!r} matched {len(hits)} notebooks")
    return {"id": hits[0]["id"], "title": hits[0]["title"]}


def find_or_create_nb(title: str) -> dict:
    nbs = run_json(["list"])["notebooks"]
    for n in nbs:
        if n.get("title") == title:
            return {"id": n["id"], "title": n["title"]}
    d = run_json(["create", title])["notebook"]
    return {"id": d["id"], "title": d["title"]}


# --------------------------------------------------------------- commands ---
def cmd_init(a):
    root = Path.cwd().resolve()
    f = root / ".notebooklm.json"
    old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    if a.create_memory:
        d = run_json(["create", a.create_memory])["notebook"]
        mem = {"id": d["id"], "title": d["title"]}
    elif a.memory:
        mem = resolve_nb(a.memory)
    else:
        mem = (old.get("notebooks") or {}).get("memory")
    docs = resolve_nb(a.docs) if a.docs else (old.get("notebooks") or {}).get("docs")
    if not mem or not docs:
        raise SystemExit("Need --memory/--create-memory and --docs (first init).")
    cfg = {"version": 2, "project": a.project or old.get("project") or root.name,
           "notebooks": {"memory": mem, "docs": docs}, "created": old.get("created", now()), "updated": now()}
    if old.get("account"):
        cfg["account"] = old["account"]
    f.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    p = Project(root, cfg)
    nb = mem["id"]
    title = "[INDEX] Project Memory Index"
    txt = INDEX_TEMPLATE.format(project=cfg["project"], mem_title=mem["title"], mem=mem["id"],
                                docs_title=docs["title"], docs=docs["id"], ts=now())
    sid = p.by_title(nb, title)
    if sid:
        run(["source", "delete", sid, "-n", nb, "-y"])
        p.forget(nb, sid)
    sid = p.add_text(nb, title, txt)
    p.remember(nb, sid, title, "INDEX", len(txt))
    p.tag(nb, sid, "INDEX", None)
    p.build_brief()
    print(json.dumps(cfg, indent=2, ensure_ascii=False))


def _ensure_gitignore(root: Path):
    if not (root / ".git").exists():
        return
    gi = root / ".gitignore"
    entries = [".nblm/toolkit/", ".nblm/.lock", ".nblm/query_cache.json", ".nblm/outbox.jsonl"]
    existing = gi.read_text(encoding="utf-8", errors="replace") if gi.exists() else ""
    existing_lines = {ln.strip() for ln in existing.splitlines()}
    missing = [e for e in entries if e not in existing_lines]
    if missing:
        prefix = "\n# NotebookLM toolkit & runtime cache\n" if "# NotebookLM" not in existing else "\n"
        with gi.open("a", encoding="utf-8") as f:
            if existing and not existing.endswith("\n"):
                f.write("\n")
            f.write(prefix + "\n".join(missing) + "\n")


def _rmtree_safe(path: Path) -> None:
    def _on_err(func, p, _exc):
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_on_err)
    else:
        shutil.rmtree(path, onerror=_on_err)


def _sync_toolkit_repo(root: Path, repo_url: str) -> str:
    tk = root / ".nblm" / "toolkit"
    tk.parent.mkdir(parents=True, exist_ok=True)
    if (tk / ".git").exists():
        r = subprocess.run(
            ["git", "-C", str(tk), "pull", "--ff-only", "--quiet"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        return "updated" if r.returncode == 0 else f"kept ({r.stderr.strip()[:120]})"
    if tk.exists():
        _rmtree_safe(tk)
    cmd = ["git", "clone", "--depth", "1"]
    if (PLUGIN / ".git").exists():
        cmd += ["--reference-if-able", str(PLUGIN)]
    cmd += [repo_url, str(tk)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        if (PLUGIN / ".git").exists():
            subprocess.run(["git", "clone", "--depth", "1", str(PLUGIN), str(tk)], check=True)
            subprocess.run(["git", "-C", str(tk), "remote", "set-url", "origin", repo_url], check=True)
            return "cloned-local-ref"
        raise RuntimeError(f"git clone failed: {r.stderr.strip()}")
    return "cloned"


def _resolve_bootstrap_account(root: Path, old_cfg: dict, account_arg: str | None) -> str:
    """Resolve account profile for bootstrap; exit 3 with candidates JSON when user must choose."""
    existing = None
    acc_cfg = old_cfg.get("account")
    if isinstance(acc_cfg, dict):
        existing = str(acc_cfg.get("profile") or "").strip() or None
    elif isinstance(acc_cfg, str):
        existing = acc_cfg.strip() or None

    try:
        acc_mod = _load_accounts_mod()
    except Exception:
        return account_arg or existing or (os.environ.get("NBLM_PROFILE") or "").strip() or "default"

    if account_arg:
        query = account_arg.strip()
        cands = acc_mod.discover(include_browsers=False)
        for c in cands:
            if c.get("nblm_profile") == query or c.get("id") == query:
                return c.get("nblm_profile") or query
        email_matches = [
            c for c in cands
            if c.get("email") and str(c["email"]).strip().lower() == query.lower() and c.get("nblm_profile")
        ]
        if len(email_matches) == 1:
            return str(email_matches[0]["nblm_profile"])
        if len(email_matches) > 1:
            hint = (
                f"Multiple profiles match {query!r}. Ask the user which profile to use, "
                "then re-run `nblm-memory bootstrap --account <profile>`."
            )
            print(json.dumps({"needs_selection": True, "hint": hint, "candidates": email_matches}, indent=2, ensure_ascii=False))
            print(hint, file=sys.stderr)
            raise SystemExit(3)
        if "@" in query:
            browser_cands = [
                c for c in acc_mod.discover(include_browsers=True)
                if c.get("email") and str(c["email"]).strip().lower() == query.lower()
            ]
            if browser_cands:
                cid = browser_cands[0].get("id")
                raise SystemExit(
                    f"Account {query!r} found in browser ({cid}) but not yet imported as a NotebookLM profile. "
                    f"Run `nblm-memory account add --from-browser {cid} --name <profile>` first."
                )
            raise SystemExit(f"Account {query!r} not found. Run `nblm-memory account discover --json` to list accounts.")
        if cands:
            raise SystemExit(f"Profile {query!r} not found. Run `nblm-memory account discover --json` to list accounts.")
        return query

    if existing:
        return existing

    env_prof = (os.environ.get("NBLM_PROFILE") or "").strip()
    if env_prof:
        return env_prof

    cands = acc_mod.discover(include_browsers=False)
    auth_cands = [c for c in cands if c.get("authenticated")]
    if len(auth_cands) > 1:
        hint = (
            "Multiple authenticated NotebookLM accounts found. Ask the user which account to use, "
            "then re-run `nblm-memory bootstrap --account <profile|email>`."
        )
        print(json.dumps({"needs_selection": True, "hint": hint, "candidates": auth_cands}, indent=2, ensure_ascii=False))
        print(hint, file=sys.stderr)
        raise SystemExit(3)
    if len(auth_cands) == 1:
        return str(auth_cands[0].get("nblm_profile") or "default")
    return acc_mod.resolve_profile(root) or "default"


def cmd_bootstrap(a):
    global _PROFILE_OVERRIDE
    root = Path.cwd().resolve()
    proj = a.project or root.name
    cfg_path = root / ".notebooklm.json"
    old = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}

    selected_profile = _resolve_bootstrap_account(root, old, getattr(a, "account", None))

    tk_state = _sync_toolkit_repo(root, a.repo_url)
    _ensure_gitignore(root)

    nbs = old.get("notebooks") or {}
    mem = nbs.get("memory")
    docs = nbs.get("docs")

    prev_override = _PROFILE_OVERRIDE
    _PROFILE_OVERRIDE = selected_profile
    try:
        if not a.offline_only:
            if a.create_memory:
                mem = find_or_create_nb(a.create_memory)
            elif a.memory:
                mem = resolve_nb(a.memory)
            elif not mem:
                mem = find_or_create_nb(f"{proj} – Project Memory")

            if a.create_docs:
                docs = find_or_create_nb(a.create_docs)
            elif a.docs:
                docs = resolve_nb(a.docs)
            elif not docs:
                docs = find_or_create_nb(f"{proj} – Docs & References")

        cfg = {
            "version": 2,
            "project": proj,
            "toolkit_repo": a.repo_url,
            "account": {"profile": selected_profile},
            "notebooks": {"memory": mem or {"id": "", "title": f"{proj} – Project Memory"},
                          "docs": docs or {"id": "", "title": f"{proj} – Docs & References"}},
            "created": old.get("created", now()),
            "updated": now(),
        }
        cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            _load_accounts_mod().bind_project(root, selected_profile)
        except Exception:
            pass
        p = Project(root, cfg)

        core_path = p.nblm_dir / "brief_core.md"
        if not core_path.exists():
            core_path.write_text(
                f"- **Project**: {proj}\n"
                f"- **Goal**: (Update via `nblm-memory brief --set-core \"...\"`)\n"
                f"- **Workspace**: `{root}`\n",
                encoding="utf-8",
            )

        col_status = "skipped"
        if not a.offline_only and mem and docs:
            nb_mem = mem["id"]
            if not p.by_title(nb_mem, "[INDEX] Project Memory Index"):
                txt = INDEX_TEMPLATE.format(project=proj, mem_title=mem["title"], mem=mem["id"],
                                            docs_title=docs["title"], docs=docs["id"], ts=now())
                sid = p.add_text(nb_mem, "[INDEX] Project Memory Index", txt)
                p.remember(nb_mem, sid, "[INDEX] Project Memory Index", "INDEX", len(txt))
                p.tag(nb_mem, sid, "INDEX", None)
            if a.collection:
                try:
                    cols = run_json(["collection", "list"])
                    clist = cols if isinstance(cols, list) else cols.get("collections", [])
                    cid = next((c["id"] for c in clist if c.get("name") == a.collection), None)
                    if not cid:
                        try:
                            created = run_json(["collection", "create", a.collection])
                            cid = (created.get("collection") or created).get("id")
                        except Exception:
                            cols2 = run_json(["collection", "list"])
                            clist2 = cols2 if isinstance(cols2, list) else cols2.get("collections", [])
                            cid = next((c["id"] for c in clist2 if c.get("name") == a.collection), None)
                    if cid:
                        run(["collection", "add", cid, mem["id"], docs["id"]])
                        col_status = f"added to '{a.collection}'"
                except Exception as e:
                    col_status = f"warn: {e}"
            if not a.no_persona:
                try:
                    run(["configure", "-n", mem["id"], "--persona",
                         f"You are the Senior Architect and Historian for project {proj}. Answer concisely from project logs, plans, ADRs, bugs, and experiments, citing exact dates and [N] sources."])
                    run(["configure", "-n", docs["id"], "--persona",
                         f"You are a Strict Technical & Scientific Verifier for {proj}. Answer strictly from uploaded reference documents with inline [N] citations, exact metrics, and explicitly flag any unsupported claims."])
                except Exception as e:
                    print(f"[warn] configure persona: {e}", file=sys.stderr)

        brief = p.build_brief()
        print(json.dumps({
            "project": proj,
            "account": {"profile": selected_profile},
            "toolkit": tk_state,
            "collection": col_status,
            "memory": cfg["notebooks"]["memory"],
            "docs": cfg["notebooks"]["docs"],
            "brief": str(brief),
        }, indent=2, ensure_ascii=False))
    finally:
        _PROFILE_OVERRIDE = prev_override


def _save_sync(p: Project, kind: str, title_in: str, body: str | None, file_path: str | None,
               tags: list[str], status: str | None, replace_flag: bool, append_flag: bool,
               agent: str, origin: str | None = None, binary: bool = False) -> dict:
    nb = p.nb_for(kind)
    base = f"[{kind}] {title_in}".strip()
    snapshot = (kind in SNAPSHOT_KINDS and not append_flag) or replace_flag

    if not binary:
        body = redact_secrets(body or "")
        if not body.strip():
            raise SystemExit("Empty content.")

    with project_lock(p.root):
        try:
            sid = p.by_title(nb, base)
            title = base
            if not snapshot and sid is not None:
                title, sid = next_part_title(p, nb, base)

            if snapshot and sid:
                try:
                    old = p.fulltext(nb, sid)
                    p.mirror(kind, title_in, old, sub=f"versions/{stamp()}", replace=True)
                except Exception as e:
                    print(f"[warn] could not archive old version: {e}", file=sys.stderr)
                run(["source", "delete", sid, "-n", nb, "-y"])
                p.forget(nb, sid)
                sid = None

            if binary and file_path:
                d = run_json(["source", "add", str(Path(file_path).resolve()), "--type", "file", "--title", base,
                              "-n", nb, "--timeout", "300"])
                sid = (d.get("source") or d).get("id") or p.by_title(nb, base)
                p.remember(nb, sid, base, kind, None, status=status)
                mode, chars, local = "file-uploaded", Path(file_path).stat().st_size, file_path
                p.invalidate_qcache(nb)
            else:
                assert body is not None
                if sid:
                    block = update_block(body, status, agent=agent)
                    if p.chars_of(nb, sid) + len(block) > ROTATE_CHARS:
                        m = re.search(r"\(part (\d+)\)$", title)
                        title = f"{base} (part {int(m.group(1)) + 1 if m else 2})"
                        doc = header(p, kind, title.split("] ", 1)[1], tags, origin, status, agent=agent) + \
                            f"Continuation of \"{base}\".\n\n" + body
                        sid = p.add_text(nb, title, doc)
                        p.remember(nb, sid, title, kind, len(doc), status=status)
                        mode = "rotated"
                    else:
                        p.append(nb, sid, block)
                        p.reg["items"][sid]["chars"] = p.chars_of(nb, sid) + len(block)
                        p.reg["items"][sid]["updated"] = now()
                        p.save_reg()
                        mode = "appended"
                    local = p.mirror(kind, title_in, block)
                else:
                    doc = header(p, kind, title_in, tags, origin, status, agent=agent) + body
                    sid = p.add_text(nb, base, doc)
                    p.remember(nb, sid, base, kind, len(doc), status=status)
                    mode = "replaced" if snapshot and kind in SNAPSHOT_KINDS else "created"
                    local = p.mirror(kind, title_in, doc, replace=bool(snapshot and not append_flag))
                chars = len(body)

            st = f" [{status}]" if status else ""
            with cf.ThreadPoolExecutor(2) as ex:
                futs = [ex.submit(p.tag, nb, sid, kind, status),
                        ex.submit(p.index_line, f"{mode} ({agent}): {title}{st}")]
                for fu in futs:
                    try:
                        fu.result()
                    except Exception as e:
                        print(f"[warn] {e}", file=sys.stderr)
            if kind in DOCS_KINDS and sid:
                p.cache_guide(nb, sid, base)
            p.build_brief()
            return {"saved": title, "mode": mode, "notebook": "docs" if nb != p.nbs["memory"]["id"] else "memory",
                    "chars": chars, "status": status, "agent": agent, "local": str(local)}
        except Exception as e:
            if binary:
                raise
            assert body is not None
            doc = header(p, kind, title_in, tags, origin, status, agent=agent) + body if snapshot else update_block(body, status, agent=agent)
            local = p.mirror(kind, title_in, doc, replace=bool(snapshot and not append_flag))
            p.queue_outbox({
                "ts": now(), "kind": kind, "title": title_in, "text": body,
                "tags": tags, "status": status, "replace": replace_flag,
                "append": append_flag, "agent": agent, "error": str(e)[:300],
            })
            p.build_brief()
            return {"saved": base, "mode": "queued-local", "notebook": "docs" if nb != p.nbs["memory"]["id"] else "memory",
                    "chars": len(body), "status": status, "agent": agent, "local": str(local), "error": str(e)[:200]}


def cmd_save(a):
    p = Project.find()
    kind = a.kind
    tags = [t.strip() for t in (a.tags or "").split(",") if t.strip()]
    agent = current_agent(getattr(a, "agent", None))
    binary = bool(a.file and Path(a.file).is_file() and Path(a.file).suffix.lower() in NATIVE_BINARY_EXT)
    if binary:
        res = _save_sync(p, kind, a.title, None, a.file, tags, a.status, a.replace, a.append, agent, binary=True)
    else:
        body, origin = read_input(a)
        res = _save_sync(p, kind, a.title, body, None, tags, a.status, a.replace, a.append, agent, origin=origin)
    print(json.dumps(res, ensure_ascii=False))


def cmd_flush(a):
    p = Project.find()
    if not p.outbox_path.exists():
        print(json.dumps({"flushed": 0, "remaining": 0}))
        return
    lines = [ln for ln in p.outbox_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if not lines:
        print(json.dumps({"flushed": 0, "remaining": 0}))
        return
    kept: list[str] = []
    flushed = 0
    for ln in lines:
        op = json.loads(ln)
        try:
            res = _save_sync(
                p, op["kind"], op["title"], op["text"], None, op.get("tags") or [],
                op.get("status"), op.get("replace", False), op.get("append", False), op.get("agent", "main"),
            )
            if res["mode"] == "queued-local":
                kept.append(ln)
            else:
                flushed += 1
        except Exception:
            kept.append(ln)
    if kept:
        p.outbox_path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    else:
        p.outbox_path.unlink(missing_ok=True)
    p.build_brief()
    print(json.dumps({"flushed": flushed, "remaining": len(kept)}))


def _infer_drive_mime(url: str) -> tuple[str, str, bool]:
    m = re.search(r"/d/([A-Za-z0-9_-]{10,})|[?&]id=([A-Za-z0-9_-]{10,})", url)
    fid = (m.group(1) or m.group(2)) if m else url
    if "spreadsheets" in url:
        return fid, "google-sheets", True
    if "presentation" in url:
        return fid, "google-slides", True
    if "document" in url:
        return fid, "google-doc", True
    return fid, "pdf", False


def cmd_ingest(a):
    p = Project.find()
    raw_target = a.target
    target = raw_target if Path(raw_target).expanduser().exists() else raw_target.strip()
    agent = current_agent(getattr(a, "agent", None))
    tags = [t.strip() for t in (a.tags or "").split(",") if t.strip()]

    if a.async_urls:
        nb = p.nbs["docs" if a.scope != "memory" else "memory"]["id"]
        urls = [target, *a.async_urls]
        d = run_json(["source", "add-async", *urls, "-n", nb])
        p.sources(nb, refresh=True)
        p.invalidate_qcache(nb)
        p.build_brief()
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return

    is_url = target.startswith(("http://", "https://"))
    if is_url:
        scope = "docs" if a.scope in ("auto", "docs") else "memory"
        kind = (a.kind or ("REF" if scope == "docs" else "NOTE")).upper()
        nb = p.nbs[scope]["id"]
        if any(h in target for h in ("youtube.com/", "youtu.be/")):
            d = run_json(["source", "add", target, "--type", "youtube", "-n", nb, "--timeout", "180"])
            src = d.get("source") or d
            sid = src.get("id")
            title = a.title or src.get("title") or target
        elif any(h in target for h in ("drive.google.com", "docs.google.com")):
            fid, mime, native_drive = _infer_drive_mime(target)
            title = a.title or f"Drive-{fid[:12]}"
            cmd = ["source", "add-drive" if native_drive else "add-drive-file", fid, title, "-n", nb]
            if native_drive:
                cmd += ["--mime-type", mime]
            try:
                d = run_json(cmd)
            except Exception:
                d = run_json(["source", "add-drive-file", fid, title, "-n", nb])
            src = d.get("source") or d
            sid = src.get("id")
        else:
            d = run_json(["source", "add", target, "--type", "url", "--fallback-fetch", "--cleanup-on-failure", "-n", nb, "--timeout", "180"])
            src = d.get("source") or d
            sid = src.get("id")
            title = a.title or src.get("title") or target
        if sid:
            p.remember(nb, sid, title, kind, None, status=a.status)
            try:
                p.tag(nb, sid, kind, a.status)
            except Exception:
                pass
            if scope == "docs":
                p.cache_guide(nb, sid, title)
            p.invalidate_qcache(nb)
        p.build_brief()
        print(json.dumps({"ingested": target, "id": sid, "title": title, "scope": scope, "kind": kind}, ensure_ascii=False))
        return

    fp = Path(target).expanduser().resolve()
    if not fp.exists():
        raise SystemExit(f"Target not found: {target}")
    ext = fp.suffix.lower()
    if fp.is_dir():
        kind = (a.kind or "CODE").upper()
    elif a.scope == "docs" or ext in NATIVE_BINARY_EXT:
        kind = (a.kind or ("REF" if a.scope != "memory" else "DOC")).upper()
    elif ext in {".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".go", ".rs", ".java", ".c", ".cpp", ".sql", ".ipynb"}:
        kind = (a.kind or "CODE").upper()
    else:
        kind = (a.kind or "DOC").upper()
    title = a.title or fp.name
    binary = fp.is_file() and (a.native or ext in NATIVE_BINARY_EXT)
    if binary:
        res = _save_sync(p, kind, title, None, str(fp), tags, a.status, False, False, agent, binary=True)
    else:
        ns = argparse.Namespace(file=str(fp), text=None)
        body, origin = read_input(ns)
        res = _save_sync(p, kind, title, body, None, tags, a.status, False, False, agent, origin=origin)
    print(json.dumps(res, ensure_ascii=False))


def cmd_status(a):
    p = Project.find()
    sid = None
    found_nb = ""
    for nb in {p.nbs["memory"]["id"], p.nbs["docs"]["id"]}:
        for s_id, s in p.sources(nb).items():
            if s_id.startswith(a.source) or s["title"] == a.source or a.source.lower() in s["title"].lower():
                sid, found_nb = s_id, nb
                break
        if sid:
            break
    if not sid:
        raise SystemExit(f"Source {a.source!r} not found")
    p.set_status(found_nb, sid, a.status)
    if a.note:
        p.append(found_nb, sid, update_block(redact_secrets(a.note), a.status, agent=current_agent()))
    p.index_line(f"status → {a.status}: {p.nbreg(found_nb)['sources'][sid]['title']}")
    p.build_brief()
    print(json.dumps({"source": p.nbreg(found_nb)["sources"][sid]["title"], "status": a.status}, ensure_ascii=False))


def cmd_open(a):
    p = Project.find()
    nb = p.nbs["memory"]["id"]
    if a.refresh:
        p.sources(nb, refresh=True)
        labs = p.labels(nb, refresh=True)
        for name, l in labs.items():
            if name.startswith("status: "):
                for sid in l["members"]:
                    p.reg["items"].setdefault(sid, {"nb": nb})["status"] = name[8:]
        p.save_reg()
    srcs = p.sources(nb)
    rows = [(it.get("status"), srcs.get(sid, {}).get("title", it.get("title")), sid, it.get("updated", ""))
            for sid, it in p.reg["items"].items()
            if it.get("status") in (OPEN_STATUSES if not a.all else set(STATUSES)) and sid in srcs]
    for st, t, sid, up in sorted(rows, key=lambda r: (STATUSES.index(r[0]), r[1])):
        print(f"{st:<12} {sid[:8]}  {up[:16]:<16}  {t}")
    if not rows:
        print("(no open items)")


def cmd_log(a):
    body, _ = read_input(a)
    agent = current_agent(getattr(a, "agent", None))
    text = f"### Session {now()}" + (f" — {a.topic}" if a.topic else "") + f"\n\n{body.strip()}"
    p = Project.find()
    res = _save_sync(p, "CHAT", f"{dt.date.today():%Y-%m}", text, None, ["chat"], None, False, False, agent)
    p.reg["last_log_ts"] = time.time()
    p.save_reg()
    print(json.dumps(res, ensure_ascii=False))


def _antigravity_brain_roots(
    home: Path | None = None,
    env: dict[str, str] | None = None,
    platform_name: str | None = None,
) -> list[Path]:
    """Return candidate Antigravity brain directories across Linux, macOS, and Windows."""
    h = home or Path.home()
    e = os.environ if env is None else env
    plat = platform_name or sys.platform
    names = ("antigravity", "antigravity-cli", "antigravity-ide")
    roots: list[Path] = []

    for key in ("AGY_APP_DATA_DIR", "ANTIGRAVITY_HOME"):
        val = e.get(key)
        if val:
            roots.append(Path(val).expanduser() / "brain")

    for name in names:
        roots.append(h / ".gemini" / name / "brain")

    if plat.startswith("win"):
        for key in ("LOCALAPPDATA", "APPDATA"):
            base = e.get(key)
            if base:
                for name in names:
                    roots.append(Path(base) / name / "brain")
    elif plat == "darwin":
        app_sup = h / "Library" / "Application Support"
        for name in names:
            roots.append(app_sup / name / "brain")

    seen: set[str] = set()
    unique: list[Path] = []
    for r in roots:
        k = str(r)
        if k not in seen:
            seen.add(k)
            unique.append(r)
    return unique


def _find_latest_brain_dir(
    root: Path,
    home: Path | None = None,
    env: dict[str, str] | None = None,
    platform_name: str | None = None,
) -> Path | None:
    cands: list[tuple[float, Path]] = []
    root_str = str(root)
    root_posix = root.as_posix()
    root_json = json.dumps(root_str)[1:-1]
    needles = [n for n in dict.fromkeys([root_str, root_posix, root_json, root.name]) if n]
    for brain_root in _antigravity_brain_roots(home=home, env=env, platform_name=platform_name):
        if not brain_root.exists():
            continue
        try:
            entries = list(brain_root.iterdir())
        except OSError:
            continue
        for d in entries:
            tr = d / ".system_generated" / "logs" / "transcript.jsonl"
            if not tr.is_file():
                continue
            try:
                head = tr.read_text(encoding="utf-8", errors="replace")[:4000]
                if any(n in head for n in needles):
                    cands.append((tr.stat().st_mtime, d))
            except OSError:
                continue
    if not cands:
        return None
    return max(cands, key=lambda x: x[0])[1]


def _claude_projects_root(home: Path | None = None, env: dict[str, str] | None = None) -> Path:
    """Claude Code stores transcripts in <CLAUDE_CONFIG_DIR or ~/.claude>/projects/<slug>/<session>.jsonl."""
    e = os.environ if env is None else env
    base = e.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else (home or Path.home()) / ".claude") / "projects"


def _claude_project_slug(root: Path) -> str:
    """Claude Code replaces every non-alphanumeric char of the cwd with '-' (works for POSIX and C:\\ paths)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(root))


def _find_latest_claude_transcript(
    root: Path,
    home: Path | None = None,
    env: dict[str, str] | None = None,
) -> Path | None:
    proj_root = _claude_projects_root(home=home, env=env)
    if not proj_root.is_dir():
        return None
    cands: list[Path] = []
    slug_dir = proj_root / _claude_project_slug(root)
    if slug_dir.is_dir():
        cands = [f for f in slug_dir.glob("*.jsonl") if f.is_file()]
    if not cands:
        # Fallback: slug rules may differ across versions — match on the recorded cwd instead.
        needle = json.dumps(str(root))
        for f in proj_root.glob("*/*.jsonl"):
            try:
                with f.open("r", encoding="utf-8", errors="replace") as fh:
                    head = "".join(fh.readline() for _ in range(30))
            except OSError:
                continue
            if f'"cwd":{needle}' in head.replace('"cwd": ', '"cwd":'):
                cands.append(f)
    return max(cands, key=lambda f: f.stat().st_mtime) if cands else None


def _claude_turn(obj: dict) -> tuple[str, str, str] | None:
    """Return (role, text, stamp) for a Claude Code transcript record, skipping tools/thinking/meta."""
    if obj.get("type") not in ("user", "assistant") or not isinstance(obj.get("message"), dict):
        return None
    if obj.get("isSidechain") or obj.get("isMeta"):
        return None
    content = obj["message"].get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    else:
        return None
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.S)
    text = re.sub(r"<(command-[a-z]+|local-command-stdout)>.*?</\1>", "", text, flags=re.S).strip()
    if not text:
        return None
    return obj["type"], text, str(obj.get("timestamp") or "")[:16].replace("T", " ")


def _is_claude_transcript(tr: Path) -> bool:
    # Claude: <config>/projects/<slug>/<session>.jsonl ; Antigravity: brain/<id>/.system_generated/logs/transcript.jsonl
    return tr.parent.parent.name == "projects"


def cmd_sync_chat(a):
    p = Project.find()
    agent = current_agent(getattr(a, "agent", None))
    source = getattr(a, "source", "auto") or "auto"
    if a.transcript:
        tr = Path(a.transcript).expanduser().resolve()
        conv_id = a.conv_id or (tr.stem if _is_claude_transcript(tr) else tr.parent.parent.parent.name)
    else:
        found: list[tuple[float, Path, str]] = []
        if source in ("auto", "antigravity"):
            bdir = _find_latest_brain_dir(p.root)
            if bdir:
                t = bdir / ".system_generated" / "logs" / "transcript.jsonl"
                found.append((t.stat().st_mtime, t, bdir.name))
        if source in ("auto", "claude"):
            ct = _find_latest_claude_transcript(p.root)
            if ct:
                found.append((ct.stat().st_mtime, ct, ct.stem))
        if not found:
            raise SystemExit("Could not auto-detect a matching transcript (Antigravity or Claude Code); pass --transcript <path>.")
        _, tr, auto_id = max(found, key=lambda x: x[0])
        conv_id = a.conv_id or auto_id

    lines = tr.read_text(encoding="utf-8", errors="replace").splitlines()
    synced = p.reg.setdefault("synced_transcripts", {})
    start_idx = int(synced.get(conv_id, 0))
    if start_idx >= len(lines):
        print(json.dumps({"synced": 0, "conv_id": conv_id, "reason": "up-to-date"}))
        return

    turns: list[str] = []
    for ln in lines[start_idx:]:
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("message"), dict):
            ct = _claude_turn(obj)
            if ct:
                role, text, stamp = ct
                limit = 2000 if role == "user" else 2500
                turns.append(f"**{'User' if role == 'user' else 'Assistant'}** {stamp}: {_clip(text, limit)}")
            continue
        role = str(obj.get("role") or "").lower()
        typ = str(obj.get("type") or "").upper()
        src = str(obj.get("source") or "").upper()
        # Antigravity transcript schema: source=USER_EXPLICIT/MODEL/SYSTEM,
        # type=USER_INPUT/PLANNER_RESPONSE/SYSTEM_MESSAGE/GENERIC (tool output).
        if not role:
            if typ == "USER_INPUT" or src.startswith("USER"):
                role = "user"
            elif typ == "PLANNER_RESPONSE":
                role = "assistant"
            elif typ == "SYSTEM_MESSAGE":
                role = "system"
            else:
                role = typ.lower()
        text = obj.get("text") or obj.get("content") or obj.get("userInput") or ""
        if isinstance(text, list):
            text = " ".join(str(x.get("text", x) if isinstance(x, dict) else x) for x in text)
        text = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", str(text), flags=re.S)
        text = text.replace("<USER_REQUEST>", "").replace("</USER_REQUEST>", "").strip()
        if not text:
            continue
        stamp = str(obj.get("created_at") or "")[:16]
        if role in ("user", "human"):
            turns.append(f"**User** {stamp}: {_clip(text, 2000)}")
        elif role in ("assistant", "model"):
            turns.append(f"**Assistant** {stamp}: {_clip(text, 2500)}")
        elif role == "system":
            turns.append(f"**Board/System** {stamp}: {_clip(text, 1500)}")

    if not turns:
        synced[conv_id] = len(lines)
        p.save_reg()
        print(json.dumps({"synced": 0, "conv_id": conv_id, "reason": "no-text-turns"}))
        return

    digest = redact_secrets("\n\n".join(turns))
    if len(digest) > a.max_chars:
        digest = digest[-a.max_chars:]
    body = f"### Transcript Delta `{conv_id[:8]}` (lines {start_idx + 1}..{len(lines)})\n\n{digest}"
    res = _save_sync(p, "CHAT", f"Transcripts {dt.date.today():%Y-%m}", body, None, ["transcript", conv_id[:8]], None, False, False, agent)
    synced[conv_id] = len(lines)
    p.reg["last_log_ts"] = time.time()
    p.save_reg()
    print(json.dumps({**res, "conv_id": conv_id, "lines_synced": len(lines) - start_idx}, ensure_ascii=False))


def cmd_sync_artifacts(a):
    p = Project.find()
    agent = current_agent(getattr(a, "agent", None))
    adir = Path(a.dir).expanduser().resolve() if a.dir else (
        Path(os.environ["AGY_ARTIFACT_DIR"]) if os.environ.get("AGY_ARTIFACT_DIR") else _find_latest_brain_dir(p.root)
    )
    if not adir or not adir.exists():
        raise SystemExit("Artifact directory not found; pass --dir <path>.")

    hashes = p.reg.setdefault("synced_artifacts", {})
    synced: list[dict] = []
    for md in sorted(adir.glob("*.md")):
        if not md.is_file() or md.name.startswith("."):
            continue
        raw = redact_secrets(md.read_text(encoding="utf-8", errors="replace"))
        digest = hashlib.sha256(raw.encode()).hexdigest()[:16]
        key = f"{adir.name}/{md.name}"
        if hashes.get(key) == digest:
            continue
        kind = "PLAN" if "plan" in md.stem.lower() else ("DOC" if "walkthrough" in md.stem.lower() or "report" in md.stem.lower() else "NOTE")
        res = _save_sync(p, kind, f"Artifact: {md.stem}", raw, None, ["artifact", adir.name[:8]], "in-progress" if kind == "PLAN" else None, kind == "DOC", False, agent, origin=str(md))
        hashes[key] = digest
        synced.append(res)
    p.save_reg()
    print(json.dumps({"artifact_dir": str(adir), "synced_count": len(synced), "items": synced}, indent=2, ensure_ascii=False))


def cmd_snapshot_repo(a):
    p = Project.find()
    agent = current_agent(getattr(a, "agent", None))
    files = _iter_bundle_files(p.root)
    tree_lines = [str(f.relative_to(p.root)) for f in files[:250]]
    parts = [f"# Repository Context Snapshot: {p.cfg.get('project', p.root.name)}", f"Captured: {now()}", ""]
    parts.append(f"## Tracked Files ({len(files)} total, showing up to 250)\n```\n" + "\n".join(tree_lines) + "\n```")
    for doc_name in ("README.md", "AGENTS.md", "GEMINI.md", "pyproject.toml", "package.json", "requirements.txt"):
        fp = p.root / doc_name
        if fp.is_file():
            parts.append(f"## {doc_name}\n\n" + _clip(redact_secrets(fp.read_text(encoding="utf-8", errors="replace")), 12000))
    if (p.root / ".git").exists():
        gl = subprocess.run(
            ["git", "-C", str(p.root), "log", f"-n{a.commits}", "--oneline", "--stat"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if gl.returncode == 0 and gl.stdout.strip():
            parts.append(f"## Recent Git Commits (last {a.commits})\n```\n{gl.stdout.strip()[:15000]}\n```")
    res = _save_sync(p, "DOC", "Project Architecture & Context", "\n\n".join(parts), None, ["snapshot", "architecture"], None, True, False, agent)
    print(json.dumps(res, ensure_ascii=False))


def cmd_list(a):
    p = Project.find()
    scopes = {"memory": [p.nbs["memory"]["id"]], "docs": [p.nbs["docs"]["id"]],
              "all": list(dict.fromkeys([p.nbs["memory"]["id"], p.nbs["docs"]["id"]]))}[a.scope]
    for nb in scopes:
        name = "memory" if nb == p.nbs["memory"]["id"] else "docs"
        for sid, s in p.sources(nb, refresh=a.refresh).items():
            if a.kind and not s["title"].startswith(f"[{a.kind.upper()}]"):
                continue
            st = p.reg["items"].get(sid, {}).get("status") or ""
            print(f"{name:<6} {sid[:8]}  {s['status']:<10} {st:<12} {s['title']}")


def local_recall(p: Project, query: str, kind: str | None, limit: int, chars: int, include_guides: bool = False) -> list[tuple[float, str, str]]:
    archive = p.nblm_dir / "archive"
    tokens = [t.lower() for t in re.findall(r"\w+", query, flags=re.UNICODE) if len(t) >= 2]
    if not tokens:
        tokens = [query.strip().lower()] if query.strip() else []
    if not tokens:
        return []

    target_kind = kind.upper() if kind else None
    skip_kinds = set() if target_kind else {"CODE", "INDEX"}
    hits: list[tuple[float, str, str]] = []

    if archive.exists():
        for md in archive.rglob("*.md"):
            if "/versions/" in md.as_posix() or "/compacted/" in md.as_posix():
                continue
            k = md.relative_to(archive).parts[0]
            if target_kind and k != target_kind:
                continue
            if k in skip_kinds:
                continue
            txt = md.read_text(encoding="utf-8", errors="replace")
            title = next((ln[2:].strip() for ln in txt.splitlines() if ln.startswith("# ")), md.name)
            mtime_bonus = md.stat().st_mtime / 1e12
            chunks = [c.strip() for c in re.split(r"\n{2,}|(?=^#{2,3} )", txt, flags=re.M) if c.strip()]
            for ch in chunks:
                low = ch.lower()
                uniq = sum(1 for t in tokens if t in low)
                if uniq == 0:
                    continue
                freq = sum(low.count(t) for t in tokens)
                hits.append((uniq * 10.0 + min(freq, 10) * 0.5 + mtime_bonus, title, _clip(ch, chars)))

    if include_guides and p.guides_dir.exists() and (not target_kind or target_kind == "REF"):
        for gp in p.guides_dir.glob("*.json"):
            try:
                g = json.loads(gp.read_text(encoding="utf-8"))
            except Exception:
                continue
            text = json.dumps(g.get("guide"), ensure_ascii=False)
            low = (g.get("title", "") + " " + text).lower()
            uniq = sum(1 for t in tokens if t in low)
            if uniq:
                hits.append((uniq * 9.0, f"[GUIDE] {g.get('title')} (src {gp.stem[:8]})", _clip(text, chars)))

    hits.sort(key=lambda r: r[0], reverse=True)
    return hits[:limit]


def cmd_recall(a):
    p = Project.find()
    if a.scope == "memory" and not a.remote:
        hits = local_recall(p, a.query, a.kind, a.limit, a.chars, include_guides=False)
        if not hits:
            print("(no local hits; retry with --remote or --scope docs)")
            return
        for i, (_, title, snippet) in enumerate(hits, 1):
            print(f"\n### {title}  (local, rank {i})\n{snippet}")
        return

    if getattr(a, "local", False):
        hits = local_recall(p, a.query, a.kind, a.limit, a.chars, include_guides=True)
        for i, (_, title, snippet) in enumerate(hits, 1):
            print(f"\n### {title}  (local+guides, rank {i})\n{snippet}")
        if not hits:
            print("(no local/guide hits; drop --local to query NotebookLM remotely)")
        return

    nbs = {"memory": [p.nbs["memory"]["id"]], "docs": [p.nbs["docs"]["id"]],
           "all": list(dict.fromkeys([p.nbs["memory"]["id"], p.nbs["docs"]["id"]]))}[a.scope]

    def search(nb):
        srcs = p.sources(nb)
        args = ["source", "search", a.query, "-n", nb, "--limit", str(a.limit)]
        if a.kind:
            ids = [sid for sid, s in srcs.items() if s["title"].startswith(f"[{a.kind.upper()}]")]
            if not ids:
                return []
            for sid in ids:
                args += ["-s", sid]
        hits = run_json(args)
        hits = hits if isinstance(hits, list) else hits.get("results", [])
        return [(nb, h) for h in hits]

    with cf.ThreadPoolExecutor(len(nbs)) as ex:
        results = [r for rs in ex.map(search, nbs) for r in rs]
    results.sort(key=lambda r: r[1].get("rank", 99))
    for nb, h in results[: a.limit * len(nbs)]:
        t = p.nbreg(nb)["sources"].get(h["source_id"], {}).get("title", h["source_id"])
        where = "memory" if nb == p.nbs["memory"]["id"] else "docs"
        print(f"\n### {t}  ({where}, rank {h.get('rank')}, src {h['source_id'][:8]})")
        print(_clip(h["text"], a.chars))


def resolve_source(p: Project, key: str) -> tuple[str, str]:
    cands = []
    for nb in dict.fromkeys([p.nbs["memory"]["id"], p.nbs["docs"]["id"]]):
        for sid, s in p.sources(nb).items():
            if sid.startswith(key) or s["title"] == key:
                return nb, sid
            if key.lower() in s["title"].lower():
                cands.append((nb, sid, s["title"]))
    if len(cands) == 1:
        return cands[0][:2]
    raise SystemExit(f"Source {key!r} matched {len(cands)}: " + "; ".join(c[2] for c in cands[:10]))


def cmd_read(a):
    p = Project.find()
    nb, sid = resolve_source(p, a.source)
    out = p.fulltext(nb, sid)
    if a.tail:
        print(out[-a.tail:])
    elif not a.full and len(out) > a.max_chars:
        print(f"[Truncated: showing last {a.max_chars} of {len(out)} chars. Use --tail N or --full for more.]")
        print(out[-a.max_chars:])
    else:
        print(out)


def cmd_brief(a):
    p = Project.find()
    if a.set_core is not None:
        core_path = p.nblm_dir / "brief_core.md"
        core_path.parent.mkdir(parents=True, exist_ok=True)
        txt = sys.stdin.read() if a.set_core == "-" else a.set_core
        core_path.write_text(redact_secrets(txt).strip() + "\n", encoding="utf-8")
    path = p.build_brief(max_chars=a.max_chars)
    if a.print:
        print(path.read_text(encoding="utf-8"))
    else:
        print(json.dumps({"brief": str(path), "chars": path.stat().st_size}, ensure_ascii=False))


def cmd_ask(a):
    p = Project.find()
    nb = p.nbs[a.scope]["id"]
    ckey = hashlib.sha256(f"ask:{nb}:{','.join(a.source or [])}:{a.question}".encode()).hexdigest()[:24]
    if not a.no_cache and not a.save_as_note:
        cached = p.qcache_get(ckey)
        if cached:
            print(cached + "\n\n*(served from `.nblm/query_cache.json` — 0 RPC; pass `--no-cache` to force fresh)*")
            return
    args = ["ask", "-n", nb, a.question]
    for sid in a.source or []:
        args += ["-s", sid]
    if a.save_as_note:
        args += ["--save-as-note"]
        if a.note_title:
            args += ["-t", a.note_title]
    ans = run(args)
    if not a.save_as_note:
        p.qcache_set(ckey, nb, ans)
    print(ans)


def cmd_verify(a):
    p = Project.find()
    nbs = [p.nbs["docs"]["id"], p.nbs["memory"]["id"]] if a.scope == "all" else [p.nbs[a.scope]["id"]]
    prompt = (
        "Strictly verify the following claim(s) ONLY against the uploaded sources in this notebook. "
        "Start with one Verdict line: `VERDICT: SUPPORTED` | `PARTIALLY_SUPPORTED` | `CONTRADICTED` | `UNFOUNDED`. "
        "Then list each sub-claim with exact inline [N] citations, verbatim metrics/quotes, and flag any gaps or contradictions.\n\n"
        f"CLAIM TO VERIFY:\n{a.claim}"
    )
    outputs = []
    for nb in dict.fromkeys(nbs):
        ckey = hashlib.sha256(f"verify:{nb}:{','.join(a.source or [])}:{a.claim}".encode()).hexdigest()[:24]
        if not a.no_cache:
            cached = p.qcache_get(ckey)
            if cached:
                outputs.append(json.loads(cached))
                continue
        args = ["ask", "-n", nb, prompt]
        for sid in a.source or []:
            args += ["-s", sid]
        if a.save_note:
            args += ["--save-as-note", "-t", a.save_note]
        res = run_json(args)
        srcs = p.sources(nb)
        refs = []
        for r in res.get("references") or []:
            sid = r.get("source_id", "")
            refs.append({
                "citation_number": r.get("citation_number"),
                "source_id": sid,
                "source_title": srcs.get(sid, {}).get("title", sid),
                "cited_text": _clip(r.get("cited_text") or "", 300),
            })
        payload = {"notebook": "docs" if nb == p.nbs["docs"]["id"] else "memory",
                   "answer": res.get("answer", ""), "references": refs}
        p.qcache_set(ckey, nb, json.dumps(payload, ensure_ascii=False))
        outputs.append(payload)

    for out_item in outputs:
        print(f"## Verification ({out_item['notebook']})\n\n{out_item['answer']}\n")
        if out_item["references"]:
            print("### Citations")
            for rf in out_item["references"]:
                print(f"- [{rf['citation_number']}] **{rf['source_title']}** (`{rf['source_id'][:8]}`): {rf['cited_text']}")


def cmd_cache_guides(a):
    p = Project.find()
    scopes = {"memory": [p.nbs["memory"]["id"]], "docs": [p.nbs["docs"]["id"]],
              "all": list(dict.fromkeys([p.nbs["memory"]["id"], p.nbs["docs"]["id"]]))}[a.scope]
    cached = 0
    for nb in scopes:
        for sid, s in p.sources(nb, refresh=a.refresh).items():
            gp = p.guides_dir / f"{sid}.json"
            if gp.exists() and not a.refresh:
                continue
            if p.cache_guide(nb, sid, s["title"]):
                cached += 1
    print(json.dumps({"guides_cached": cached, "total_guides": len(list(p.guides_dir.glob('*.json'))) if p.guides_dir.exists() else 0}))


def cmd_research(a):
    p = Project.find()
    nb = p.nbs[a.scope]["id"]
    if a.action == "discover":
        print(run(["research", "discover", a.query, "--json"]))
        return
    args = ["source", "add-research", a.query, "--from", a.from_src, "--mode", a.mode,
            "--import-all", "-n", nb, "--timeout", str(a.timeout)]
    if a.action == "import-cited":
        args.append("--cited-only")
    out = run_json(args)
    p.sources(nb, refresh=True)
    p.invalidate_qcache(nb)
    p.build_brief()
    print(json.dumps(out, indent=2, ensure_ascii=False))


def _mindmap_json_to_mermaid(mm_json: dict | list, title: str = "Mind Map") -> str:
    """Convert NotebookLM mind-map JSON tree into a Mermaid mindmap Markdown doc."""
    lines = [f"# {title}", "", "```mermaid", "mindmap"]

    def clean(s: str) -> str:
        return re.sub(r"[\"'`()\[\]{}]", " ", str(s)).strip()[:70] or "Node"

    def walk(node, depth: int):
        indent = "  " * depth
        if isinstance(node, dict):
            label = node.get("name") or node.get("label") or node.get("title") or node.get("text") or "Topic"
            lines.append(f"{indent}{clean(label)}")
            for child in node.get("children") or node.get("nodes") or []:
                walk(child, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth)
        elif isinstance(node, str) and node.strip():
            lines.append(f"{indent}{clean(node)}")

    walk(mm_json, 1)
    lines.append("```")
    return "\n".join(lines) + "\n"


def cmd_studio(a):
    p = Project.find()
    nb = p.nbs[a.scope]["id"]
    act = a.action

    if act == "list":
        print(run(["artifact", "list", "-n", nb, "--json"]))
        return
    if act == "suggestions":
        print(run(["artifact", "suggestions", "-n", nb, "--json"]))
        return
    if act == "export":
        if not a.target or not a.title:
            raise SystemExit("export requires <artifact_id> and --title")
        print(run(["artifact", "export", a.target, "-n", nb, "--title", a.title, "--type", a.export_type, "--json"]))
        return
    if act == "download":
        if not a.target:
            raise SystemExit("download requires artifact type (e.g. audio, report, mind-map, slide-deck)")
        cmd = ["download", a.target, "-n", nb]
        if a.out:
            cmd.append(a.out)
        if a.all:
            cmd.append("--all")
        print(run(cmd))
        return

    if act == "data-table":
        prompt = (f"Extract a clean structured Markdown table AND a valid CSV code block for: "
                  f"{a.prompt or 'key entities, metrics, and comparisons across sources'}. Include [N] citations.")
        ans = run(["ask", "-n", nb, prompt])
        out_dir = Path(a.out) if a.out else (p.nblm_dir / "studio")
        out_dir.mkdir(parents=True, exist_ok=True)
        md_file = out_dir / f"data_table_{stamp()}.md"
        md_file.write_text(ans, encoding="utf-8")
        m = re.search(r"```csv\s*\n([\s\S]+?)\n```", ans, flags=re.I)
        csv_file = None
        if m:
            csv_file = md_file.with_suffix(".csv")
            csv_file.write_text(m.group(1).strip() + "\n", encoding="utf-8")
        print(json.dumps({"artifact": "data-table-via-ask", "markdown": str(md_file), "csv": str(csv_file) if csv_file else None}, ensure_ascii=False))
        return

    cmd = ["generate", act, "-n", nb, "--json"]
    if a.language:
        cmd += ["--language", a.language]
    for sid in a.source or []:
        cmd += ["-s", sid]
    if act == "report":
        cmd += ["--format", a.format or "briefing-doc"]
        if a.prompt:
            if (a.format or "briefing-doc") == "custom":
                cmd.append(a.prompt)
            else:
                cmd += ["--append", a.prompt]
    elif act == "mind-map":
        cmd += ["--kind", a.kind or "interactive"]
        if a.prompt:
            cmd += ["--instructions", a.prompt]
    elif act == "audio":
        if a.prompt:
            cmd.append(a.prompt)
        if a.format:
            cmd += ["--format", a.format]
        if a.length:
            cmd += ["--length", a.length]
    else:
        if a.prompt:
            cmd.append(a.prompt)
    if a.wait and act != "mind-map":
        cmd.append("--wait")
    out = run(cmd)
    print(out)

    if act == "mind-map" and a.out:
        out_dir = Path(a.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path = out_dir / f"mindmap_{stamp()}.json"
        run(["download", "mind-map", str(json_path), "-n", nb, "--force"])
        if json_path.exists():
            mm_data = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
            mmd_path = json_path.with_suffix(".md")
            mmd_path.write_text(_mindmap_json_to_mermaid(mm_data, title=a.title or "NotebookLM Mind Map"), encoding="utf-8")
            print(json.dumps({"mindmap_json": str(json_path), "mermaid_md": str(mmd_path)}, ensure_ascii=False))


def cmd_quota(a):
    p = Project.find()
    mem_id, docs_id = p.nbs["memory"]["id"], p.nbs["docs"]["id"]
    mem_cnt = len(p.sources(mem_id, refresh=a.refresh)) if mem_id else 0
    docs_cnt = len(p.sources(docs_id, refresh=a.refresh)) if docs_id else 0
    guides_cnt = len(list(p.guides_dir.glob("*.json"))) if p.guides_dir.exists() else 0
    qcache_cnt = len(p._load_qcache())
    usage = None
    try:
        usage = run_json(["usage", "--categories"])
    except Exception as e:
        usage = {"error": str(e)}
    print(json.dumps({
        "project": p.cfg.get("project"),
        "account": _active_account_info(p.root),
        "sources": {
            "memory": f"{mem_cnt}/{SOURCE_HARD_LIMIT}",
            "docs": f"{docs_cnt}/{SOURCE_HARD_LIMIT}",
            "compact_recommended": mem_cnt >= SOURCE_SOFT_WARN,
        },
        "local_cache": {"guides": guides_cnt, "query_cache_entries": qcache_cnt, "outbox_pending": p.outbox_count()},
        "account_usage": usage,
    }, indent=2, ensure_ascii=False))


def cmd_compact(a):
    p = Project.find()
    nb = p.nbs["memory"]["id"]
    srcs = p.sources(nb, refresh=True)
    target_statuses = {s.strip() for s in a.statuses.split(",") if s.strip()}
    by_kind: dict[str, list[tuple[str, str, str]]] = {}
    for sid, s in srcs.items():
        it = p.reg["items"].get(sid, {})
        st = it.get("status")
        kind = it.get("kind") or (s["title"][1:].split("]", 1)[0] if s["title"].startswith("[") else "")
        if not kind or kind in ("INDEX", "DOC", "CODE", "REF"):
            continue
        if a.kind and kind != a.kind.upper():
            continue
        if st not in target_statuses:
            continue
        by_kind.setdefault(kind, []).append((it.get("updated", ""), sid, s["title"]))

    plan = []
    for kind, rows in by_kind.items():
        rows.sort(key=lambda r: r[0])
        if len(rows) <= a.keep_recent:
            continue
        cands = rows[:-a.keep_recent] if a.keep_recent > 0 else rows
        plan.append((kind, cands))

    if not plan:
        print(json.dumps({"compacted": 0, "message": "No eligible closed sources beyond keep-recent threshold."}))
        return

    if not a.apply:
        print(json.dumps({
            "dry_run": True,
            "hint": "Re-run with --apply to merge & remove old remote sources.",
            "candidates": {k: [{"id": sid[:8], "title": t, "updated": u} for u, sid, t in rows] for k, rows in plan},
        }, indent=2, ensure_ascii=False))
        return

    total_removed = 0
    for kind, rows in plan:
        chunks = []
        for _, sid, title in rows:
            txt = p.fulltext(nb, sid)
            p.mirror(kind, title, txt, sub="compacted", replace=True)
            chunks.append(f"## Archived: {title} (`{sid[:8]}`)\n\n{txt}")
        archive_title = f"Compacted Archive {dt.date.today():%Y}"
        _save_sync(p, kind, archive_title, "\n\n---\n\n".join(chunks), None, ["compacted"], "done", False, False, "compact")
        for _, sid, _ in rows:
            run(["source", "delete", sid, "-n", nb, "-y"])
            p.forget(nb, sid)
            total_removed += 1
    p.build_brief()
    print(json.dumps({"compacted_sources": total_removed, "kinds": [k for k, _ in plan]}))


def cmd_refresh_sources(a):
    p = Project.find()
    scopes = {"memory": [p.nbs["memory"]["id"]], "docs": [p.nbs["docs"]["id"]],
              "all": list(dict.fromkeys([p.nbs["memory"]["id"], p.nbs["docs"]["id"]]))}[a.scope]
    refreshed, cleaned = [], []
    for nb in scopes:
        for sid, s in p.sources(nb, refresh=True).items():
            if s.get("type") in ("url", "google_drive", "web_page"):
                try:
                    st = run_json(["source", "stale", sid, "-n", nb])
                    if st.get("stale"):
                        run(["source", "refresh", sid, "-n", nb])
                        refreshed.append(s["title"])
                except Exception:
                    pass
        if a.clean:
            try:
                cleaned.append(run_json(["source", "clean", "-n", nb, "-y"]))
            except Exception:
                pass
        p.invalidate_qcache(nb)
    p.build_brief()
    print(json.dumps({"refreshed": refreshed, "cleaned": cleaned}, indent=2, ensure_ascii=False))


def cmd_auth(a):
    act = a.action
    info = _active_account_info()
    prof = info["profile"]
    if act == "check":
        print(run_cli([sys.executable, NBLM_WRAP], ["auth", "check"], check=False))
    elif act == "sync":
        if Path(NBLM_ACCOUNTS_PY).is_file():
            print(run_cli([sys.executable, NBLM_ACCOUNTS_PY], ["sync", prof]))
        else:
            print(run_cli([sys.executable, NBLM_CDP_PY], ["sync-auth", "--profile", prof]))
    elif act == "login":
        print(run_cli([sys.executable, NBLM_CDP_PY], ["launch", "--headed", "--profile", prof]))
        print("Log in inside the Chrome window, then run: nblm-memory auth sync && nblm-cdp stop")
    elif act == "profiles":
        print(run_cli([sys.executable, NBLM_WRAP], ["profile", "list"], check=False))
        print(run_cli([sys.executable, NBLM_CDP_PY], ["list-profiles"], check=False))
    elif act == "doctor":
        print(run_cli([sys.executable, NBLM_WRAP], ["doctor"], check=False))


def cmd_account(account_args: list[str]):
    if not Path(NBLM_ACCOUNTS_PY).is_file():
        raise SystemExit(f"Account manager not found: {NBLM_ACCOUNTS_PY}")
    r = subprocess.run([sys.executable, NBLM_ACCOUNTS_PY, *account_args], env=_subproc_env())
    raise SystemExit(r.returncode)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None):
    _configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "account":
        cmd_account(raw_argv[1:])
        return

    ap = argparse.ArgumentParser(prog="nblm-memory", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("bootstrap", help="clone/update cache_notebookLM toolkit, bind account, notebooks, collection & personas")
    s.add_argument("--project"); s.add_argument("--memory"); s.add_argument("--create-memory")
    s.add_argument("--docs"); s.add_argument("--create-docs")
    s.add_argument("--account", help="NotebookLM profile name or email to bind to this project")
    s.add_argument("--collection", default="Antigravity Projects")
    s.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    s.add_argument("--no-persona", action="store_true")
    s.add_argument("--offline-only", action="store_true")
    s.set_defaults(f=cmd_bootstrap)

    s = sp.add_parser("account", add_help=False,
                      help="manage Google/NotebookLM accounts (discover, list, use, default, add, login, sync, status, remove)")
    s.add_argument("account_args", nargs=argparse.REMAINDER)
    s.set_defaults(f=lambda ns: cmd_account(ns.account_args))

    s = sp.add_parser("init", help="bind project to memory + docs notebooks, (re)write [INDEX]")
    s.add_argument("--memory"); s.add_argument("--create-memory"); s.add_argument("--docs"); s.add_argument("--project")
    s.set_defaults(f=cmd_init)

    s = sp.add_parser("save", help="save/update a memory item")
    s.add_argument("kind", type=str.upper, choices=KINDS); s.add_argument("title")
    s.add_argument("--file", help="file or directory (auto-converts Office/CSV/HTML/ipynb)")
    s.add_argument("--text", help="inline text, or '-' / omitted for stdin")
    s.add_argument("--tags"); s.add_argument("--status", choices=STATUSES); s.add_argument("--agent")
    s.add_argument("--replace", action="store_true"); s.add_argument("--append", action="store_true")
    s.set_defaults(f=cmd_save)

    s = sp.add_parser("ingest", help="universal ingestion (URL, YouTube, Drive, PDF, Office, code, dir)")
    s.add_argument("target"); s.add_argument("--kind"); s.add_argument("--title")
    s.add_argument("--scope", choices=["auto", "memory", "docs"], default="auto")
    s.add_argument("--tags"); s.add_argument("--status", choices=STATUSES); s.add_argument("--agent")
    s.add_argument("--native", action="store_true", help="upload raw file instead of text conversion")
    s.add_argument("--async-urls", nargs="*", help="additional URLs for non-blocking batch ingest")
    s.set_defaults(f=cmd_ingest)

    s = sp.add_parser("sync-chat", help="incrementally sync agent transcript.jsonl into [CHAT] Transcripts")
    s.add_argument("--transcript"); s.add_argument("--conv-id"); s.add_argument("--agent")
    s.add_argument("--source", choices=["auto", "claude", "antigravity"], default="auto",
                   help="where to auto-detect the transcript (newest wins with auto)")
    s.add_argument("--max-chars", type=int, default=50000); s.set_defaults(f=cmd_sync_chat)

    s = sp.add_parser("sync-artifacts", help="sync brain plans/walkthroughs/reports into NotebookLM")
    s.add_argument("--dir"); s.add_argument("--conv-id"); s.add_argument("--agent")
    s.set_defaults(f=cmd_sync_artifacts)

    s = sp.add_parser("snapshot-repo", help="capture repo tree, README/AGENTS, manifests & git log as [DOC]")
    s.add_argument("--commits", type=int, default=15); s.add_argument("--agent")
    s.set_defaults(f=cmd_snapshot_repo)

    s = sp.add_parser("flush", help="replay queued .nblm/outbox.jsonl items to NotebookLM")
    s.set_defaults(f=cmd_flush)

    s = sp.add_parser("status", help="set status label of an item (+ optional note)")
    s.add_argument("source"); s.add_argument("status", choices=STATUSES); s.add_argument("--note")
    s.set_defaults(f=cmd_status)

    s = sp.add_parser("open", help="list open / in-progress / blocked items")
    s.add_argument("--refresh", action="store_true"); s.add_argument("--all", action="store_true")
    s.set_defaults(f=cmd_open)

    s = sp.add_parser("log", help="append a conversation summary to [CHAT] YYYY-MM")
    s.add_argument("--text"); s.add_argument("--file"); s.add_argument("--topic"); s.add_argument("--agent")
    s.set_defaults(f=cmd_log)

    s = sp.add_parser("list", help="list sources"); s.add_argument("--kind")
    s.add_argument("--scope", choices=["memory", "docs", "all"], default="memory")
    s.add_argument("--refresh", action="store_true"); s.set_defaults(f=cmd_list)

    s = sp.add_parser("recall", help="ranked passage search (local-first + cached guides)")
    s.add_argument("query"); s.add_argument("--kind"); s.add_argument("--limit", type=int, default=3)
    s.add_argument("--scope", choices=["memory", "docs", "all"], default="memory")
    s.add_argument("--chars", type=int, default=600)
    s.add_argument("--remote", action="store_true"); s.add_argument("--local", action="store_true")
    s.set_defaults(f=cmd_recall)

    s = sp.add_parser("read", help="read source text (capped by default)")
    s.add_argument("source"); s.add_argument("--tail", type=int, default=0)
    s.add_argument("--max-chars", type=int, default=6000); s.add_argument("--full", action="store_true")
    s.set_defaults(f=cmd_read)

    s = sp.add_parser("brief", help="rebuild/view local context cache .nblm/brief.md")
    s.add_argument("--print", action="store_true"); s.add_argument("--set-core")
    s.add_argument("--max-chars", type=int, default=3500); s.set_defaults(f=cmd_brief)

    s = sp.add_parser("ask", help="grounded Q&A (deduplicated via .nblm/query_cache.json)")
    s.add_argument("question"); s.add_argument("--scope", choices=["memory", "docs"], default="memory")
    s.add_argument("-s", "--source", action="append"); s.add_argument("--save-as-note", action="store_true")
    s.add_argument("--note-title"); s.add_argument("--no-cache", action="store_true")
    s.set_defaults(f=cmd_ask)

    s = sp.add_parser("verify", help="strictly verify a claim against NotebookLM sources with citations")
    s.add_argument("claim"); s.add_argument("--scope", choices=["docs", "memory", "all"], default="docs")
    s.add_argument("-s", "--source", action="append"); s.add_argument("--save-note")
    s.add_argument("--no-cache", action="store_true"); s.set_defaults(f=cmd_verify)

    s = sp.add_parser("cache-guides", help="locally cache AI-generated Source Guides (0 RPC future lookup)")
    s.add_argument("--scope", choices=["docs", "memory", "all"], default="docs")
    s.add_argument("--refresh", action="store_true"); s.set_defaults(f=cmd_cache_guides)

    s = sp.add_parser("research", help="Fast/Deep Web & Drive research via NotebookLM")
    s.add_argument("query"); s.add_argument("--from", dest="from_src", choices=["web", "drive"], default="web")
    s.add_argument("--mode", choices=["fast", "deep"], default="fast")
    s.add_argument("--action", choices=["discover", "import-cited", "import-all"], default="discover")
    s.add_argument("--scope", choices=["docs", "memory"], default="docs")
    s.add_argument("--timeout", type=int, default=1800); s.set_defaults(f=cmd_research)

    s = sp.add_parser("studio", help="generate/manage Studio artifacts (reports, mind-map->Mermaid, audio, etc.)")
    s.add_argument("action", choices=[
        "report", "mind-map", "audio", "video", "cinematic-video", "slide-deck",
        "infographic", "flashcards", "quiz", "data-table", "list", "suggestions", "export", "download",
    ])
    s.add_argument("target", nargs="?")
    s.add_argument("--prompt"); s.add_argument("--scope", choices=["docs", "memory"], default="docs")
    s.add_argument("--format"); s.add_argument("--kind"); s.add_argument("--length")
    s.add_argument("--language"); s.add_argument("-s", "--source", action="append")
    s.add_argument("--wait", action="store_true"); s.add_argument("--out")
    s.add_argument("--title"); s.add_argument("--export-type", choices=["docs", "sheets"], default="docs")
    s.add_argument("--all", action="store_true"); s.set_defaults(f=cmd_studio)

    s = sp.add_parser("quota", help="check 300-source cap, local cache stats, and live account compute usage")
    s.add_argument("--refresh", action="store_true"); s.set_defaults(f=cmd_quota)

    s = sp.add_parser("compact", help="consolidate closed memory sources to stay under the 300-source cap")
    s.add_argument("--kind"); s.add_argument("--statuses", default="resolved,done,superseded,wontfix")
    s.add_argument("--keep-recent", type=int, default=3); s.add_argument("--apply", action="store_true")
    s.set_defaults(f=cmd_compact)

    s = sp.add_parser("refresh-sources", help="check stale URL/Drive sources and refresh/clean")
    s.add_argument("--scope", choices=["all", "docs", "memory"], default="all")
    s.add_argument("--clean", action="store_true"); s.set_defaults(f=cmd_refresh_sources)

    s = sp.add_parser("auth", help="check/sync/login/inspect NotebookLM & CDP Chrome auth")
    s.add_argument("action", nargs="?", choices=["check", "sync", "login", "profiles", "doctor"], default="check")
    s.set_defaults(f=cmd_auth)

    a = ap.parse_args(raw_argv)
    try:
        a.f(a)
    except RuntimeError as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
