#!/usr/bin/env python3
"""Studyloop: local quiz + progress page for StudyVaults.

Serves index.html and a small JSON API. Standard library only, binds to 127.0.0.1.
All vault reads and writes go through studyvault.py.

    python3 server.py --root DIR           # every StudyVault under DIR (default: current folder)
    python3 server.py --vault PATH [...]   # specific StudyVault folder(s)

Every API call takes ?vault=<id>, where <id> is the path from the root to the
folder that holds the StudyVault (e.g. "Fall26/Biology"). GET /api/vaults lists them.
"""
import argparse
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import chats as ch  # noqa: E402
import llm  # noqa: E402
import notes as nt  # noqa: E402
import srs  # noqa: E402
import studyvault as sv  # noqa: E402
import updater as up  # noqa: E402

MINUTES_RE = re.compile(r"(\d{1,3})\s*(?:min\b|minutes?\b|')", re.I)


def task_minutes(t):
    """A to-do's length: its "minutes", or the first "15 min" / "(90 min)" in its text, or None."""
    if t.get("minutes"):
        return t["minutes"]
    m = MINUTES_RE.search(t.get("text") or "")
    return int(m[1]) if m and 0 < int(m[1]) <= 600 else None


def claude_command(folder, prompt=None, resume=None):
    """The shell line that starts an interactive Claude Code session in folder with prompt as its first message,
    or picks up the session with id resume."""
    args = ["--resume", resume] if resume else [prompt]
    return f"cd {shlex.quote(str(folder))} && " + " ".join(shlex.quote(a) for a in [llm.CLAUDE or "claude", *args])


def open_terminal(command):
    """Run command in a new Terminal window (macOS). False where that isn't possible."""
    if sys.platform != "darwin" or not shutil.which("open"):
        return False
    fd, path = tempfile.mkstemp(suffix=".command", prefix="studyloop-")
    with os.fdopen(fd, "w") as f:  # a script file, so the prompt never goes through AppleScript quoting
        f.write(f'#!/bin/zsh -l\nrm -f -- "$0"\n{command}\n')
    os.chmod(path, 0o700)
    return subprocess.run(["open", "-a", "Terminal", path], capture_output=True).returncode == 0


def code_stamp():
    """The app's Python files and when each last changed: differs from CODE_STAMP once the code was edited or
    updated while this server kept running."""
    return sorted((p.name, p.stat().st_mtime_ns) for p in HERE.glob("*.py"))


CODE_STAMP = code_stamp()  # taken at start; a restart (execv) takes it again
RESTARTING_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="1">
<title>Studyloop</title></head><body style="font: 16px system-ui, sans-serif; padding: 2rem">
<p>Studyloop was updated. Restarting&hellip;</p></body></html>"""
FONT_NAMES = {p.name for p in (HERE / "fonts").glob("*.woff2")}
ICON_NAMES = {p.name for p in (HERE / "icons").glob("*.png")}
# installable app: manifest and service worker sit next to index.html
APP_FILES = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
             "/sw.js": ("sw.js", "text/javascript")}

# Open answers on the page: graded by the user (self-check against the model answer) or by one
# short headless call to the model picked on the page (llm.py: Claude, GPT, Gemini or Ollama).
# Nothing runs in the background: each check is one short process.
valid_model, pick_model, run_llm = llm.valid_model, llm.pick_model, llm.run
THEMES = ("light", "dark", "system")
OLD_THEMES = {"tide": "light", "garden": "light"}  # the three themes before light/dark
MAX_BODY = 5_000_000  # bytes; the largest legitimate body is a question bank
# Theme and model live here too, not only in the browser: localStorage is per address, so
# 127.0.0.1:8765, localhost:8765 and another port would each forget the choice.
PREFS_FILE = Path(os.environ.get("STUDY_PREFS") or Path.home() / ".config" / "studyloop" / "prefs.json")
OLD_PREFS_FILE = Path.home() / ".config" / "claude-study" / "prefs.json"  # before the rename to Studyloop
if not os.environ.get("STUDY_PREFS") and not PREFS_FILE.exists() and OLD_PREFS_FILE.is_file():
    try:
        PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(OLD_PREFS_FILE, PREFS_FILE)
    except OSError:
        pass
GRADE_SCHEMA = {
    "type": "object",
    "properties": {
        "correct": {"type": "boolean"},
        "feedback": {"type": "string"},
        "confusion": {"type": "string"},
        "key_point": {"type": "string"},
    },
    "required": ["correct", "feedback", "confusion", "key_point"],
}


def raw_prefs():
    """The whole prefs file (launch.py keeps the notes folder there too)."""
    try:
        d = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def read_prefs():
    """What the page may see and set: theme and model."""
    return clean_prefs(raw_prefs())


def clean_prefs(d):
    out = {}
    theme = OLD_THEMES.get(d.get("theme"), d.get("theme"))
    if theme in THEMES:
        out["theme"] = theme
    if valid_model(d.get("model")):
        out["model"] = d["model"]
    if isinstance(d.get("models"), dict):  # the last model picked for each provider
        per = {k: v for k, v in d["models"].items() if llm.provider(v) == k}
        if per:
            out["models"] = per
    return out


PREFS_LOCK = threading.Lock()  # the page can save twice in a row; the server answers on several threads


def write_prefs(d):
    with PREFS_LOCK:
        prefs = {**raw_prefs(), **clean_prefs(d if isinstance(d, dict) else {})}
        try:
            PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = PREFS_FILE.with_name(PREFS_FILE.name + ".tmp")
            tmp.write_text(json.dumps(prefs, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, PREFS_FILE)  # a reader never sees half a file
        except OSError as e:
            raise ValueError(f"couldn't save preferences: {e}")
        return clean_prefs(prefs)


def index_html():
    """index.html with the saved preferences inlined, so the theme is right before first paint."""
    prefs = json.dumps(read_prefs()).replace("<", "\\u003c")
    html = (HERE / "index.html").read_text(encoding="utf-8")
    return html.replace("<!--STUDY_PREFS-->", f"<script>window.STUDY_PREFS = {prefs};</script>", 1)


def needs_grade(a):
    """An answered question the page couldn't grade and nobody has graded yet: open, or custom without a key."""
    ungraded = a.get("type") == "open" or (a.get("type") == "custom" and a.get("correct") is None)
    return ungraded and bool((a.get("text") or "").strip()) and not a.get("recorded")


