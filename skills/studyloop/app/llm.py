"""The language models the page can ask: one short call per check or question, nothing in the background.

Each provider is reached through its own tool, which keeps the login (subscription or API key):
  Claude   the Claude Code CLI (`claude -p`)                model ids: sonnet, opus, claude-opus-4-8, ...
  GPT      OpenAI's Codex CLI (`codex exec`)                openai (its default model), openai:<model id>
  Gemini   Google's Gemini CLI (`gemini -p`)                gemini (its default model), gemini:<model id>
  Ollama   local models through Ollama's HTTP API           ollama:<model name>, e.g. ollama:llama3.2
Every call runs in an empty folder with no tools the model could use to change anything.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


def _list(env):
    return tuple(m.strip() for m in os.environ.get(env, "").split(",") if m.strip())


CLAUDE = os.environ.get("STUDY_CLAUDE") or shutil.which("claude")
CODEX = os.environ.get("STUDY_CODEX") or shutil.which("codex")
GEMINI = os.environ.get("STUDY_GEMINI") or shutil.which("gemini")
OLLAMA_URL = (os.environ.get("STUDY_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")

# Claude: aliases follow the newest model of a family; the full IDs pin one version.
# STUDY_CLAUDE_MODELS (comma-separated) replaces the list; the page also takes any other "claude-..." ID.
ALIASES = ("sonnet", "opus", "haiku", "fable")
DEFAULT_MODELS = ALIASES + (
    "claude-fable-5-2", "claude-fable-5-1",
    "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
    "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-haiku-5-5", "claude-haiku-4-5",
)
MODELS = _list("STUDY_CLAUDE_MODELS") or DEFAULT_MODELS
# The other providers' own defaults are always offered; these add pinned models to the picker.
OPENAI_MODELS = _list("STUDY_OPENAI_MODELS")
GEMINI_MODELS = _list("STUDY_GEMINI_MODELS")
CLAUDE_ID_RE = re.compile(r"^claude-[a-z0-9][a-z0-9.\-]{0,60}(\[1m\])?$")
OTHER_ID_RE = re.compile(r"^(openai|gemini|ollama)(?::([A-Za-z0-9][A-Za-z0-9._:/\-]{0,80}))?$")
DEFAULT = os.environ.get("STUDY_MODEL") or os.environ.get("STUDY_CLAUDE_MODEL") or "sonnet"
NAMES = {"claude": ("Claude", "Claude Code"), "openai": ("GPT", "Codex CLI"),
         "gemini": ("Gemini", "Gemini CLI"), "ollama": ("Ollama", "Ollama")}


def provider(model):
    """'claude', 'openai', 'gemini' or 'ollama' for a valid model id, else None."""
    if not isinstance(model, str):
        return None
    if model in MODELS or model in ALIASES or CLAUDE_ID_RE.match(model):
        return "claude"
    m = OTHER_ID_RE.match(model)
    if not m or (m.group(1) == "ollama" and not m.group(2)):  # Ollama has no default model
        return None
    return m.group(1)


def valid_model(model):
    return provider(model) is not None


_ollama = {"at": 0.0, "models": []}


def ollama_models(max_age=30):
    """Models installed in a running Ollama, [] when it isn't running. Cached for a few seconds."""
    if time.time() - _ollama["at"] < max_age:
        return _ollama["models"]
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=0.6) as r:
            names = [m.get("name") for m in json.load(r).get("models", [])]
        found = sorted({n.removesuffix(":latest") for n in names if isinstance(n, str) and n})
    except (OSError, ValueError, AttributeError):
        found = []
    _ollama.update(at=time.time(), models=[f"ollama:{n}" for n in found if valid_model(f"ollama:{n}")])
    return _ollama["models"]


def providers():
    """The providers this server can reach, with the models to offer for each."""
    out = []
    if CLAUDE:
        out.append(("claude", list(MODELS)))
    if CODEX:
        out.append(("openai", ["openai"] + [f"openai:{m}" for m in OPENAI_MODELS]))
    if GEMINI:
        out.append(("gemini", ["gemini"] + [f"gemini:{m}" for m in GEMINI_MODELS]))
    om = ollama_models()
    if om:
        out.append(("ollama", om))
    return [{"id": p, "name": NAMES[p][0], "via": NAMES[p][1], "models": [m for m in ms if valid_model(m)]}
            for p, ms in out]


def available(p):
    return {"claude": bool(CLAUDE), "openai": bool(CODEX), "gemini": bool(GEMINI),
            "ollama": bool(ollama_models())}.get(p, False)


def default_model():
    """STUDY_MODEL (or STUDY_CLAUDE_MODEL), or the first model of the first provider that is there."""
    if valid_model(DEFAULT) and available(provider(DEFAULT)):
        return DEFAULT
    ps = providers()
    return ps[0]["models"][0] if ps and ps[0]["models"] else DEFAULT


