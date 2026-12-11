"""Optional Gemini review of the port's text files. Advisory only; never decides pass/fail."""
import datetime
import json
import os
import re
import urllib.error
import socket
import time
import urllib.request
from pathlib import Path

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-flash-latest"
FALLBACK_MODEL = "gemini-flash-lite-latest"
MAX_CHARS = 400_000          # well inside Flash's context; keeps the free-tier token budget sane
MAX_FILE_CHARS = 60_000
TEXT_NAMES = re.compile(r"(\.sh|\.bash|\.ini|\.gptk|\.json|\.xml|\.md|\.txt|\.cfg|\.conf|\.py)$", re.I)
PROMPT_FILE = Path(__file__).resolve().parent / "prompt" / "rules.md"
REFERENCE_FILE = Path(__file__).resolve().parent / "prompt" / "reference.md"
MAX_REFERENCE_CHARS = 60_000

# Engine detection -> sections of reference.md (by heading prefix) sent as background.
# The whole reference (~325 KB) is a porting guide; only the part matching the port helps a review.
ENGINES = (
    ("GameMaker (gmloader)", lambda files, sh: any(re.match(r"gmloader", n) for n in files), ["### 1.7.8"]),
    ("Westonpack", lambda files, sh: "weston_pkg" in sh or "westonwrap" in sh, ["### 1.7.4", "### 1.7.5"]),
    ("Godot (FRT)", lambda files, sh: any(n.startswith("frt_") or n.endswith(".pck") for n in files), ["### 1.7.6"]),
    ("LÖVE", lambda files, sh: "love" in files or ".love" in sh or "love_" in sh, ["### 1.7.7"]),
    ("Pyxel", lambda files, sh: "pyxel" in sh, ["### 1.7.9"]),
    ("mkxp-z", lambda files, sh: "mkxp" in sh, ["### 1.7.10"]),
    (".NET / Mono", lambda files, sh: "dotnet" in sh or "mono" in sh, ["### 1.7.11"]),
    ("box64 / box86", lambda files, sh: "box64" in sh or "box86" in sh, ["### 1.7.14"]),
    ("Java", lambda files, sh: "javaruntime" in sh or "zulu" in sh or "JAVA_HOME" in sh, ["### 1.7.15"]),
    ("gl4es (standalone)", lambda files, sh: re.search(r"libgl_(\$\{?CFW_NAME|default)", sh) and "westonwrap" not in sh, ["### 1.7.3"]),
    ("SDL3 via sdl3-sdl2-backend", lambda files, sh: "libsdl3.so.0" in files or "SDL3SHIM" in sh, ["### 1.7.12"]),
    ("Allegro", lambda files, sh: any(n.startswith("liballeg") for n in files), ["### 1.7.16"]),
    ("Qt6", lambda files, sh: "qt6" in sh.lower() or any(n.startswith("libqt6") for n in files), ["### 1.7.17"]),
    ("OHRRPGCE", lambda files, sh: "ohrrpgce" in sh.lower() or any("ohrrpgce" in n for n in files), ["### 1.7.18"]),
    ("Free Pascal (OpenSoldat)", lambda files, sh: "soldat" in sh.lower(), ["### 1.7.19"]),
    ("Python 2 + pygame", lambda files, sh: "python2" in sh or any(n.startswith(("pygame", "libpython2")) for n in files), ["### 1.7.20"]),
)
NATIVE = ["### 1.7.2"]                       # plain native binary: the fallback when no engine matches
ALWAYS = ["### 1.7.1", "### 1.7.13"]         # boilerplate header + conventions, pm_message / pm_show_error
INI_SECTIONS = ["### 1.8.1"]                 # gptokeyb2 .ini


def _sections(text, prefixes):
    """Return the reference sections whose heading starts with one of prefixes, each up to the next heading of the same or higher level."""
    lines, out = text.splitlines(), []
    for pre in prefixes:
        level = pre.count("#")
        for i, l in enumerate(lines):
            if l.startswith(pre):
                j = i + 1
                in_code = False
                while j < len(lines):
                    if lines[j].startswith("```"):
                        in_code = not in_code
                    m = re.match(r"^(#+) ", lines[j])
                    if not in_code and m and len(m.group(1)) <= level:
                        break
                    j += 1
                out.append("\n".join(lines[i:j]))
                break
    return out