def answered(a):
    """Whether a saved answer holds anything: a choice, ticked options, a Kprim true/false or typed text."""
    return (a.get("choice") is not None or bool(a.get("choices"))
            or any(x is not None for x in a.get("tf") or []) or bool((a.get("text") or "").strip()))


def reorder_explanation(text, order, letters=False):
    """Follow a shuffle in an explanation written per item: lines starting "(1)" (Kprim) or "(A)"/"A)" (options).

    order[new] is the old index. Each marked line, with the lines after it up to the next mark, moves to its
    item's new place and gets the new number. Returns the text unchanged when nothing is marked, and None
    when the marks don't cover every item exactly once (the caller then doesn't shuffle)."""
    n = len(order)
    labels = [chr(65 + i) for i in range(n)] if letters else [str(i + 1) for i in range(n)]
    mark = re.compile(r"^(\s*(?:[-*]\s+)?(?:\*\*)?\(?)([A-H]|[a-h])(\))" if letters
                      else r"^(\s*(?:[-*]\s+)?(?:\*\*)?\()(\d)(\))")
    lines = text.split("\n")
    marked = [(i, m) for i, l in enumerate(lines) if (m := mark.match(l))]
    if not marked:
        return text
    found = [m[2].upper() for _, m in marked]
    if sorted(found) != sorted(labels):
        return None
    head = lines[:marked[0][0]]
    blocks = {}
    for k, (i, m) in enumerate(marked):
        end = marked[k + 1][0] if k + 1 < len(marked) else len(lines)
        blocks[labels.index(m[2].upper())] = (m, lines[i:end])
    out = list(head)
    for new, old in enumerate(order):
        m, block = blocks[old]
        label = labels[new] if m[2].isupper() or not letters else labels[new].lower()
        out += [m[1] + label + m[3] + block[0][m.end():]] + block[1:]
    return "\n".join(out)


def lang_word(lang):
    return "German" if lang == "de" else "English"


def question_text(q):
    """The question as plain text for a prompt: prompt, code, lettered options."""
    parts = ["QUESTION:", str(q.get("prompt") or "")]
    if q.get("code"):
        parts += ["", "CODE:", str(q["code"])]
    opts, ans, L = q.get("options") or [], q.get("answer"), "ABCDEFGH"
    if isinstance(opts, list) and opts:
        many = q.get("type") == "multi"
        parts += ["", "OPTIONS (select all that apply):" if many else "OPTIONS:"]
        parts += [f"{L[i]}) {o}" for i, o in enumerate(opts[:8])]
        if isinstance(ans, int) and not isinstance(ans, bool) and 0 <= ans < len(opts):
            parts += [f"CORRECT OPTION: {L[ans]}"]
        elif many and isinstance(ans, list):
            parts += ["CORRECT OPTIONS: " + ", ".join(L[a] for a in ans if isinstance(a, int) and 0 <= a < len(opts))]
    sts = q.get("statements") or []
    if isinstance(sts, list) and sts:
        parts += ["", "STATEMENTS (Kprim: judge each one true or false):"] + [f"{i + 1}. {x}" for i, x in enumerate(sts[:8])]
        if isinstance(ans, list) and len(ans) == len(sts):
            parts += ["CORRECT: " + ", ".join(f"{i + 1} {'true' if a else 'false'}" for i, a in enumerate(ans))]
    if q.get("type") == "custom":
        parts += ["", f"CUSTOM EXERCISE ({q.get('kind') or q.get('widget') or 'interactive'}): the student answers in an "
                      "interactive widget. Its data:", json.dumps(q.get("data") or {}, ensure_ascii=False)[:3000]]
        if q.get("answer") is not None:
            parts += ["CORRECT ANSWER (in the widget's format): " + json.dumps(ans, ensure_ascii=False)[:2000]]
        if q.get("answer_text"):
            parts += ["CORRECT ANSWER, READABLE: " + str(q["answer_text"])]
    if q.get("type") == "numeric":
        unit = f" {q['unit']}" if q.get("unit") else ""
        parts += ["", f"ANSWER IS A NUMBER{(' in' + unit) if unit else ''}."]
        if isinstance(ans, (int, float)) and not isinstance(ans, bool):
            tol = q.get("tolerance")
            parts += [f"CORRECT ANSWER: {ans}{unit}" + (f" (± {tol})" if tol else "")]
    return parts


def ask_claude(q, text, subject, lang, model=None, note=None, code=None):
    """Grade one open answer with the picked model. Returns the GRADE_SCHEMA dict."""
    parts = [
        f"You grade one open exam answer for the course \"{subject}\", like a fair human corrector.",
        "correct is true when the student has the core idea of the model answer, in their own words: a short",
        "or informal answer is fine, and a minor detail left out doesn't make it wrong. correct is false when",
        "the core idea is missing or misunderstood, or when the answer says something that is actually wrong.",
        "The model answer is a short key, not the only right answer: a detail it doesn't mention is NOT a",
        "mistake if it is true for this course. Check such details against the COURSE NOTES below; only call",
        "them wrong if the notes contradict them. If you can't tell, don't hold it against the student.",
        "Write feedback (1-3 sentences, to the student: what was right, then what would make it complete),",
        "confusion (what they actually got wrong, one line, empty if correct) and key_point (the correct idea,",
        "one line) in " + lang_word(lang) + ".", ""] + question_text(q)
    parts += ["", "MODEL ANSWER:", q.get("model_answer") or "(none)"]
    if q.get("explanation"):
        parts += ["", "EXPLANATION:", q["explanation"]]
    if note:
        parts += ["", "COURSE NOTES (the section that covers this question):", note]
    parts += code_context(code)
    parts += ["", "STUDENT ANSWER:", text.strip() or "(empty)"]
    verdict = run_llm("\n".join(parts), model, GRADE_SCHEMA)
    try:
        verdict["correct"] = bool(verdict["correct"])
    except (KeyError, TypeError):
        raise ValueError(f"{llm.label(model)} check failed: no verdict in the answer")
    return verdict