def pick_model(model):
    return model if valid_model(model) else default_model()


def label(model):
    """'Claude', 'GPT', 'Gemini', 'Ollama': who answered, for error messages."""
    return NAMES.get(provider(model) or "claude")[0]


def schema_hint(schema):
    keys = ", ".join(f"{k} ({v.get('type', 'string')})" for k, v in schema.get("properties", {}).items())
    return f"\n\nReply with only a JSON object, no other text and no code fence, with these keys: {keys}."


def parse_json(text):
    """The JSON object in a model's reply, even with a code fence or a sentence around it."""
    text = (text or "").strip()
    try:
        out = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("no JSON object in the answer")
        out = json.loads(text[start:end + 1])
    if not isinstance(out, dict):
        raise ValueError("the answer isn't a JSON object")
    return out


def _proc(cmd, cwd, timeout, who):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{who} took longer than {timeout // 60} minutes; try again")
    except OSError as e:
        raise ValueError(f"couldn't start {who}: {e}")


def _fail(who, out, e):
    msg = [x for x in (out.stderr or out.stdout or "").strip().splitlines() if x.strip()] or [str(e)]
    return ValueError(f"{who} call failed: " + msg[-1][:200])


def run(prompt, model=None, schema=None, timeout=120):
    """Ask one model once. Returns the parsed object (with a schema) or the answer text."""
    model = pick_model(model)
    p = provider(model)
    sub = model.split(":", 1)[1] if ":" in model else ""
    if p == "claude":
        return _claude(prompt, model, schema, timeout)
    if p == "ollama":
        return _ollama_chat(prompt, sub, schema, timeout)
    text = prompt + (schema_hint(schema) if schema else "")
    who = NAMES[p][1]
    tool = CODEX if p == "openai" else GEMINI
    if not tool:
        raise ValueError(f"the {'codex' if p == 'openai' else 'gemini'} command isn't on this server's PATH")
    with tempfile.TemporaryDirectory() as tmp:  # empty cwd: no project files
        if p == "openai":
            last = Path(tmp) / "answer.txt"
            cmd = [tool, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
                   "--output-last-message", str(last)] + (["--model", sub] if sub else []) + [text]
            out = _proc(cmd, tmp, timeout, who)
            answer = last.read_text(encoding="utf-8").strip() if last.exists() else ""
            if out.returncode or not answer:
                raise _fail(who, out, "no answer")
        else:
            cmd = [tool, "-p", text, "--output-format", "json"] + (["--model", sub] if sub else [])
            out = _proc(cmd, tmp, timeout, who)
            try:
                res = json.loads(out.stdout)
                if res.get("error"):
                    raise ValueError((res["error"] or {}).get("message") or "error")
                answer = str(res.get("response") or "").strip()
            except (ValueError, AttributeError) as e:
                if out.returncode:
                    raise _fail(who, out, e)
                answer = (out.stdout or "").strip()  # an older CLI without --output-format
            if not answer:
                raise _fail(who, out, "no answer")
    try:
        return parse_json(answer) if schema else answer
    except ValueError as e:
        raise ValueError(f"{who} call failed: {e}")


def _claude(prompt, model, schema, timeout):
    """One headless Claude Code call: no tools, no MCP servers, no saved session, empty working folder."""
    if not CLAUDE:
        raise ValueError("the claude command isn't on this server's PATH")
    cmd = [CLAUDE, "-p", prompt, "--output-format", "json", "--model", model, "--tools", "",
           "--strict-mcp-config", "--no-session-persistence"]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    with tempfile.TemporaryDirectory() as tmp:  # empty cwd: no project files or CLAUDE.md
        out = _proc(cmd, tmp, timeout, "Claude")
    try:
        res = json.loads(out.stdout)
        if res.get("is_error"):
            raise ValueError(res.get("result") or "error")
        if schema:
            return res.get("structured_output") or parse_json(res.get("result") or "{}")
        return str(res["result"])
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise _fail("Claude", out, e)


def _ollama_chat(prompt, name, schema, timeout):
    body = {"model": name, "stream": False, "messages": [{"role": "user", "content": prompt}]}
    if schema:
        body["format"] = schema
        body["messages"][0]["content"] += schema_hint(schema)
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            answer = str(json.load(r).get("message", {}).get("content") or "").strip()
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error") or str(e)
        except ValueError:
            msg = str(e)
        raise ValueError(f"Ollama call failed: {str(msg)[:200]}")
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError(f"Ollama call failed: {e} (is Ollama running?)")
    if not answer:
        raise ValueError("Ollama call failed: no answer")
    try:
        return parse_json(answer) if schema else answer
    except ValueError as e:
        raise ValueError(f"Ollama call failed: {e}")