def engine_reference(port):
    """Background text for the detected engine(s), or '' when nothing matches or the reference is missing."""
    if not REFERENCE_FILE.exists():
        return ""
    files = {p.name.lower() for p in port.logical_files()}
    sh = "\n".join(port.read_text(s) for s in port.scripts)
    names, prefixes = [], list(ALWAYS)
    for name, detect, secs in ENGINES:
        if detect(files, sh):
            names.append(name)
            prefixes += secs
    if not names:
        names.append("native binary")
        prefixes += NATIVE
    if any(n.endswith(".ini") for n in files) and "GPTOKEYB2" in sh:
        prefixes += INI_SECTIONS
    text = "\n\n".join(_sections(REFERENCE_FILE.read_text(), prefixes))[:MAX_REFERENCE_CHARS]
    if not text:
        return ""
    head = ("## Engine reference" + (f" (detected: {', '.join(names)})" if names else "") + "\n"
            "Background on how such ports are usually built. The rules above win on any conflict. "
            "It describes one project's conventions; a third-party port may legitimately differ, so only report a difference that breaks on a device.\n\n")
    return head + text

SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "severity": {"type": "STRING", "enum": ["error", "warning", "note"]},
            "file": {"type": "STRING"},
            "line": {"type": "INTEGER"},
            "issue": {"type": "STRING"},
            "fix": {"type": "STRING"},
        },
        "required": ["severity", "issue"],
    },
}


def _numbered(text):
    return "\n".join(f"{i:4}| {l}" for i, l in enumerate(text.splitlines(), 1))