def code_context(code):
    """Prompt lines for code from the notes that the question uses."""
    out = []
    for title, block in code or ():
        out += ["", f"CODE FROM THE COURSE NOTES ({title}):", "```", block, "```"]
    return out


def ask_tutor(subject, lang, message, history=(), question=None, student=None, note=None, model=None, code=None):
    """Answer a free question from the student, with the question and the course notes as context."""
    parts = [
        f"You are a tutor for the university course \"{subject}\". The student is studying for the exam and",
        "asks you something. Answer the question they asked, clearly and briefly (usually under 200 words),",
        f"in {lang_word(lang)} unless they write in another language. Use Markdown; put code in fenced blocks",
        "with indentation kept. Base the answer on the course notes and code below; only if none of it covers",
        "the question, say so (\"the excerpts below don't show ...\") and answer from general knowledge.",
        "You have no tools and only see the excerpts below, not all the notes, so never claim something is",
        "missing from the course."]
    if question:
        parts += ["", "THE PRACTICE QUESTION THEY ARE LOOKING AT"] + question_text(question)
        for k, label in (("model_answer", "MODEL ANSWER"), ("explanation", "EXPLANATION")):
            if question.get(k):
                parts += ["", label + ":", str(question[k])]
        if student:
            parts += ["", "WHAT THE STUDENT ANSWERED:", student]
    if note:
        parts += ["", f"COURSE NOTES ({note[0]}):", note[1]]
    parts += code_context(code)
    if history:
        parts += ["", "CONVERSATION SO FAR:"]
        for h in list(history)[-10:]:
            who = "Student" if h.get("role") == "user" else "Tutor"
            parts += [f"{who}: {str(h.get('text') or '')[:3000]}"]
    parts += ["", "STUDENT'S QUESTION:", message.strip()]
    return run_llm("\n".join(parts), model, timeout=240)


def shuffle_choices(picked):
    """Shuffle options or statements of bank questions, remapping the answer and the explanation's (1)/(A) lines."""
    for q in picked:
        if not q.get("shuffle", True):
            continue
        kprim = q.get("type") == "kprim" and isinstance(q.get("answer"), list)
        if q.get("type") not in ("single", "multi") and not kprim:
            continue
        items = q["statements"] if kprim else q["options"]
        order = list(range(len(items)))
        random.shuffle(order)
        expl = reorder_explanation(q.get("explanation") or "", order, letters=not kprim)
        if expl is None:  # it refers to positions in a way we can't follow: keep the bank's order
            continue
        if q.get("explanation"):
            q["explanation"] = expl
        if kprim:
            q["statements"], q["answer"] = [items[i] for i in order], [q["answer"][i] for i in order]
        else:
            q["options"] = [items[i] for i in order]
            if isinstance(q.get("answer"), int):
                q["answer"] = order.index(q["answer"])
            elif isinstance(q.get("answer"), list):
                q["answer"] = sorted(order.index(a) for a in q["answer"])


