"""Chats of one StudyVault: the page's saved Ask threads and the Claude Code sessions started in its folder.

Ask threads live in `StudyVault/.chats/<id>.json` (a dot folder: Obsidian and `studyvault.py check` skip it):
    {"id", "key", "created", "updated", "title", "model", "context": {question, student, note}, "turns": [
        {"role": "user"|"claude", "text", "at", "model"?}]}
`key` names what the thread is about on the page ("n:<note path>" or "r:<round id>:<n>"), so the page can
reopen it after a reload.

Claude Code keeps every session as `~/.claude/projects/<folder with non-alphanumerics as dashes>/<uuid>.jsonl`
(override the projects folder with STUDY_CLAUDE_PROJECTS). A session belongs to a vault when the folder it was
started in is the vault's course folder (the one holding StudyVault/) or a folder inside it. Sessions are read,
and deleted only when the person deletes them on the page (never one written to in the last minute: it may be open).
"""
import json
import os
import re
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path

ASK_ID_RE = re.compile(r"^ask-\d{8}-[0-9a-f]{8}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_TURNS = 200
MAX_TEXT = 20_000


def now():
    return datetime.now().isoformat(timespec="seconds")


def projects_dir():
    return Path(os.environ.get("STUDY_CLAUDE_PROJECTS") or Path.home() / ".claude" / "projects")


def local_time(ts):
    """Claude Code's UTC timestamps ("2026-11-30T15:00:21.586Z") as local "YYYY-MM-DDTHH:MM:SS"."""
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone().replace(tzinfo=None).isoformat(
            timespec="seconds")
    except ValueError:
        return ""


def short_title(text, n=80):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


# ---------- Ask threads ----------

class AskStore:
    def __init__(self, vault_path):
        self.dir = Path(vault_path) / ".chats"

    def path(self, tid):
        if not ASK_ID_RE.match(tid or ""):
            raise ValueError("unknown chat")
        return self.dir / f"{tid}.json"

    def get(self, tid):
        p = self.path(tid)
        if not p.exists():
            raise ValueError("unknown chat")
        return json.loads(p.read_text(encoding="utf-8"))

    def new(self, key, context, title):
        tid = f"ask-{datetime.now():%Y%m%d}-{secrets.token_hex(4)}"
        t = now()
        return {"id": tid, "key": str(key or "")[:300], "created": t, "updated": t, "title": short_title(title),
                "context": context or {}, "turns": []}

    def save(self, thread):
        thread["turns"] = thread["turns"][-MAX_TURNS:]
        self.dir.mkdir(exist_ok=True)
        p = self.path(thread["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(thread, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def delete(self, tid):
        p = self.path(tid)
        if p.exists():
            p.unlink()

    def list(self):
        out = []
        for p in sorted(self.dir.glob("ask-*.json")) if self.dir.is_dir() else ():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(d, dict) or not ASK_ID_RE.match(str(d.get("id") or "")):
                continue
            ctx = d.get("context") or {}
            about = ((ctx.get("note") or {}).get("path") if isinstance(ctx.get("note"), dict) else None)
            out.append({"source": "ask", "id": d["id"], "key": d.get("key") or "", "title": d.get("title") or "",
                        "updated": d.get("updated") or d.get("created") or "", "messages": len(d.get("turns") or []),
                        "about": about or ("question" if ctx.get("question") else None)})
        return out


def validate_thread(d):
    """Problems in a saved Ask thread (for `studyvault.py check`)."""
    if not isinstance(d, dict):
        return ["not a JSON object"]
    errs = []
    if not ASK_ID_RE.match(str(d.get("id") or "")):
        errs.append("id must look like ask-YYYYMMDD-xxxxxxxx")
    turns = d.get("turns")
    if not isinstance(turns, list) or not all(
            isinstance(t, dict) and t.get("role") in ("user", "claude") and isinstance(t.get("text"), str) for t in turns):
        errs.append("turns must be a list of {role: user|claude, text}")
    return errs


# ---------- Claude Code sessions ----------

def encode_dir(path):
    """How Claude Code names a project folder: every character but letters and digits becomes a dash."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


COMMAND_RE = re.compile(r"<command-name>/?([^<]*)</command-name>")
ARGS_RE = re.compile(r"<command-args>([\s\S]*?)</command-args>")
NOISE_PREFIXES = ("<system-reminder>", "<local-command", "<command-message>", "Caveat:", "[Request interrupted",
                  "<bash-", "<task-notification>", "<user-memory-input>")


def user_text(content):
    """What the person typed, or None for tool results and messages the app added itself."""
    if isinstance(content, list):
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return None
    s = content.strip()
    m = COMMAND_RE.search(s)
    if m:  # a slash command: "/studyloop quiz me on closures"
        args = ARGS_RE.search(s)
        return ("/" + m[1].strip() + (" " + args[1].strip() if args and args[1].strip() else "")).strip()
    s = re.sub(r"<system-reminder>[\s\S]*?</system-reminder>", "", s).strip()
    if not s or s.startswith(NOISE_PREFIXES):
        return None
    return s


def tool_line(block):
    name = str(block.get("name") or "a tool")
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    what = inp.get("description") or inp.get("file_path") or inp.get("path") or inp.get("pattern") or ""
    if name.startswith("mcp__"):
        name = name.split("__")[-1]
    return name + (f": {short_title(what, 70)}" if what else "")


def read_session(path):
    """(meta, turns) of one session file; turns are {role, text, at} plus {role: "tools", tools: [...]}."""
    meta = {"cwd": None, "title": None, "first": None, "started": None, "updated": None}
    turns = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            if t == "custom-title" and d.get("customTitle"):
                meta["title"] = str(d["customTitle"])
                continue
            if t not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
                continue
            meta["cwd"] = meta["cwd"] or d.get("cwd")
            at = d.get("timestamp")
            meta["started"] = meta["started"] or at
            content = (d.get("message") or {}).get("content")
            if t == "user":
                text = user_text(content)
                if text:
                    meta["first"] = meta["first"] or text
                    meta["updated"] = at or meta["updated"]
                    turns.append({"role": "user", "text": text[:MAX_TEXT], "at": local_time(at)})
                continue
            for block in content if isinstance(content, list) else [{"type": "text", "text": content}]:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and str(block.get("text") or "").strip():
                    text = str(block["text"]).strip()
                    if turns and turns[-1]["role"] == "claude":
                        turns[-1]["text"] = (turns[-1]["text"] + "\n\n" + text)[:MAX_TEXT]
                    else:
                        turns.append({"role": "claude", "text": text[:MAX_TEXT], "at": local_time(at)})
                    meta["updated"] = at or meta["updated"]
                elif block.get("type") == "tool_use":
                    if turns and turns[-1]["role"] == "tools":
                        turns[-1]["tools"].append(tool_line(block))
                    else:
                        turns.append({"role": "tools", "tools": [tool_line(block)], "at": local_time(at)})
    return meta, turns


def inside(cwd, folder):
    if not cwd:
        return False
    c, f = os.path.normcase(os.path.normpath(cwd)), os.path.normcase(os.path.normpath(str(folder)))
    return c == f or c.startswith(f.rstrip(os.sep) + os.sep)


class Sessions:
    """Claude Code sessions started in (or below) one course folder; cached by file modification time."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.cache = {}  # path -> (mtime, size, meta)

    def files(self):
        root = projects_dir()
        if not root.is_dir():
            return []
        prefix = encode_dir(self.folder)
        out = []
        for d in root.iterdir():
            # the folder name is lossy (dashes), so this only narrows the search; cwd decides
            if d.is_dir() and d.name.startswith(prefix):
                out += [p for p in d.glob("*.jsonl") if UUID_RE.match(p.stem)]
        return out

    def meta(self, p):
        st = p.stat()
        hit = self.cache.get(p)
        if hit and hit[:2] == (st.st_mtime, st.st_size):
            return hit[2]
        meta, turns = read_session(p)
        meta["messages"] = sum(t["role"] != "tools" for t in turns)
        self.cache[p] = (st.st_mtime, st.st_size, meta)
        return meta

    def list(self):
        out = []
        for p in self.files():
            try:
                m = self.meta(p)
            except OSError:
                continue
            if not m["messages"] or not inside(m["cwd"], self.folder):
                continue
            out.append({"source": "code", "id": p.stem, "title": short_title(m["title"] or m["first"] or "(no title)"),
                        "updated": local_time(m["updated"] or m["started"] or ""), "messages": m["messages"],
                        "cwd": m["cwd"]})
        return out

    def find(self, sid):
        """The session file of this folder with that id, or None."""
        if not UUID_RE.match(sid or ""):
            raise ValueError("unknown chat")
        for p in self.files():
            if p.stem == sid and inside(self.meta(p)["cwd"], self.folder):
                return p
        return None

    def delete(self, sid, idle=60):
        """Remove a session from Claude Code's history (its .jsonl and the folder of the same name next to it)."""
        p = self.find(sid)
        if p is None:
            raise ValueError("unknown chat")
        if time.time() - p.stat().st_mtime < idle:
            raise ValueError("this Claude Code session is still in use; close it first")
        p.unlink()
        side = p.with_suffix("")
        if side.is_dir() and side.parent == p.parent:
            shutil.rmtree(side, ignore_errors=True)
        self.cache.pop(p, None)

    def get(self, sid):
        if not UUID_RE.match(sid or ""):
            raise ValueError("unknown chat")
        for p in self.files():
            if p.stem == sid:
                meta, turns = read_session(p)
                if inside(meta["cwd"], self.folder):
                    return {"source": "code", "id": sid, "title": meta["title"] or short_title(meta["first"]),
                            "cwd": meta["cwd"], "turns": turns}
        raise ValueError("unknown chat")