def _peer_script(port, timeout=10):
    """The closest merged port's launch script (same kind of port), fetched from PortMaster-New, for a block-by-block comparison."""
    from . import peers
    if not port.scripts:
        return ""
    text = port.read_text(port.scripts[0])
    peer, _ = peers.closest(text, exclude=port.gamedir.name if port.gamedir is not None else None)
    if not peer:
        return ""
    try:
        req = urllib.request.Request(peers.raw_url(peer), headers={"User-Agent": "pmcheck"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(40_000).decode("utf-8", "replace")
    except Exception:
        return ""
    return (f"## Closest merged port: {peer['name']} ({peers.url(peer)}), a merged script of the same kind\n"
            "Compare the port's launch script with it block by block (see the prompt's comparison rule).\n```\n" + body + "\n```")


def build_input(port, findings):
    parts = [f"Today's date: {datetime.date.today().isoformat()}. Dates up to today are not in the future.", "## File tree"]
    files = port.logical_files()
    tree = [f"{port.rel(p)}  ({p.stat().st_size} bytes)" for p in files]
    if len(tree) > 400:
        tree = tree[:400] + [f"... {len(files) - 400} more files"]
    parts.append("\n".join(tree))
    parts.append("## Findings already reported by the rule checker (do not repeat or discuss these)")
    parts.append("\n".join(f"- [{f.severity}] {f.rule} {f.file}:{f.line} {f.message}"
                            + "".join(f"\n    {h}: " + "; ".join(f"line {a}{'-' + str(b) if b != a else ''}" + (f" ({r})" if r else "") for a, b, _, r in items)
                                      for h, items in (f.listing or []) if items)
                            for f in findings) or "(none)")
    if port.scripts:
        from . import templates
        sh = port.read_text(port.scripts[0])
        for key in templates.pick(sh, [p.name for p in files])[:2]:
            parts.append(f"## Template this kind of port should follow: {templates.name(key)}\n```\n{templates.text_of(key)}\n```")
    peer_text = _peer_script(port)
    if peer_text:
        parts.append(peer_text)
    lic_dirs = [p for p in files if re.search(r"(^|/)licen[cs]es?/", port.rel(p))]
    budget = MAX_CHARS
    priority = sorted(
        (p for p in files if TEXT_NAMES.search(p.name) and p not in lic_dirs and p.stat().st_size < 2_000_000),
        key=lambda p: (0 if p.suffix == ".sh" else 1 if p.name in ("port.json", "gameinfo.xml", "README.md") else 2, len(p.parts)),
    )
    for p in priority:
        body = port.read_text(p, MAX_FILE_CHARS * 4)[:MAX_FILE_CHARS]
        chunk = f"## File: {port.rel(p)}\n```\n{_numbered(body)}\n```"
        if len(chunk) > budget:
            break
        budget -= len(chunk)
        parts.append(chunk)
    if lic_dirs:
        parts.append("## Licence files (name + first lines)")
        for p in lic_dirs[:60]:
            head = "\n".join(port.read_text(p, 4000).splitlines()[:5])
            parts.append(f"### {port.rel(p)}\n{head}")
    return "\n\n".join(parts)


# AI findings the model keeps making although rules.md lists them as valid; dropped in code.
def _has(t, *pats):
    return all(re.search(p, t) for p in pats)


KNOWN_FALSE = (
    # harbourmaster appends .squashfs when missing (harbour.py:1172); both spellings are merged
    lambda t: "squashfs" in t and _has(t, r"extension|suffix|remove|without|must not|should not|catalog key"),
    # gptokeyb2 -x (virtual xbox360 pad, config mode off, main.c:245) and -c are both optional: any flag advice is dropped
    lambda t: "gptokeyb" in t and _has(t, r"(?<![\w-])-[xc]\b|xbox|\bini\b|config file|configuration file"),
    # gptokeyb kills with pkill (regex on the 15-char process name); a prefix of the binary matches
    lambda t: _has(t, r"gptokeyb|kill", r"device_arch|\.aarch64|arch suffix"),
    # PortMaster's patch screen is a LOVE app (utils/patcher.txt sources love_11.5), whatever the game's engine
    lambda t: _has(t, r"\blove|löve", r"patcher"),
)


def known_false(it):
    t = f"{it.get('issue', '')} {it.get('fix', '')}".lower()
    # issues that discuss a rule finding (disputes were wrong every time they were seen)
    if re.search(r"\bf\d+\b|rule checker|rule finding", t):
        return True
    return any(f(t) for f in KNOWN_FALSE)


RETRY_CODES = {429, 500, 502, 503, 504, "timeout"}
RETRY_DELAYS = (0, 5, 20)


def _call(model, body, api_key, timeout):
    """Returns (response, error text, HTTP code)."""
    req = urllib.request.Request(
        API.format(model=model), data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r), None, 200
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read())["error"]["message"][:200].rstrip(". ")
        except Exception:
            msg = ""
        hint = {429: ", rate limited", 503: ", Gemini overloaded, try again later",
                404: f", model {model!r} not found, set PMCHECK_GEMINI_MODEL"}.get(e.code, "")
        return None, f"AI review unavailable (HTTP {e.code}{hint}){': ' + msg if msg else ''}.", e.code
    except (TimeoutError, socket.timeout):
        return None, f"AI review unavailable (no answer from {model} within {timeout}s).", "timeout"
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            return None, f"AI review unavailable (no answer from {model} within {timeout}s).", "timeout"
        return None, f"AI review unavailable ({e.__class__.__name__}).", None
    except ValueError as e:
        return None, f"AI review unavailable ({e.__class__.__name__}).", None


def review(port, findings, api_key=None, model=None, timeout=150):
    """Returns a list of dicts, a string explaining a failed review, or None without an API key (no AI section)."""
    api_key = api_key or os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    model = model or os.environ.get("PMCHECK_GEMINI_MODEL", DEFAULT_MODEL)
    system = PROMPT_FILE.read_text() if PROMPT_FILE.exists() else ""
    ref = engine_reference(port)
    if ref:
        system += "\n\n" + ref
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": build_input(port, findings)}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
        },
    }
    models = [model]
    fallback = os.environ.get("PMCHECK_GEMINI_FALLBACK", FALLBACK_MODEL)
    if fallback and fallback != model:
        models.append(fallback)
    resp = err = None
    # PMCHECK_AI_BUDGET (seconds, set by the bot): stop retrying and trying models once it is spent
    budget = os.environ.get("PMCHECK_AI_BUDGET", "")
    stop = time.monotonic() + int(budget) if budget.isdigit() else None
    code = None
    for m in models:
        for delay in RETRY_DELAYS:
            left = stop - time.monotonic() - delay if stop else timeout
            if left < 20:
                err = err or "AI review skipped (time limit)."
                break
            if delay:
                time.sleep(delay)
            resp, err, code = _call(m, body, api_key, min(timeout, int(left)))
            if resp is not None or code not in RETRY_CODES or code == "timeout":
                break
        if resp is not None or code not in RETRY_CODES:
            break
    if resp is None:
        return err
    try:
        text = resp["candidates"][0]["content"]["parts"][0]["text"]
        items = json.loads(text)
    except (KeyError, IndexError, ValueError):
        return "AI review returned no usable answer."
    lengths = {port.rel(p): len(port.read_text(p).splitlines()) for p in port.logical_files() if TEXT_NAMES.search(p.name)}
    out = []
    for it in items if isinstance(items, list) else []:
        if not (isinstance(it, dict) and isinstance(it.get("issue"), str) and it["issue"].strip()):
            continue
        if known_false(it):
            continue
        it = {k: it[k] for k in ("severity", "file", "line", "issue", "fix") if k in it}
        for k in ("issue", "fix", "file"):
            if k in it:
                it[k] = str(it[k])[:500]
        # Drop line numbers that can't exist (models sometimes emit runaway digits).
        line = it.get("line")
        n = lengths.get(it.get("file", ""))
        if not isinstance(line, int) or line < 1 or (n is not None and line > n) or line > 100000:
            it.pop("line", None)
        out.append(it)
    return out[:10]