class App:
    """The page's view of one vault."""

    def __init__(self, path):
        self.v = sv.Vault(path)
        self.notes = nt.Notes(self.v)
        self.asks = ch.AskStore(self.v.path)
        self.sessions = ch.Sessions(self.v.path.parent)

    def folder(self, slug):
        a = self.v.area(slug or "")
        return a.get("folder") if a else None

    def with_notes(self, qs):
        """Attach the note section that covers each question ("note"; the page shows it after grading)."""
        for q in qs:
            try:
                q["note"] = self.notes.note_for(q, self.folder(q.get("area")))
            except (OSError, ValueError):
                q["note"] = None
        return qs

    @property
    def vault(self):
        return self.v.path

    def need_area(self, slug):
        if not self.v.area(slug):
            raise ValueError(f"unknown area {slug!r}")

    def areas(self):
        out = []
        for a in self.v.areas():
            rows, _ = self.v.concepts(a["slug"])
            out.append({"slug": a["slug"], "title": a["title"], "excluded": bool(a.get("excluded")),
                        "count": len(self.v.bank(a["slug"]).get("questions", [])),
                        "unresolved": sum(r["status"] == "open" for r in rows)})
        return out

    def get_bank(self, slug):
        self.need_area(slug)
        return self.v.bank(slug)

    def sample_round(self, slugs, n, types):
        """Pick n bank questions; weight open concepts ×4 and prefer ones seen less often."""
        seen = {}
        for r in self.v.results():
            for a in r.get("answers", []):
                key = (a.get("area"), a.get("id"))
                seen[key] = seen.get(key, 0) + 1
        pool = []
        for slug in slugs:
            self.need_area(slug)
            rows, _ = self.v.concepts(slug)
            red = {r["name"].lower() for r in rows if r["status"] == "open"}
            for q in self.v.bank(slug).get("questions", []):
                if types and q.get("type") not in types:
                    continue
                w = 4.0 if (q.get("concept") or "").lower() in red else 1.0
                w /= 1 + seen.get((slug, q.get("id")), 0)
                pool.append((w, dict(q, area=slug)))
        picked = []
        while pool and len(picked) < n:
            r = random.uniform(0, sum(w for w, _ in pool))
            for i, (w, _) in enumerate(pool):
                r -= w
                if r <= 0:
                    picked.append(pool.pop(i)[1])
                    break
            else:
                picked.append(pool.pop()[1])
        shuffle_choices(picked)
        return {"id": datetime.now().strftime("bank-%Y%m%d-%H%M%S"), "source": "bank",
                "title": ", ".join(self.v.title(s) for s in slugs), "reveal": True,
                "questions": self.with_notes(picked)}

    def due(self):
        """Today's spaced-repetition numbers for the page (srs.py)."""
        pl = self.v.review_plan()
        bank = self.bank_by_concept()
        todo = pl["due"] + pl["new"][:pl["new_left"]]
        return {**self.v.due_summary(), "round_size": self.v.review_settings()["round_size"],
                "need_question": [{"area": i["area"], "concept": i["concept"]} for i in todo
                                  if srs.key(i["area"], i["concept"]) not in bank],
                "more": len(pl["new"][pl["new_left"]:]) + sum(1 for i in pl["later"] if i["last"] != pl["today"])}

    def bank_by_concept(self):
        out = {}
        for a in self.v.areas():
            for q in self.v.bank(a["slug"]).get("questions", []):
                if (q.get("concept") or "").strip():
                    out.setdefault(srs.key(a["slug"], q["concept"]), []).append(dict(q, area=a["slug"]))
        return out

    def due_round(self, mode="due", n=None):
        """A bank round for the concepts due today (mode "due": due reviews, then today's new concepts)
        or beyond today's plan (mode "more": the next new concepts, then early reviews), one question per
        concept, the one asked longest ago."""
        pl = self.v.review_plan()
        n = n or self.v.review_settings()["round_size"]
        left = pl["new_left"]
        if mode == "more":
            todo = pl["new"][left:] + [i for i in pl["later"] if i["last"] != pl["today"]]
        else:
            todo = pl["due"] + pl["new"][:left]
        bank = self.bank_by_concept()
        asked = {}
        for r in self.v.results():
            for a in r.get("answers", []):
                k = (a.get("area"), a.get("id"))
                asked[k] = max(asked.get(k, ""), r.get("submitted_at") or "")
        picked = []
        for i in todo:
            qs = bank.get(srs.key(i["area"], i["concept"]))
            if not qs:
                continue
            random.shuffle(qs)
            picked.append(min(qs, key=lambda q: asked.get((q["area"], q.get("id")), "")))
            if len(picked) >= n:
                break
        shuffle_choices(picked)
        title = {"de": ("Heute fällig", "Weiterlernen"), "en": ("Due today", "Keep going")}
        t = title.get(self.v.lang, title["en"])[mode == "more"]
        return {"id": datetime.now().strftime("due-%Y%m%d-%H%M%S"), "source": "bank", "title": t,
                "reveal": True, "due_mode": mode, "questions": self.with_notes(picked)}

    def get_round(self, rid):
        if not sv.ID_RE.match(rid):
            raise ValueError("bad round id")
        data = sv.load_json(self.v.bank_dir / "rounds" / f"{rid}.json")
        if not isinstance(data, dict):
            return None
        data.setdefault("id", rid)
        data.setdefault("source", "claude")
        data.setdefault("reveal", False)
        for q in data.get("questions", []):
            ref = q.pop("bank_ref", None)
            if ref:
                bq = self.v.bank_question(ref.get("area", ""), ref.get("id", ""))
                if bq:
                    q.update(dict(bq, area=ref["area"]))
        self.with_notes(data.get("questions", []))
        return data

    def save_results(self, data):
        """data: the results, plus "page": {"round", "answers"} (the round as shown and what the page held),
        which is kept in .rounds/ so the round can be reopened later and its open answers graded."""
        rid = data.get("round_id") or "unknown"
        if not sv.ID_RE.match(rid):
            raise ValueError("bad round id")
        page = data.pop("page", None)
        data["submitted_at"] = datetime.now().isoformat(timespec="seconds")
        if data.get("source") == "bank":
            self.track(data)
        res = self.v.bank_dir / "results"
        sv.write_json(res / f"{rid}.json", data)
        sv.write_json(res / "latest.json", data)
        if isinstance(page, dict) and isinstance((page.get("round") or {}).get("questions"), list) \
                and isinstance(page.get("answers"), list):
            sv.write_json(self.rounds_dir / f"{rid}.json",
                          {"round": page["round"], "answers": page["answers"], "saved": data["submitted_at"]})
        return str(res / f"{rid}.json")

    # ---------- finished rounds: StudyVault/.rounds/<round id>.json (a dot folder: Obsidian and check skip it) ----------
    @property
    def rounds_dir(self):
        return self.v.path / ".rounds"

    def review(self, rid):
        """A submitted round as the page showed it, with its saved results (open answers may still need a grade)."""
        if not sv.ID_RE.match(rid or ""):
            raise ValueError("bad round id")
        snap = sv.load_json(self.rounds_dir / f"{rid}.json")
        res = sv.load_json(self.v.bank_dir / "results" / f"{rid}.json")
        if not isinstance(snap, dict) or not isinstance(res, dict):
            return None
        return {"round": snap.get("round"), "answers": snap.get("answers"), "results": res}

    def reviews(self, limit=8):
        """The latest submitted rounds that can be reopened, newest first."""
        out = []
        for p in self.rounds_dir.glob("*.json") if self.rounds_dir.is_dir() else ():
            res = sv.load_json(self.v.bank_dir / "results" / p.name)
            if not isinstance(res, dict):
                continue
            ans = res.get("answers") or []
            graded = [a for a in ans if a.get("correct") is not None]
            out.append({"id": p.stem, "title": res.get("title") or "", "source": res.get("source") or "",
                        "submitted_at": res.get("submitted_at") or "", "questions": len(ans),
                        "graded": len(graded), "right": sum(bool(a.get("correct")) for a in graded),
                        "to_grade": sum(1 for a in ans if needs_grade(a)) if res.get("source") == "bank" else 0})
        return sorted(out, key=lambda r: r["submitted_at"], reverse=True)[:limit]

    def track(self, data):
        """Bank rounds carry their answer key, so the server records the answers the page graded
        (single, multi, kprim, numeric).

        Each recorded answer gets "recorded": true. "tracked" is true only when nothing is left
        for Claude to grade (no answered open questions)."""
        graded, hits = [], []
        for a in data.get("answers", []):
            area, concept = a.get("area") or "", (a.get("concept") or "").strip()
            if a.get("type") == "open" or a.get("correct") is None or not concept or not self.v.area(area):
                continue  # open answers and custom ones without a key wait for a grade
            q = self.v.bank_question(area, a.get("id")) or {}
            picked = (a.get("choice_text") or "").strip().replace("\n", " ⏎ ")
            graded.append({"area": area, "concept": concept, "correct": bool(a["correct"]),
                           "confusion": f"answered `{picked[:120]}` in a practice round." if picked
                           else "left it unanswered.",
                           "key_point": sv.plain(q.get("explanation"))
                           or f"see {a.get('id')} in question-bank/{area}.json"})
            hits.append(a)
        if graded:
            self.v.record(graded)
            for a in hits:
                a["recorded"] = True
        open_left = sum(1 for a in data.get("answers", []) if needs_grade(a))
        data["tracked"] = open_left == 0
        data["tracked_count"] = len(graded)

    def run_claude(self, data):
        """Open Claude Code in the vault's folder with the user's prompt (e.g. /studyloop-setup ...), or with
        {"resume": session id} continue a Claude Code session of this folder where it was started.
        Returns the command too, so the page can offer it for copying when no Terminal can be opened."""
        if data.get("resume"):
            f = self.sessions.find(str(data["resume"]))  # only a session of this course folder
            if f is None:
                raise ValueError("unknown chat")
            cmd = claude_command(self.sessions.meta(f)["cwd"], resume=f.stem)
            return {"command": cmd, "launched": bool(data.get("launch", True)) and open_terminal(cmd)}
        prompt = (data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("write a prompt first")
        if len(prompt) > 20_000:
            raise ValueError("the prompt is too long")
        cmd = claude_command(self.v.path.parent, prompt)
        return {"command": cmd, "launched": bool(data.get("launch", True)) and open_terminal(cmd)}

    def save_result(self, res_dir, rid, res):
        res["tracked"] = not any(needs_grade(x) for x in res.get("answers", []))
        sv.write_json(res_dir / f"{rid}.json", res)
        latest = sv.load_json(res_dir / "latest.json")
        if isinstance(latest, dict) and latest.get("round_id") == rid:
            sv.write_json(res_dir / "latest.json", res)

    def ungrade(self, data):
        """Take back the grade of one open answer (a misclick): the tracker row, error note and review-log
        line go back to how they were, and the answer can be graded again.

        data: {"round_id", "n"}"""
        rid = data.get("round_id") or ""
        if not sv.ID_RE.match(rid):
            raise ValueError("bad round id")
        res_dir = self.v.bank_dir / "results"
        res = sv.load_json(res_dir / f"{rid}.json")
        if not isinstance(res, dict):
            raise ValueError("this round wasn't saved")
        a = next((x for x in res.get("answers", []) if x.get("n") == data.get("n")
                  and x.get("type") in ("open", "custom")), None)
        if a is None or not a.get("recorded") or a.get("graded_by") not in ("self", "claude"):
            raise ValueError("that answer has no grade to take back")
        undo = a.get("undo")
        if undo:
            self.v.unrecord(undo["entry"], undo["before"])
        elif (a.get("concept") or "").strip() and self.v.area(a.get("area") or ""):
            raise ValueError("this grade was saved before grades could be taken back; fix it in the chat with Claude")
        for k in ("recorded", "graded_by", "graded_model", "feedback", "undo"):
            a.pop(k, None)
        a["correct"] = None
        self.save_result(res_dir, rid, res)
        return {"tracked": res["tracked"]}

    def grade_open(self, data):
        """Grade one open answer of a saved bank round, record it, and update the results file.

        data: {"round_id", "n", "mode": "self"|"claude", "correct": bool (self only)}"""
        rid = data.get("round_id") or ""
        if not sv.ID_RE.match(rid):
            raise ValueError("bad round id")
        res_dir = self.v.bank_dir / "results"
        res = sv.load_json(res_dir / f"{rid}.json")
        if not isinstance(res, dict):
            raise ValueError("this round wasn't saved; submit it first")
        a = next((x for x in res.get("answers", []) if x.get("n") == data.get("n")
                  and x.get("type") in ("open", "custom")), None)
        if a is None:
            raise ValueError("no open or custom answer with that number")
        if a.get("recorded") or (a["type"] == "custom" and a.get("correct") is not None):
            raise ValueError("already graded")
        area = a.get("area") or ""
        q = self.v.bank_question(area, a.get("id")) or {}
        if not q.get("model_answer"):
            raise ValueError("no model answer for this question; grade it in the chat with Claude")
        text = a.get("text") or ""
        mode = data.get("mode")
        if mode == "claude":
            note = None
            try:  # the note section that covers it, so details the short model answer leaves out can be checked
                ref = self.notes.note_for(q, self.folder(area))
                if ref and ref.get("path"):
                    note = self.notes.section_text(ref["path"], ref.get("anchor") or "", limit=5000)[1]
            except Exception:
                pass
            code = self.notes.definitions("\n".join(question_text(q)))
            verdict = ask_claude(q, text, self.v.manifest.get("subject", ""), self.v.lang, data.get("model"), note, code)
        elif mode == "self":
            verdict = {"correct": bool(data.get("correct")), "feedback": "", "confusion": "", "key_point": ""}
        else:
            raise ValueError("mode must be self or claude")
        concept = (a.get("concept") or "").strip()
        if concept and self.v.area(area):
            wrote = text.strip().replace("\n", " ")[:120]
            a["undo"] = {"before": self.v.snapshot(area, concept),
                         "entry": {"date": date.today().isoformat(), "area": area,
                                   "concept": sv.clean_cell(concept), "correct": verdict["correct"]}}
            self.v.record([{
                "area": area, "concept": concept, "correct": verdict["correct"],
                "confusion": verdict.get("confusion") or (f"wrote `{wrote}` in a practice round." if wrote
                                                          else "left it unanswered."),
                "key_point": verdict.get("key_point") or sv.plain(q.get("explanation"))
                or sv.plain(q.get("model_answer")),
            }])
        a.update(correct=verdict["correct"], recorded=True, graded_by=mode)
        if mode == "claude":  # "claude" means "by a model", whichever one was picked
            a["graded_model"] = pick_model(data.get("model"))
        if verdict.get("feedback"):
            a["feedback"] = verdict["feedback"]
        self.save_result(res_dir, rid, res)
        return {"correct": verdict["correct"], "feedback": verdict.get("feedback", ""), "tracked": res["tracked"],
                "recorded": bool(concept)}

    def ask(self, data):
        """Free question to Claude about a question of a round, or about a note. Saved as a thread in .chats/.

        data: {"message", "model", "thread_id" (continue a saved thread; its context and turns are used),
               "key": what the page asks about ("n:<note>", "r:<round>:<n>"),
               "question": {area, id, prompt, code, options, model_answer, explanation} (optional),
               "student": what they answered (optional), "note": {"path", "anchor"} (optional)}"""
        message = str(data.get("message") or "").strip()
        if not message:
            raise ValueError("write a question first")
        tid = str(data.get("thread_id") or "")
        if tid:
            thread = self.asks.get(tid)
            data = {**data, **thread.get("context", {})}
        else:
            ctx = {k: data[k] for k in ("question", "student", "note") if data.get(k)}
            thread = self.asks.new(data.get("key"), ctx, message)
        q = data.get("question") if isinstance(data.get("question"), dict) else None
        if q:  # the page's copy wins (its options may be shuffled); the bank fills in what is missing
            bq = self.v.bank_question(q.get("area") or "", q.get("id") or "") if q.get("id") else None
            keep = ("type", "prompt", "code", "options", "statements", "unit", "tolerance", "answer", "model_answer",
                    "explanation", "kind", "widget", "data", "answer_text")
            given = {k: q[k] for k in keep if q.get(k) not in (None, "", [])}
            if bq and "options" not in given and "prompt" not in given:
                given = dict(bq)
            elif bq:
                for k in ("model_answer", "explanation"):
                    if bq.get(k):
                        given.setdefault(k, bq[k])
            q = given
        note = None
        ref = data.get("note") if isinstance(data.get("note"), dict) else None
        if ref and ref.get("path"):
            note = self.notes.section_text(ref["path"], ref.get("anchor") or "")
        history = [{"role": t["role"], "text": t["text"]} for t in thread["turns"]]
        student = str(data.get("student") or "")[:4000] or None
        code = self.notes.definitions("\n".join(question_text(q)) if q else message)
        answer = ask_tutor(self.v.manifest.get("subject", ""), self.v.lang, message[:4000], history, q, student,
                           note, data.get("model"), code)
        model = pick_model(data.get("model"))
        thread["turns"] += [{"role": "user", "text": message[:4000], "at": ch.now()},
                            {"role": "claude", "text": answer, "at": ch.now(), "model": model}]
        thread["updated"], thread["model"] = ch.now(), model
        self.asks.save(thread)
        return {"answer": answer, "model": model, "thread_id": thread["id"]}

    def chats(self):
        """Every chat of this vault, newest first: saved Ask threads and Claude Code sessions in its folder."""
        out = self.asks.list() + self.sessions.list()
        for c in out:  # a question thread ("r:<round id>:<index>") links back to its round
            m = re.match(r"^r:([A-Za-z0-9_-]+):(\d+)$", c.get("key") or "")
            if m:
                c.update(round=m[1], q=int(m[2]) + 1, round_saved=(self.rounds_dir / f"{m[1]}.json").exists())
        return {"folder": str(self.v.path.parent), "chats": sorted(out, key=lambda c: c["updated"], reverse=True)}

    def chat(self, source, cid):
        if source == "ask":
            return {"source": "ask", **self.asks.get(cid)}
        if source == "code":
            return self.sessions.get(cid)
        raise ValueError("source must be ask or code")

    def delete_chats(self, items):
        """Delete Ask threads and Claude Code sessions: items [{"source": "ask"|"code", "id"}]."""
        if not isinstance(items, list) or not items:
            raise ValueError("nothing to delete")
        deleted, errors = 0, []
        for it in items[:500]:
            it = it if isinstance(it, dict) else {}
            try:
                if it.get("source") == "code":
                    self.sessions.delete(str(it.get("id") or ""))
                elif it.get("source", "ask") == "ask":
                    self.asks.delete(str(it.get("id") or ""))
                else:
                    raise ValueError("source must be ask or code")
                deleted += 1
            except (ValueError, OSError) as e:
                errors.append({"id": it.get("id"), "error": str(e)})
        return {"deleted": deleted, "errors": errors}

    def progress(self):
        st = self.v.stats()
        areas, open_concepts = [], []
        for a in st["areas"]:
            row = {k: a[k] for k in ("slug", "title", "excluded", "attempts", "solved", "tested", "rate", "level", "concepts")}
            row["open"] = len(a["open"])
            row["bank"] = len(self.v.bank(a["slug"]).get("questions", []))
            areas.append(row)
            open_concepts += [dict(r, area=a["slug"], area_title=a["title"]) for r in a["open"]]
        activity = {}
        for r in self.v.results():
            day = (r.get("submitted_at") or "")[:10]
            if day:
                activity[day] = activity.get(day, 0) + sum(1 for a in r.get("answers", []) if answered(a))
        pl = self.v.review_plan()
        schedule = [{k: i[k] for k in ("area", "concept", "status", "due", "overdue")} for i in pl["due"] + pl["later"]]
        return {"areas": areas, "open": open_concepts, "activity": activity, "schedule": schedule,
                "reviews": self.v.due_summary(),
                "total": {"attempts": st["total"], "correct": st["correct"], "rate": st["rate"], "level": st["level"]}}

    def get_tasks(self):
        data = sv.load_json(self.vault / "tasks.json", {"tasks": []})
        tasks = data.get("tasks") if isinstance(data, dict) else None
        tasks = [t for t in tasks if isinstance(t, dict)] if isinstance(tasks, list) else []
        for i, t in enumerate(tasks):  # a hand-written file may leave ids out; page and plan need the same ones
            t["id"] = str(t.get("id") or f"t{i}")
        return {**(data if isinstance(data, dict) else {}), "tasks": tasks}

    def put_tasks(self, data):
        tasks = data.get("tasks")
        if not isinstance(tasks, list):
            raise ValueError("tasks must be a list")
        clean = []
        for t in tasks[:200]:
            if not isinstance(t, dict):
                raise ValueError("each task must be an object")
            text = str(t.get("text", "")).strip()[:160]
            if not text:
                continue
            item = {"id": str(t.get("id") or "")[:40] or f"t{len(clean)}", "text": text, "done": bool(t.get("done"))}
            if t.get("day"):
                try:
                    item["day"] = date.fromisoformat(str(t["day"])).isoformat()
                except ValueError:
                    raise ValueError(f"task {text[:40]!r}: day must be YYYY-MM-DD") from None
            m = t.get("minutes")
            if m not in (None, ""):
                if not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= 600:
                    raise ValueError(f"task {text[:40]!r}: minutes must be a whole number from 1 to 600")
                item["minutes"] = m
            clean.append(item)
        sv.write_json(self.vault / "tasks.json", {"tasks": clean})

    def study_plan(self, today=None):
        """Every day until the exam (or the next two weeks): forecast reviews and new concepts (srs.forecast),
        the to-dos given that day, and an estimated time. Undone to-dos from past days move to today."""
        today = today or date.today()
        cfg = self.v.review_settings()
        f = self.v.forecast(today)
        mpq = cfg["minutes_per_question"]
        days = [dict(d, tasks=[], exam=False) for d in f["days"]]
        exam = f["exam_date"]
        if exam and exam > today.isoformat():
            days.append({"date": exam, "reviews": 0, "p90_reviews": 0, "new": 0, "tasks": [], "exam": True})
        by_date = {d["date"]: d for d in days}
        tasks = self.get_tasks().get("tasks", [])
        unscheduled, late, minutes = [], [], {}
        for t in tasks:
            minutes[t["id"]] = task_minutes(t)
            day = t.get("day")
            if day in by_date:
                by_date[day]["tasks"].append(t["id"])
            elif day and day < today.isoformat():
                if not t.get("done"):
                    days[0]["tasks"].append(t["id"])
                    late.append(t["id"])
            elif not t.get("done") or not day:
                unscheduled.append(t["id"])
        done = {t["id"] for t in tasks if t.get("done")}
        if days and days[0]["date"] == today.isoformat():  # what today's work already did, so the row shows progress
            mine = [e for e in self.v.review_entries() if e.get("date") == days[0]["date"]]
            days[0]["answered"] = len(mine)
            days[0]["answered_right"] = sum(1 for e in mine if e.get("correct"))
            days[0]["tasks_done"] = sum(1 for i in days[0]["tasks"] if i in done)
        for d in days:
            open_ = [i for i in d["tasks"] if i not in done]
            d["untimed"] = sum(1 for i in open_ if not minutes[i])
            d["minutes"] = round((d["reviews"] + d["new"]) * mpq + sum(minutes[i] or 0 for i in open_))
        return {"today": today.isoformat(), "exam_date": exam,
                "days_left": (date.fromisoformat(exam) - today).days if exam else None,
                "minutes_per_question": mpq, "days": days, "unscheduled": unscheduled, "late": late,
                "task_minutes": minutes,
                "totals": {"reviews": sum(d["reviews"] for d in days), "new": sum(d["new"] for d in days),
                           "tasks": sum(1 for t in tasks if not t.get("done")),
                           "minutes": sum(d["minutes"] for d in days)}}


def make_handler(vaults):
    def pick(q):
        vid = q.get("vault", [""])[0]
        if vid in vaults:
            return vaults[vid]
        if not vid and len(vaults) == 1:
            return next(iter(vaults.values()))
        raise ValueError(f"unknown vault {vid!r}; GET /api/vaults")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            sys.stderr.write("[study] " + fmt % args + "\n")

        def send(self, code, body, ctype="application/json", cache=False):
            if not isinstance(body, (bytes, str)):
                body = json.dumps(body, ensure_ascii=False)
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            binary = ctype.startswith(("font/", "image/"))
            self.send_header("Content-Type", ctype + ("" if binary else "; charset=utf-8"))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.send_header("Content-Length", str(len(body)))
            if ctype == "font/woff2":  # public files; lets the sandboxed widget frames (origin "null") use them
                self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                raise ValueError(f"request body must be 0-{MAX_BODY // 1_000_000} MB")
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValueError("request body isn't JSON")
            if not isinstance(data, dict):
                raise ValueError("request body must be a JSON object")
            return data

        def refused(self, method):
            """Why this request may not come from another website, or None if it may be served.

            The server listens on 127.0.0.1 only, but any page in the browser can still send it requests.
            A Host other than our own address means DNS rebinding (a page that can read our answers);
            writes must come from the study page itself: JSON (needs a CORS preflight, which we refuse)
            and, when the browser names it, our own Origin."""
            port = self.server.server_address[1]
            ours = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if (self.headers.get("Host") or "").lower() not in ours:
                return "unknown Host; open the page at http://127.0.0.1:%d/" % port
            if method in ("POST", "PUT"):
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype != "application/json":
                    return "Content-Type must be application/json"
                origin = self.headers.get("Origin")
                if origin is not None and origin.lower() not in {"http://" + h for h in ours}:
                    return "requests from other websites are refused"
            return None

        def handle_any(self, method):
            why = self.refused(method)
            if why:
                return self.send(403, {"error": why})
            url = urlparse(self.path)
            q = parse_qs(url.query)
            p = url.path
            try:
                if method == "GET" and p in ("/", "/index.html"):
                    if code_stamp() != CODE_STAMP:  # the page is read from disk, the API isn't: restart first
                        self.send(503, RESTARTING_HTML.encode(), "text/html")
                        return up.restart_later(self.server)
                    return self.send(200, index_html(), "text/html")
                if method == "GET" and p.startswith("/fonts/"):
                    name = p.rsplit("/", 1)[-1]
                    if name in FONT_NAMES:
                        return self.send(200, (HERE / "fonts" / name).read_bytes(), "font/woff2", cache=True)
                    return self.send(404, {"error": "not found"})
                if method == "GET" and p.startswith("/icons/"):
                    name = p.rsplit("/", 1)[-1]
                    if name in ICON_NAMES:
                        return self.send(200, (HERE / "icons" / name).read_bytes(), "image/png", cache=True)
                    return self.send(404, {"error": "not found"})
                if method == "GET" and p in APP_FILES:
                    name, ctype = APP_FILES[p]
                    return self.send(200, (HERE / name).read_bytes(), ctype)
                if method == "GET" and p == "/api/vaults":
                    ps = llm.providers()
                    return self.send(200, [{"id": k, "path": str(a.vault), "subject": a.v.manifest.get("subject"), "language": a.v.lang,
                                            "claude_check": bool(ps), "providers": ps,
                                            "default_model": llm.default_model()} for k, a in vaults.items()])
                if p == "/api/update":
                    if method == "GET":
                        return self.send(200, up.status(force="check" in q))
                    if method == "POST":
                        res = up.apply()
                        self.send(200, res)
                        return up.restart_later(self.server)
                if method == "POST" and p == "/api/restart":  # launch.py --restart, after editing the code
                    self.send(200, {"ok": True})
                    return up.restart_later(self.server)
                if p == "/api/prefs":
                    if method == "GET":
                        return self.send(200, read_prefs())
                    if method == "PUT":
                        return self.send(200, write_prefs(self.body()))
                app = pick(q) if p.startswith("/api/") else None
                if method == "GET" and p == "/api/areas":
                    return self.send(200, app.areas())
                if method == "GET" and p == "/api/notes":
                    return self.send(200, app.notes.tree())
                if method == "GET" and p == "/api/asset":
                    f = app.notes.asset(q.get("path", [""])[0])
                    return self.send(200, f.read_bytes(), nt.IMAGE_TYPES[f.suffix.lower()], cache=True)
                if method == "GET" and p == "/api/note":
                    return self.send(200, app.notes.read(q.get("path", [""])[0]))
                if method == "POST" and p == "/api/note-ref":
                    d = self.body()
                    qd = d.get("question") if isinstance(d.get("question"), dict) else {}
                    return self.send(200, {"note": app.notes.note_for(qd, app.folder(d.get("area")))})
                if method == "POST" and p == "/api/ask":
                    return self.send(200, app.ask(self.body()))
                if method == "GET" and p == "/api/widgets":
                    d = app.v.widget_dir
                    return self.send(200, sorted(f.stem for f in d.glob("*.html") if sv.SLUG_RE.match(f.stem))
                                     if d.is_dir() else [])
                if method == "GET" and p == "/api/widget":
                    f = app.v.widget_path(q.get("name", [""])[0])
                    if not f.exists():
                        return self.send(404, {"error": f"no widget {f.stem!r} in question-bank/widgets/"})
                    return self.send(200, {"name": f.stem, "source": f.read_text(encoding="utf-8")})
                if method == "GET" and p == "/api/chats":
                    return self.send(200, app.chats())
                if method == "GET" and p == "/api/chat":
                    return self.send(200, app.chat(q.get("source", [""])[0], q.get("id", [""])[0]))
                if method == "POST" and p == "/api/chat-delete":  # {"items": [{source, id}]} or {"id"} (an Ask thread)
                    b = self.body()
                    items = b.get("items") if "items" in b else [{"source": "ask", "id": b.get("id")}]
                    return self.send(200, {"ok": True, **app.delete_chats(items)})
                if method == "GET" and p == "/api/review":
                    r = app.review(q.get("id", [""])[0])
                    return self.send(200, r) if r else self.send(404, {"error": "this round wasn't saved"})
                if method == "GET" and p == "/api/reviews":
                    return self.send(200, {"rounds": app.reviews()})
                if method == "GET" and p == "/api/progress":
                    return self.send(200, app.progress())
                if p == "/api/tasks":
                    if method == "GET":
                        return self.send(200, app.get_tasks())
                    if method == "PUT":
                        app.put_tasks(self.body())
                        return self.send(200, {"ok": True})
                if p.startswith("/api/bank/"):
                    slug = p.rsplit("/", 1)[-1]
                    if method == "GET":
                        return self.send(200, app.get_bank(slug))
                    if method == "PUT":
                        app.v.put_bank(slug, self.body())
                        return self.send(200, {"ok": True})
                if method == "GET" and p == "/api/plan":
                    return self.send(200, app.study_plan())
                if method == "GET" and p == "/api/due":
                    return self.send(200, app.due())
                if method == "GET" and p == "/api/round":
                    if "due" in q:
                        mode = q["due"][0] if q["due"][0] in ("due", "more") else "due"
                        n = int(q["n"][0]) if "n" in q else None
                        return self.send(200, app.due_round(mode, max(1, min(20, n)) if n else None))
                    if "id" in q:
                        r = app.get_round(q["id"][0])
                        return self.send(200, r) if r else self.send(404, {"error": "no such round"})
                    slugs = [s for s in ",".join(q.get("area", [])).split(",") if s]
                    if not slugs:
                        slugs = [a["slug"] for a in app.areas() if a["count"] and not a["excluded"]]
                    types = set(q["types"][0].split(",")) if "types" in q else None
                    n = max(1, min(20, int(q.get("n", ["4"])[0])))
                    return self.send(200, app.sample_round(slugs, n, types))
                if method == "POST" and p == "/api/results":
                    data = self.body()
                    path = app.save_results(data)
                    return self.send(200, {"ok": True, "path": path, "tracked": data.get("tracked", False),
                                           "tracked_count": data.get("tracked_count", 0)})
                if method == "POST" and p == "/api/grade-open":
                    return self.send(200, app.grade_open(self.body()))
                if method == "POST" and p == "/api/ungrade":
                    return self.send(200, app.ungrade(self.body()))
                if method == "POST" and p == "/api/claude-run":
                    return self.send(200, app.run_claude(self.body()))
                return self.send(404, {"error": "not found"})
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            except Exception as e:  # malformed input that slipped past the checks: answer instead of dropping the connection
                self.log_message("error on %s %s: %r", method, self.path, e)
                return self.send(500, {"error": "the server couldn't handle that request"})

        def do_GET(self):
            self.handle_any("GET")

        def do_PUT(self):
            self.handle_any("PUT")

        def do_POST(self):
            self.handle_any("POST")

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".", help="folder to search for StudyVaults (default: current folder)")
    ap.add_argument("--vault", action="append", help="specific StudyVault folder (repeatable)")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    root = Path(args.root).expanduser().resolve()
    paths = [sv.resolve_vault(v) for v in args.vault] if args.vault else sv.find_vaults(root)
    vaults = {}
    for v in paths:
        if not v.is_dir():
            sys.exit(f"not a directory: {v}")
        try:
            vid = str(v.parent.relative_to(root))
        except ValueError:
            vid = v.parent.name
        if vid in ("", "."):
            vid = v.parent.name
        vaults[vid] = App(v)
    if not vaults:
        sys.exit(f"no StudyVault folders under {root}")
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(vaults))
    print(f"[study] http://127.0.0.1:{args.port}/  vaults: {', '.join(vaults)}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
