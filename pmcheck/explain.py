"""Per-block explanations for sh.template-diff: what each listed block does and what PortMaster, port.json or the
port's own setup already does instead, so the porter knows why a reviewer asks about it.

explain(ctx, first, last) returns (group, reason) for a block: the group says what to do with it (GROUPS), the reason is
one short sentence. NEEDED blocks are left out of the listing; (None, None) means no specific reason is known. Context is
built once per script by Context(port, script_text, port_json, helpers). Every text describes the script, never the porter.
"""
import json
import re
from functools import lru_cache
from pathlib import Path

from . import data, scriptnorm

GD = r"\"?\$\{?GAMEDIR\}?/"
# shell names that are never the port's own state
_SHELL_WORDS = {"if", "then", "fi", "do", "done", "for", "in", "case", "esac", "local", "export", "echo", "return", "true", "false"}


class Context:
    """What the explanations need to know about the port: its files, its other text, the patcher setup and port.json."""

    def __init__(self, port, text, pj=None, helpers=()):
        self.port = port
        self.text = text
        self.raw = text.splitlines()
        self.pj = pj if isinstance(pj, dict) else {}
        self.gamedir = port.gamedir
        self.helpers = list(helpers)            # [(rel path, text)] of files the script sources from the port folder
        self.others = self._other_text()        # every other small text file of the port, for "is X created anywhere"
        self.patcher = self._patcher()          # (rel path, text) of PATCHER_FILE, or None
        self.dead = self._dead_ranges()         # [(first, last, path)]
        self.dead_names = self._dead_names()    # {name: path} of variables and functions only the dead blocks use
        self.settings = self._settings()        # {variable: file} read from a file the port's setup writes
        self.armhf_vars = self._armhf_vars()    # variables holding the 32-bit loader's glibc version
        self.uncalled = self._uncalled()        # {function: (first, last)} defined but never called
        self.fixed_cases = self._fixed_cases()  # [(first, last, reason)] of case blocks no pattern of which matches the value
        self.repeats = self._repeats()          # {line: earlier line} of a chmod/mkdir the script already ran at its top level
        self.gen = gen_match(self.text)         # the script was written by a generator whose launcher pmcheck knows (templates/gen/)
        self.learn = self._learn_range()        # (first, last) of portmaster-unity's learning run, or None

    def forced(self):
        """Lines template-diff lists even where they look like template or game-specific lines: blocks that never run and
        commands the script already ran. A port has no use for either."""
        out = set()
        spans = [(a, b) for a, b, _ in self.dead] + list(self.uncalled.values()) + [(a, b) for a, b, _ in self.fixed_cases]
        for a, b in spans:
            out.update(range(a, b + 1))
        out.update(self.repeats)
        return {n for n in out if 0 < n <= len(self.raw) and not _filler(self.raw[n - 1])}

    # ---------------------------------------------------------------- port knowledge
    def _uncalled(self):
        out = {}
        for name, (a, b) in functions(self.raw).items():
            word = re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])")
            used = any(word.search(l.split(" #")[0]) for i, l in enumerate(self.raw, 1)
                       if not (a <= i <= b) and not l.strip().startswith("#"))
            if not used:
                out[name] = (a, b)
        return out

    def _literals(self, before):
        """{variable: {values}} of plain literal assignments in the script above line `before` and in the files it sources there."""
        vals = {}
        rx = re.compile(r"^\s*(?:export\s+)?([A-Za-z_]\w*)=(\"[^\"$`]*\"|'[^']*'|[^\s;$`\"']*)\s*(?:#.*)?$")
        texts = [l for l in self.raw[:before - 1]]
        for rel, t in self.helpers:
            base = re.escape(rel.rsplit("/", 1)[-1])
            src = next((i for i, l in enumerate(self.raw, 1) if re.search(r"(?:source|^\s*\.|&&\s*\.)\s+\S*" + base, l) and not l.strip().startswith("#")), None)
            if src and src < before:
                texts += t.splitlines()
        for l in texts:
            m = rx.match(l)
            if m:
                vals.setdefault(m.group(1), set()).add(m.group(2).strip("\"'"))
        return vals

    def _fixed_cases(self):
        """case "${X:-}" in a|b) ... where every assignment of X before it gives one literal value none of the patterns match."""
        import fnmatch
        out = []
        for i, line in enumerate(self.raw):
            m = re.match(r"\s*case\s+\"?\$\{?(\w+)(?::?-[^}]*)?\}?\"?\s+in\b(.*)", line)
            if not m or m.group(1) in data.PM_ENV or m.group(1).startswith(data.PM_ENV_PREFIX):
                continue
            var, n = m.group(1), i + 1
            if re.search(r"\besac\b", line):
                end, body = n, [m.group(2)]
            else:
                end = next((j + 1 for j in range(i + 1, len(self.raw)) if re.match(r"\s*esac\b", self.raw[j])), None)
                if end is None:
                    continue
                body = self.raw[i + 1:end - 1]
            pats = [p for b in body for p in re.findall(r"(?:^|;;)\s*\(?([^()\s;][^();]*?)\)", b)]
            pats = [a.strip().strip("\"'") for p in pats for a in p.split("|")]
            vals = self._literals(n).get(var)
            if not pats or not vals or len(vals) != 1 or any(p == "*" for p in pats):
                continue
            val = next(iter(vals))
            if any(fnmatch.fnmatchcase(val, p) for p in pats):
                continue
            where = next((rel for rel, t in self.helpers if re.search(r"^\s*(?:export\s+)?" + var + r"=", t, re.M)), "the script")
            reason = f"`{where}` sets `{var}={val}`, which none of the case's patterns ({', '.join(f'`{p}`' for p in pats[:4])}) match"
            # an if whose body is only this case goes with it
            first, last = n, end
            j = i - 1
            while j >= 0 and not self.raw[j].strip():
                j -= 1
            if j >= 0 and re.match(r"\s*if\b.*;\s*then\s*$", self.raw[j]):
                k = end
                while k < len(self.raw) and not self.raw[k].strip():
                    k += 1
                if k < len(self.raw) and re.match(r"\s*fi\s*$", self.raw[k]):
                    first, last = j + 1, k + 1
            out.append((first, last, reason))
        return out

    def _repeats(self):
        """chmod/mkdir -p lines that repeat one the script already ran unconditionally (at its top level) above them."""
        out, seen = {}, {}
        top = self._top_level()
        for n, l in enumerate(self.raw, 1):
            s = re.sub(r"\s+#.*$", "", l.strip())
            if not re.match(r"(\$\{?ESUDO\}?\s+)?(chmod\s+(\+x|[0-7]{3,4})|mkdir\s+-p)\s", s):
                continue
            if s in seen:
                out[n] = seen[s]
            elif n in top:
                seen[s] = n
        return out

    def _top_level(self):
        """Line numbers outside any if/for/while/case block, function or subshell."""
        out, depth = set(), 0
        for n, l in enumerate(self.raw, 1):
            s = re.sub(r"\s+#.*$", "", re.sub(r"\"(?:\\.|[^\"\\])*\"|'[^']*'", "S", l.strip()))   # words inside quotes are text
            if not s or s.startswith("#"):
                continue
            opens = len(re.findall(r"(?:^|[;\s])(if|for|while|until|case)\b", s)) + len(re.findall(r"\(\)\s*\{\s*$", s)) + (1 if re.match(r"\(\s", s) and ")" not in s else 0)
            closes = len(re.findall(r"(?:^|[;\s])(fi|done|esac)\b", s)) + (1 if re.match(r"\}\s*$", s) else 0) + (1 if re.match(r"\)", s) else 0)
            if depth == 0 and opens <= closes:
                out.add(n)
            depth = max(0, depth + opens - closes)
        return out

    def _learn_range(self):
        if not self.gen:
            return None
        for i, l in enumerate(self.raw):
            if re.match(r"\s*if\b", l) and "learn.stamp" in l:
                depth = 0
                for j in range(i, len(self.raw)):
                    s = self.raw[j].split(" #")[0]
                    depth += len(re.findall(r"(?:^|[;\s])if\b", s)) - len(re.findall(r"(?:^|[;\s])fi\b", s))
                    if depth <= 0:
                        return i + 1, j + 1
        return None

    def _other_text(self):
        out = []
        if self.gamedir is None:
            return out
        for p in self.port.files():
            if p.suffix.lower() in (".md", ".png", ".jpg", ".xml") or "licen" in str(p).lower() or p in self.port.scripts:
                continue
            try:
                if p.stat().st_size > 512_000:
                    continue
                b = p.read_bytes()
            except OSError:
                continue
            if b[:4] == b"\x7fELF" or b"\x00" in b[:4096]:
                continue
            out.append((self.port.rel(p), b.decode("utf-8", "replace")))
        return out

    def _resolve(self, arg):
        arg = arg.strip("\"'")
        m = re.match(r"\$\{?GAMEDIR\}?/(.+)", arg)
        if m and self.gamedir is not None:
            return self.gamedir / m.group(1)
        return None

    def _patcher(self):
        m = re.search(r"PATCHER_FILE=(\"[^\"]+\"|'[^']+'|\S+)", self.text)
        if not m:
            return None
        p = self._resolve(m.group(1))
        if p is None or not p.is_file():
            return None
        return self.port.rel(p), self.port.read_text(p)

    def exists(self, rel):
        """Is $GAMEDIR/<rel> shipped, or made by anything in the port (another line of the script, a sourced or setup file)?"""
        if self.gamedir is None:
            return True
        rel = rel.rstrip("/")
        if "$" in rel or "*" in rel:
            return True
        if (self.gamedir / rel).exists():
            return True
        # the first missing part of the path is what something would have to create
        parts = rel.split("/")
        k = 0
        while k < len(parts) - 1 and (self.gamedir / "/".join(parts[:k + 1])).exists():
            k += 1
        top = parts[k]
        if top.startswith("."):
            return True   # a dotfile is usually a switch the player or the game creates
        if k == 0 and (not (self.gamedir / "gamedata").is_dir() or re.search(r"\.\w{1,6}$", top)):
            return True   # at the top of the port folder only a port part is "never there": a game file may be the player's
        word = re.compile(r"(?<![\w.-])" + re.escape(top) + r"(?![\w-])")
        guard = re.compile(r"\[\[?\s+-[defrsxw]\s+" + GD + re.escape(rel))
        # made by a line of the script (a creating command that names it); a line that only uses it doesn't count
        maker = re.compile(r"\b(mkdir|touch|cp|mv|ln|tar|unzip|7z\w*|rsync|install|curl|wget)\b|(?<![\d&])>>?\s*(?!&|/dev/null\b)\S")   # 2>/dev/null makes nothing
        for line in self.raw:
            s = line.strip()
            if s.startswith("#") or guard.search(line):
                continue
            if word.search(line) and maker.search(line):
                return True
        # another shell script of the port (a patchscript) makes it only with a creating command too: one that just
        # tests or runs the path (portmaster-unity's setup probing pmhwdec/pmhwdec-test) doesn't make it
        for rel, t in self.others:
            if _shell(rel, t):
                if any(word.search(l) and maker.search(l) for l in t.splitlines() if not l.strip().startswith("#")):
                    return True
            elif word.search(t):
                return True
        return False

    def _dead_ranges(self):
        """Blocks guarded by a test of a port path that isn't shipped and that nothing in the port creates."""
        out = []
        for i, line in enumerate(self.raw):
            m = re.search(r"\[\[?\s+-[defx]\s+" + GD + r"([\w./-]+)\"?\s*\]\]?", line)
            if not m or line.strip().startswith("#") or re.search(r"\[\[?\s+!\s", line) or self.exists(m.group(1)):
                continue
            n = i + 1
            if re.match(r"\s*(el)?if\b", line) and not re.search(r"\bfi\s*$", line):
                depth, end = 0, n
                for j in range(i, len(self.raw)):
                    s = self.raw[j].split(" #")[0]
                    depth += len(re.findall(r"(?:^|[;\s])if\b", s)) - len(re.findall(r"(?:^|[;\s])fi\b", s))
                    if depth <= 0:
                        end = j + 1
                        break
                out.append((n, end, m.group(1)))
            elif "&&" in line[m.end():] or re.match(r"\s*(el)?if\b", line):
                out.append((n, n, m.group(1)))
        return out

    def _dead_names(self):
        """Variables set and functions defined only for the dead blocks: lines using them belong to those blocks."""
        names = {}
        for a, b, path in self.dead:
            for line in self.raw[a - 1:b]:
                for v in re.findall(r"([A-Za-z_]\w*)\+?=", line):
                    if len(v) >= 4 and v not in _SHELL_WORDS:
                        names.setdefault(v, path)
        changed = True
        while changed:
            changed = False
            for name, (a, b) in functions(self.raw).items():
                if name in names:
                    continue
                body = "\n".join(self.raw[a:b - 1])
                hit = next((names[v] for v in names if re.search(r"\b" + re.escape(v) + r"\b", body)), None)
                if hit:
                    names[name] = hit
                    changed = True
        return names

    def _settings(self):
        out = {}
        for line in self.raw:
            m = re.search(r"^\s*(\w+)=\$\((?:cat|head\s+-n\s*1)\s+\"?\$\{?GAMEDIR\}?/([\w.-]+)\"?", line)
            if m and any(re.search(r"(?<![\w-])" + re.escape(m.group(2)) + r"(?![\w-])", t) or re.search(r"(?<![\w-])" + re.escape(m.group(2).rsplit(".", 1)[0].upper()) + r"\b", t)
                         for _, t in self.others):
                out[m.group(1)] = m.group(2)
        return out

    def _armhf_vars(self):
        text = "\n".join(self.raw)
        m = re.search(r"read\s+(?:-\w+\s+)*((?:\w+\s+)+)<\s*<\([^)]*ld-linux-armhf", text)
        return set(m.group(1).split()) if m else set()

    def enclosing_case(self, n):
        """The variable of the case statement line n sits in, or None."""
        depth = 0
        for i in range(n - 2, -1, -1):
            s = self.raw[i].strip()
            if re.match(r"esac\b", s):
                depth += 1
            m = re.match(r"case\s+\"?\$\{?(\w+)", s)
            if m and re.search(r"\besac\b", s):
                continue   # a one-line case holds nothing below it
            if m:
                if depth == 0:
                    return m.group(1)
                depth -= 1
        return None

    def statement(self, n):
        """Line n with the lines its condition continues from (a trailing ||, && or backslash)."""
        i = n - 1
        while i > 0 and re.search(r"(\|\||&&|\\)\s*$", self.raw[i - 1]):
            i -= 1
        j = n - 1
        while j < len(self.raw) - 1 and re.search(r"(\|\||&&|\\)\s*$", self.raw[j]):
            j += 1
        return "\n".join(self.raw[i:j + 1])

    def dead_path(self, n):
        return next((p for a, b, p in self.dead if a <= n <= b), None)

    def comment_above(self, n):
        out = []
        i = n - 2
        while i >= 0 and self.raw[i].strip().startswith("#"):
            out.insert(0, self.raw[i].strip().lstrip("#").strip())
            i -= 1
        return " ".join(out)

    def arch(self):
        a = (self.pj.get("attr") or {}).get("arch")
        if isinstance(a, list):
            return a
        for rel, t in self.others:   # port.json that doesn't parse (port.json.parse reports it): read the field as text
            if rel.endswith("port.json"):
                m = re.search(r'"arch"\s*:\s*\[([^\]]*)\]', t)
                if m:
                    return re.findall(r'"([\w-]+)"', m.group(1))
        return []

    def patcher_line(self, rx):
        if not self.patcher:
            return None
        for n, l in enumerate(self.patcher[1].splitlines(), 1):
            if not l.strip().startswith("#") and re.search(rx, l):
                return f"{self.patcher[0]}:{n}"
        return None

    def setup_env(self):
        for rel, t in self.others:
            if rel.endswith("setup.env"):
                return t
        return ""


def _filler(line):
    """A line with nothing to explain on its own: blank, a comment or a block end."""
    s = re.sub(r"\s+#.*$", "", line.strip())
    return not s or s.startswith("#") or bool(re.fullmatch(r"fi|done|esac|;;|\}|then|do|else|\)", s))


# ---------------------------------------------------------------- launchers written by a generator (templates/gen/)
GEN_DIR = Path(__file__).parent / "templates" / "gen"
GEN_NAMES = {"pmu": "portmaster-unity's launcher (`pmu port new`)"}


def _gen_key(line):
    return scriptnorm.norm(re.sub(r"@@\w+@@", "x", line), None)


@lru_cache(maxsize=None)
def gen_notes(name):
    """{normalized line: pmcheck's note} of a generator's launcher, the note being the comment above the line's group."""
    p = GEN_DIR / f"{name}.sh"
    out, note, prev_comment = {}, None, False
    if not p.exists():
        return out
    for l in p.read_text().splitlines()[1:]:
        s = l.strip()
        if not s:
            note, prev_comment = None, False   # a blank line ends a group (the file's own header has no code under it)
            continue
        if s.startswith("#"):
            text = s.lstrip("#").strip()
            note = f"{note} {text}" if prev_comment and note else text
            prev_comment = True
            continue
        prev_comment = False
        k = _gen_key(l)
        if k and note and not _filler(l):
            out.setdefault(k, note)
    return out


def gen_note_for(name, marker):
    """The note of the generator's first line containing `marker` (normalizing turns paths into P, so match the raw line)."""
    p = GEN_DIR / f"{name}.sh"
    if not p.exists():
        return None
    line = next((l for l in p.read_text().splitlines()[1:] if marker in l and not l.strip().startswith("#")), None)
    return gen_notes(name).get(_gen_key(line)) if line else None


def gen_match(text):
    """The generator (templates/gen/<name>.sh) whose launcher this script was made from, or None: at least 25 of its lines."""
    keys = {_gen_key(l) for l in text.splitlines() if not _filler(l)}
    for p in sorted(GEN_DIR.glob("*.sh")) if GEN_DIR.is_dir() else []:
        if len(keys & set(gen_notes(p.stem))) >= 25:
            return p.stem
    return None


def _shell(rel, text):
    """Is this port file a shell script (by name or its #! line)?"""
    return rel.endswith((".sh", ".env")) or rel.rsplit("/", 1)[-1] == "patchscript" or bool(re.match(r"#!\s*\S*\b(ba|da)?sh\b", text))


def functions(raw):
    """name -> (first line, last line), 1-based, of top-level shell functions."""
    out, cur = {}, None
    for n, l in enumerate(raw, 1):
        m = re.match(r"\s*(?:function\s+)?(\w+)\s*\(\)\s*\{?\s*$", l)
        if cur is None and m:
            cur = (m.group(1), n)
        elif cur is not None and re.match(r"\}\s*$", l):
            out[cur[0]] = (cur[1], n)
            cur = None
    return out


# ---------------------------------------------------------------- the explanations, most specific first
NEEDED = ("needed", None)
# group -> heading in the listing, in this order; None: no explainer knows the block
GROUPS = {
    "dead": "Never runs",
    "drop": "Can go (PortMaster, port.json or the port's own setup already does it)",
    "shorter": "Shorter form",
    "fix": "Needs a fix",
    "ask": "Needs the crew's OK",
    "ok": "Fine as it is (the port's own settings)",
    "gen": "Fine as it is (from the generator that wrote the script; a one-line comment above each block helps reviewers)",
    None: "Not in the template, no known reason (a one-line comment saying what it does is enough)",
}


def _dead(ctx, n, block):
    for k in range(n[0], n[1] + 1):
        p = ctx.dead_path(k)
        if p:
            return "dead", f"`{p}` isn't in the port and nothing creates it (unless the game does)"
    path = next((p for v, p in ctx.dead_names.items() if re.search(r"\b" + re.escape(v) + r"\b", block)), None)
    path = path or next((ctx.dead_names[f] for f, (a, b) in functions(ctx.raw).items() if f in ctx.dead_names and a <= n[0] <= b), None)
    if path:
        return "dead", f"only used by the `{path}` block, which never runs"
    for f, (a, b) in ctx.uncalled.items():
        if a <= n[0] <= b:
            return "dead", f"`{f}()` is defined but nothing calls it"
    for a, b, reason in ctx.fixed_cases:
        if a <= n[0] <= b:
            return "dead", reason
    return None


def _repeat(ctx, n, block):
    """chmod/mkdir -p the script already ran unconditionally above."""
    if n[0] in ctx.repeats:
        return "drop", f"line {ctx.repeats[n[0]]} already does the same"
    return None


def _learn_isolation(ctx, n, block):
    """portmaster-unity's learning run started with the player's own HOME (the generator's launcher gives it a throwaway one)."""
    if not ctx.learn or not (ctx.learn[0] <= n[0] <= ctx.learn[1]):
        return None
    st = ctx.statement(n[0])
    if re.search(r"\bexport\b[^\n]*\bUA_JIT_WARM=learn\b", st):
        sub = "\n".join(ctx.raw[n[0] - 1:ctx.learn[1]])
        sub = sub[:sub.find(")") + 1] if ")" in sub else sub
        missing = [v for v in ("HOME", "SDL_AUDIODRIVER") if not re.search(r"\b" + v + r"=", sub)]
        if missing:
            return "fix", ("the learning run starts the game with "
                           + " and ".join({"HOME": "the player's own `HOME`", "SDL_AUDIODRIVER": "sound on"}[v] for v in missing)
                           + "; portmaster-unity's launcher runs it with `HOME` and the `XDG_*` folders inside the throwaway `$L` folder and "
                           "`SDL_AUDIODRIVER=dummy`, so it touches nothing of the player's and stays silent")
    return None


def _learn_section(ctx, n, block):
    """Every line of portmaster-unity's learning run, even one a line rule would call unneeded: it is one feature."""
    if ctx.learn and ctx.learn[0] <= n[0] <= ctx.learn[1]:
        return _generator(ctx, n, block)
    return None


def _generator(ctx, n, block):
    """A line of the launcher a generator wrote (templates/gen/): its section's note."""
    if not ctx.gen:
        return None
    who = GEN_NAMES.get(ctx.gen, ctx.gen)
    notes = gen_notes(ctx.gen)
    learn = gen_note_for(ctx.gen, "learn.stamp")
    if ctx.learn and ctx.learn[0] <= n[0] <= ctx.learn[1] and learn:
        return "gen", f"from {who}: {learn}"
    note = notes.get(_gen_key(block.splitlines()[0])) if block.strip() else None
    if note:
        return "gen", f"from {who}: {note}"
    return None


def _needed_export(ctx, n, block):
    """`export A B C` before the patcher: needed when the setup reads them."""
    m = re.fullmatch(r"\s*export((?:\s+[A-Za-z_]\w*)+)\s*", block)
    if not m or not ctx.patcher:
        return None
    if all(v in ("GAMEDIR", "controlfolder") or re.search(r"\$\{?" + v + r"\b", ctx.patcher[1]) for v in m.group(1).split()):
        return NEEDED
    return None


def _patcher_questions(ctx, n, block):
    """PATCHER_QUESTIONS for a questions file the port ships: the Patcher's own way to ask setup questions."""
    m = re.search(r"\[\[?\s+-f\s+" + GD + r"([\w./-]+)\"?\s*\]\]?\s*&&\s*export\s+PATCHER_QUESTIONS=", block)
    if m and ctx.gamedir is not None and (ctx.gamedir / m.group(1)).is_file():
        return NEEDED
    return None


def _log_rotation(ctx, n, block):
    if re.search(r"\b(mv|cp)\b[^#\n]*log\.txt[^#\n]*\blog[\w.]*\.(txt|log)|log\.(prev|old|bak|1)\b", block):
        return "drop", "keeps the previous log, a testing aid; testers send the log.txt of the run that failed"
    return None


def _device_echo(ctx, n, block):
    if re.search(r"^\s*(echo|printf)\b", block, re.M) and re.search(r"\$\{?(CFW_NAME|DEVICE_NAME|DISPLAY_WIDTH|DEVICE_RAM)|/proc/meminfo", block):
        return "drop", "writes the device details to the log, a testing aid; testers name their device anyway"
    return None


def _arch_check(ctx, n, block):
    if not re.search(r"\buname\s+-m\b|\$\{?DEVICE_ARCH\}?\"?\s*!?=+\s*\"?(aarch64|armhf|x86_64)|(aarch64|armhf|x86_64)\"?\s*!?=+\s*\"?\$\{?DEVICE_ARCH", block):
        return None
    arch = ctx.arch()
    t = re.search(r"\$\{?DEVICE_ARCH\}?\"?\s*(!?)=+\s*\"?(aarch64|armhf|x86_64)\b|\b(aarch64|armhf|x86_64)\"?\s*(!?)=+\s*\"?\$\{?DEVICE_ARCH\b", block)
    if t and not re.search(r"\buname\s+-m\b", block):
        if len(arch) > 1:
            return "ok", f"picks this architecture's build; port.json's `\"arch\": {json.dumps(arch)}` lists several"
        if not arch:
            return "shorter", "set port.json's `arch` instead; PortMaster then only offers the port where it runs"
        neg, lit = (t.group(1), t.group(2)) if t.group(2) else (t.group(4), t.group(3))
        if (lit == arch[0]) != bool(neg):
            return "drop", f"always true: port.json's `\"arch\": {json.dumps(arch)}` only offers the port on {arch[0]}"
        return "dead", f"never true: port.json's `\"arch\": {json.dumps(arch)}` only offers the port on {arch[0]}"
    if arch:
        return "drop", f"port.json's `\"arch\": {json.dumps(arch)}` already keeps PortMaster from offering the port elsewhere"
    return "shorter", "set port.json's `arch` instead; PortMaster then only offers the port where it runs"


def _dev_nodes(ctx, n, block):
    if re.search(r"\b(chmod|chgrp|chown)\b[^#\n]*(?<![>&\d])\s/dev/(?!null\b)|/dev/(?!null\b)[\w/]+\s+/dev/(?!null\b)", block):
        return "ask", "changes system device permissions; a port leaves the CFW as it is, even if it undoes the change on exit"
    return None


def _trap_exit(ctx, n, block):
    m = re.search(r"^\s*trap\s+(['\"])(.*?)\1\s+EXIT\b", block, re.M)
    if not m:
        return None
    if "pm_message_end" not in m.group(2):
        return "fix", "replaces funcs.txt's EXIT trap, so `pm_message_end` no longer runs and a message card can stay up; add it to the trap"
    own = [f for f in functions(ctx.raw) if re.search(r"\b" + re.escape(f) + r"\b", m.group(2))]
    what = ", ".join(f"`{c}`" for c in own) or "its own clean-up"
    return None if not own else ("drop", f"replaces funcs.txt's EXIT trap only to run {what}; it goes when that block goes")


def _env_guard(ctx, n, block):
    if not re.search(r"\[\[?\s+-[nz]\s+\"?\$\{(\w+)\+x\}\"?\s*\]\]?\s*(?:\|\||&&)\s*export\s+\1=", block):
        return None
    where = "port.env" if any(r.endswith("port.env") for r, _ in ctx.helpers) else "the script"
    return "shorter", f"from the menu only the default ever applies: plain `export NAME=value` lines in {where}"


def _controller_default(ctx, n, block):
    if re.search(r"SDL_GAMECONTROLLERCONFIG=\"?\$\{SDL_GAMECONTROLLERCONFIG:?-", block):
        return "shorter", "`get_controls` already sets the mapping: `export SDL_GAMECONTROLLERCONFIG=\"$sdl_controllerconfig\"`"
    return None


def _knob(ctx, n, block):
    """${X:-default} / ${X:-} of a variable nothing in the port sets."""
    for m in re.finditer(r"\$\{([A-Z][A-Z0-9_]*):?-([^}]*)\}", block):
        v = m.group(1)
        if v in data.PM_ENV or v.startswith(data.PM_ENV_PREFIX) or v.startswith(("LD_", "HOME")):
            continue
        own = set(block.splitlines())   # the block's own `case ... export X=...` doesn't set X beforehand
        assigned_elsewhere = any(re.search(r"(?:^|[\s;(&|])(?:export\s+)?" + v + r"=(?!\"?\$\{" + v + r")", line)
                                 for _, t in [("", ctx.text)] + ctx.helpers
                                 for line in t.splitlines() if not line.strip().startswith("#") and line not in own)
        assigned_elsewhere = assigned_elsewhere or any(re.search(r"\$\{" + v + r":?=", line) for line in ctx.raw if line not in own)
        if assigned_elsewhere:
            continue
        tested = re.search(r"\bcase\s+\"?\$\{" + v + r":?-\}|\[\[?\s+(-[nz]\s+)?\"?\$\{" + v + r":?-\}", block)
        if tested or not m.group(2):
            return "dead", f"nothing in the port sets `{v}`, and players can't set it from the menu"
        return "shorter", f"players can't set `{v}` from the menu, so only the default applies: `{v}={m.group(2)}`"
    return None


def _setup_cleanup(ctx, n, block):
    if not re.search(r"\brm\s+-\w*r", block) or not re.search(r"setup|donor|patch", block):
        return None
    where = ctx.patcher_line(r"\brm\s+-\w*r[^#;]*donor") or ctx.patcher_line(r"\brm\s+-\w*r[^#;]*\"\$S\"")
    if where:
        return "drop", f"the setup already deletes these folders when it finishes ({where})"
    return None


def _migration(ctx, n, block):
    c = ctx.comment_above(n[0]).lower()
    if re.search(r"\b(older|earlier|previous|old)\s+(release|version|install|setup)|set up by an older|from an older", c):
        return "drop", "for installs by an earlier release of the port; a port that isn't released yet has none"
    return None


def _answers(ctx, n, block):
    if not re.search(r"answers\.env", block):
        return None
    env = ctx.setup_env()
    if re.search(r"^\s*QUESTIONS=(''|\"\")?\s*$", env, re.M):
        return "drop", "setup.env says the port asks no questions (`QUESTIONS=''`), so answers.env is empty"
    envs = re.findall(r"^\s*Q_\w+_ENV=(\S*)\s*$", env, re.M)
    if envs and all(e in ("''", '""', "") for e in envs):
        return "drop", "every setup answer is used during the setup only (all `Q_*_ENV` are empty), so answers.env is empty"
    return None


def _patcher_guard(ctx, n, block):
    if re.search(r"\[\[?\s+-f\s+\"?\$\{?controlfolder\}?/utils/patcher\.txt", block):
        return "drop", "PortMaster always ships utils/patcher.txt; the Patcher template sources it without a test"
    # patcher="$controlfolder/utils/patcher.txt"; [ -f "$patcher" ] || patcher="$controlfolder/patcher.txt"; if [ -f "$patcher" ] ... else <run the patchscript>
    fb = re.search(r"(\w+)=[\"']?\$\{?controlfolder\}?/utils/patcher\.txt\b.*\n?.*\b\1=[\"']?\$\{?controlfolder\}?/patcher\.txt", ctx.text)
    if re.search(r"\$\{?controlfolder\}?/patcher\.txt", block) or (fb and re.search(r"(?:source|\.)\s+[\"']?\$\{?" + fb.group(1) + r"\b", block)):
        return "drop", ("the fallback to `$controlfolder/patcher.txt` names a file PortMaster doesn't have, and the `else` branch runs the setup without "
                        "PortMaster's progress screen; the Patcher template sources `utils/patcher.txt` with no test and no fallback")
    # the same patchscript started directly, beside the patcher (the else branch of the fallback above)
    pf = re.search(r"PATCHER_FILE=[\"']?([^\"'\s;]+)", ctx.text)
    if pf and "/" in pf.group(1) and re.search(r"(?:^|\s)[\"']?" + re.escape(pf.group(1)) + r"[\"']?(?:\s|$)", block) and not re.search(r"\b(export|chmod)\b|PATCHER_FILE=", block):
        return "drop", "runs the setup without PortMaster's patcher, so the player sees no progress and no failure message; PortMaster always has `utils/patcher.txt`"
    return None


def _bg_wait(ctx, n, block):
    """game & pid=$!; wait $pid with no trap using $pid: the same as starting the game in the foreground."""
    m = re.fullmatch(r"\s*(\w+)=\$!\s*", block)
    if not m:
        return None
    ref = r"\$\{?" + m.group(1) + r"\b"
    # any use of the pid other than `wait $pid` (kill -0 polling, kill -TERM, a trap) needs the background start
    other = [l for l in ctx.text.splitlines() if re.search(ref, l) and not re.fullmatch(r"\s*wait\s+\"?" + ref + r"\}?\"?\s*(;.*)?", l)]
    if re.search(r"^\s*wait\s+\"?" + ref, ctx.text, re.M) and not other:
        return "shorter", "starting the game with `&` and waiting for it at once is the same as starting it in the foreground, as the template does (no `trap` uses the process id)"
    return None


def _needed_patcher_vars(ctx, n, block):
    """export PATCHER_FILE/GAME/TIME/QUESTIONS: the Patcher template's own variables."""
    if re.fullmatch(r"\s*export(\s+PATCHER_\w+=(\"[^\"]*\"|'[^']*'|\S+))+\s*", block):
        return NEEDED
    return None


def _self_export(ctx, n, block):
    m = re.fullmatch(r"\s*export\s+(\w+)=\"?\$\{?(\w+)(?::-)?\}?\"?\s*", block)
    if m and m.group(1) == m.group(2):
        return "drop", f"exports `{m.group(1)}` with the value it already has; nothing changes"
    return None


def _armhf_check(ctx, n, block):
    names = ctx.armhf_vars
    st = ctx.statement(n[0])
    if re.search(r"ld-linux-armhf\.so\.3\s+--version|1s/\.\*version", st) or (names and any(re.search(r"\b" + v + r"\b", st) for v in names)):
        return "shorter", ("the Unity template does this 32-bit check in two lines: "
                           "`read -r major minor < <(/lib/ld-linux-armhf.so.3 --version ...)` and `[ $((major * 1000 + minor)) -ge 2035 ]`")
    return None


def _setting(ctx, n, block):
    var = next((v for v in ctx.settings if re.search(r"\$\{?" + v + r"\b|^\s*" + v + r"=", block, re.M)), None) or \
        (ctx.enclosing_case(n[0]) if ctx.enclosing_case(n[0]) in ctx.settings else None)
    if var:
        return "ok", f"uses the `{ctx.settings[var]}` setting the setup saved"
    return None


def _unset_unset(ctx, n, block):
    """unset X of a variable nothing in the port sets: it is never there when the port starts from the menu."""
    m = re.fullmatch(r"\s*unset\s+((?:(?:[A-Z]\w*|\$\{![A-Z]\w*[*@]\})\s*)+)", block)
    if not m:
        return None
    names = m.group(1).split()   # X, or ${!X*}: every variable whose name starts with X
    lines = [line for _, t in [("", ctx.text)] + ctx.helpers for line in t.splitlines() if not line.strip().startswith("#")]
    for w in names:
        v = re.sub(r"^\$\{!|[*@]\}$", "", w)
        if v in data.PM_ENV or v.startswith(data.PM_ENV_PREFIX) or v.startswith(("LD_", "HOME")):
            return None
        rx = r"(?:^|[\s;(&|])(?:export\s+)?" + re.escape(v) + (r"\w*=" if w.startswith("${!") else r"=")
        if any(re.search(rx, line) for line in lines):
            return None
    what = f"`{names[0]}`" if len(names) == 1 else "these variables"
    return "drop", f"nothing in the port sets {what}, and a port started from the menu doesn't inherit {'it' if len(names) == 1 else 'them'}"


def _recheck_setup(ctx, n, block):
    st = ctx.statement(n[0])
    if re.search(r"(\.ready|\.setup_done)\b", st) and len(re.findall(r"\[\s+!?\s*-[sfe]\s", st)) >= 3:
        return "shorter", "the setup writes its done-marker only after it finished; testing the files it made again repeats the setup's own check"
    return None


def _kill_gptokeyb(ctx, n, block):
    if re.search(r"\b(kill|pkill|killall)\b[^#\n]*gptokeyb", block):
        return "drop", "PortMaster's patcher and `pm_finish` stop gptokeyb themselves (`pm_gptokeyb_finish`)"
    return None


def _patcher_env(ctx, n, block):
    """export GAMEDIR DEVICE_ARCH ... (names only) before the patcher: the patchscript runs as a child and reads them."""
    m = re.fullmatch(r"\s*export((?:\s+[A-Za-z_]\w*)+)\s*", block)
    if not m or not ctx.patcher:
        return None
    names = m.group(1).split()
    if all(re.search(r"\$\{?" + v + r"\b", ctx.patcher[1]) for v in names):
        return NEEDED
    return None


def _runtime_copy(ctx, n, block):
    """[ -f "$controlfolder/libs/x.squashfs" ] || X="$GAMEDIR/.../x.squashfs": a runtime copy shipped in the port (runtime.bundled)."""
    if re.search(r"\w+=[\"']?\$\{?GAMEDIR\}?/[^\s\"']*\.squashfs", block):
        return "drop", "falls back to a copy of the runtime shipped in the port; PortMaster provides runtimes from `$controlfolder/libs` (see `runtime.bundled`)"
    return None


# ---------------------------------------------------------------- the port's own files named in the script
_ARCHIVE = r"\.(tar\.gz|tgz|tar\.xz|tar\.bz2|tar|zip|7z|exe)"
_UNPACK = re.compile(r"\b(gunzip|tar|unzip|7z\w*|xz|bzip2)\b")


def _value(ctx, var):
    """The literal value of the script's first plain `var=...` assignment, quotes stripped, or None."""
    for line in ctx.raw:
        m = re.match(r"\s*(?:export\s+)?" + re.escape(var) + r"=(\"[^\"]*\"|'[^']*'|[^\s;#]+)\s*(?:#.*)?$", line)
        if m:
            return m.group(1).strip("\"'")
    return None


def _port_file(ctx, value):
    """The shipped port file a value names ("minife.${DEVICE_ARCH}", "$GAMEDIR/x.sf2"), as a path relative to the game folder, or None."""
    if ctx.gamedir is None or not value:
        return None
    for arch in dict.fromkeys(ctx.arch() + ["aarch64", "armhf", "x86_64"]):
        v = re.sub(r"\$\{?DEVICE_ARCH\}?", arch, value)
        v = re.sub(r"^\$\{?GAMEDIR\}?/", "", v)
        if v.startswith("./"):
            v = v[2:]
        if "$" in v or "*" in v or v.startswith("/") or not v:
            continue
        try:
            if len(v) < 200 and (ctx.gamedir / v).is_file():
                return v
        except OSError:
            continue
    return None


def _run_value(ctx, word):
    """The shipped file a command word runs ("./$FRONTEND", "./minife.aarch64", "$GAMEDIR/x"), or None."""
    w = word.strip("\"'")
    w = re.sub(r"^\./", "", w)
    m = re.fullmatch(r"\$\{?(\w+)\}?", w)
    if m and m.group(1) not in ("GAMEDIR",):
        w = _value(ctx, m.group(1)) or ""
    return _port_file(ctx, w)


def _statements(ctx):
    """[(first line, last line, text)] of the script's statements, continuation lines (a trailing backslash) joined."""
    out, i = [], 0
    while i < len(ctx.raw):
        j = i
        while j < len(ctx.raw) - 1 and ctx.raw[j].rstrip().endswith("\\"):
            j += 1
        out.append((i + 1, j + 1, " ".join(l.rstrip().rstrip("\\") for l in ctx.raw[i:j + 1])))
        i = j + 1
    return out


def _launcher_word(ctx, text):
    """The shipped program a statement runs (after if/!/env/VAR=value/$ESUDO prefixes), or None."""
    try:
        import shlex
        toks = shlex.split(text, comments=True, posix=False)
    except ValueError:
        return None
    for t in toks:
        if t in ("if", "elif", "!", "env", "then", "$ESUDO", "${ESUDO}", "exec") or re.fullmatch(r"[A-Za-z_]\w*=\S*", t):
            continue
        return _run_value(ctx, t)
    return None


def _handoffs(ctx):
    """{variable: (first line, last line, launcher)} of a file the port's own launcher (a game, mod or language picker) writes its
    choice to, passed as an argument or exported just before, that the script reads back afterwards."""
    out = {}
    reads = lambda v, lines: any(re.search(r"<\s*\"?\$\{?" + v + r"\b|\$\((?:cat|head\b[^)]*|<)\s*\"?\$\{?" + v + r"\b", l) for l in lines)
    for a, b, text in _statements(ctx):
        if text.strip().startswith("#"):
            continue
        launcher = _launcher_word(ctx, text)
        if not launcher:
            continue
        cand = set(re.findall(r"\$\{?([A-Za-z_]\w*)\}?", text))
        cand |= {m.group(1) for l in ctx.raw[max(0, a - 4):a - 1] for m in [re.match(r"\s*export\s+(\w+)=", l)] if m}
        for v in cand - {"GAMEDIR", "BINARY", "DEVICE_ARCH", "ESUDO", "controlfolder"}:
            val = _value(ctx, v) or ""
            if re.match(r"\$\{?GAMEDIR\}?/", val) and not _port_file(ctx, val) and reads(v, ctx.raw[b:]):
                out[v] = (a, b, launcher)
    return out


def _loop_input(ctx, n):
    """The variable the while loop holding line n reads from (`done < "$F"`), or None."""
    depth = 0
    start = None
    for i in range(n - 1, -1, -1):
        s = ctx.raw[i].strip()
        if re.match(r"done\b", s) and i != n - 1:
            depth += 1
        if re.match(r"while\b.*\bdo\s*$", s):
            if depth == 0:
                start = i
                break
            depth -= 1
    if start is None:
        return None
    depth = 0
    for j in range(start, len(ctx.raw)):
        s = ctx.raw[j].strip()
        if re.match(r"while\b.*\bdo\s*$", s):
            depth += 1
        m = re.match(r"done\b(?:\s*<\s*\"?\$\{?(\w+)\}?\"?)?", s)
        if m:
            depth -= 1
            if depth == 0:
                return m.group(1) if j + 1 >= n else None
    return None


def _port_file_name(ctx, n, block):
    """NAME=minife.${DEVICE_ARCH}: a shell variable naming a file the port ships, like BINARY."""
    m = re.fullmatch(r"\s*([A-Za-z_]\w*)=(\"[^\"]*\"|'[^']*'|[^\s;]+)\s*", block)
    if m and _port_file(ctx, m.group(2).strip("\"'")):
        return NEEDED
    return None


def _soundfont(ctx, n, block):
    m = re.fullmatch(r"\s*export\s+SDL_SOUNDFONTS=(\"[^\"]*\"|'[^']*'|\S+)\s*", block)
    if not m:
        return None
    v = m.group(1).strip("\"'")
    shipped = _port_file(ctx, v)
    if shipped:
        return "ok", (f"points SDL2_mixer's MIDI music at the `{shipped}` soundfont the port ships; it plays through the CFW's SDL2_mixer "
                      "only when that is built with FluidSynth, so check the music on each CFW")
    rel = re.sub(r"^\$\{?GAMEDIR\}?/", "", v)
    if rel != v and not ctx.exists(rel):
        return "fix", f"`{rel}` isn't in the port and nothing creates it, so MIDI music has no soundfont"
    return None


def _archive_rm(ctx, n, block):
    """rm -f data.tar.gz after the script unpacked it: part of the documented extraction pattern."""
    m = re.fullmatch(r"\s*(?:\$\{?ESUDO\}?\s+)?rm\s+-\w+\s+(.+?)\s*", block)
    if not m:
        return None
    names = []
    for arg in m.group(1).split():
        a = arg.strip("\"'")
        v = re.fullmatch(r"\$\{?(\w+)(?:\[@\])?\}?", a)
        if v:
            names.append(r"\$\{?" + v.group(1) + r"\b")
        elif re.search(_ARCHIVE + r"$", a):
            names.append(r"(?<![\w.-])" + re.escape(a.rsplit("/", 1)[-1]) + r"(?![\w-])")
        else:
            return None
    lines = [l for i, l in enumerate(ctx.raw, 1) if i != n[0] and not l.strip().startswith("#")]
    if names and all(any(re.search(rx, l) and _UNPACK.search(l) for l in lines) for rx in names):
        return NEEDED
    return None


def _pipefail_extract(ctx, n, block):
    if re.search(r"\(\s*set\s+-o\s+pipefail\s*;\s*gunzip\s+-c\s+[^|]+\|\s*tar\b", block):
        return "shorter", "without the subshell and `set -o pipefail`, `gunzip -c <archive> | tar --no-same-owner -xf -` reports a failed unpack the same way: `tar` fails on a broken archive too"
    return None


def _handoff(ctx, n, block):
    """The port's own launcher (a D-Mod, game or language picker) writes a choice to a file the script reads and passes on."""
    hand = _handoffs(ctx)
    for var, (first, last, launcher) in hand.items():
        if first <= n[0] <= last:
            how = "; the game starts only when something was picked" if re.match(r"\s*(el)?if\b", ctx.raw[first - 1]) else ""
            return "ok", f"runs the port's own launcher `{launcher}`, which writes the choice to `${var}`{how}"
    var = _loop_input(ctx, n[0])
    if var in hand:
        return "ok", f"reads the choice `{hand[var][2]}` wrote to `${var}`"
    for var, (first, last, launcher) in hand.items():
        if n[0] > last and re.search(r"<\s*\"?\$\{?" + var + r"\b|\$\((?:cat|head\b[^)]*|<)\s*\"?\$\{?" + var + r"\b", block):
            return "ok", f"reads the choice `{launcher}` wrote to `${var}`"
    return None


def _probe_block(ctx):
    """(first, last) lines of the if-block a launch library test (LD_TRACE_LOADED_OBJECTS / ldd ... not found) opens, or None."""
    for i, line in enumerate(ctx.raw):
        st = ctx.statement(i + 1)
        if not re.match(r"\s*(el)?if\b", line) or not (re.search(r"\bLD_TRACE_LOADED_OBJECTS=1\b", st) or (re.search(r"\bldd\s", st) and "not found" in st)):
            continue
        depth = 0
        for j in range(i, len(ctx.raw)):
            t = ctx.raw[j].split(" #")[0]
            depth += len(re.findall(r"(?:^|[;\s])if\b", t)) - len(re.findall(r"(?:^|[;\s])fi\b", t))
            if depth <= 0:
                return i + 1, j + 1
        return None
    return None


def _chmod_port_file(ctx, n, block):
    """$ESUDO chmod +x <a shipped binary>, also through a variable: the site templates do it too (gmloader-next, box64, quixjs, Unity)."""
    m = re.fullmatch(r"\s*(?:\$\{?ESUDO\}?\s+)?chmod\s+(?:-\w+\s+)*(?:\+x|[0-7]{3,4}|a\+x|u\+x)\s+(.+?)\s*", block)
    if not m:
        return None
    for arg in m.group(1).split():
        a = arg.strip("\"'")
        v = re.fullmatch(r"\$\{?(\w+)\}?", a)
        if v:
            a = _value(ctx, v.group(1)) or ""
        if not _port_file(ctx, a):
            return None
    return NEEDED


def _engine_probe(ctx, n, block):
    """LD_TRACE_LOADED_OBJECTS / ldd on a shipped binary to pick between two builds at launch."""
    st = ctx.statement(n[0])
    probe = _probe_block(ctx)
    if not (re.search(r"\bLD_TRACE_LOADED_OBJECTS=1\b", st) or (re.search(r"\bldd\s", st) and re.search(r"not found", st))):
        if probe and probe[0] < n[0] <= probe[1]:
            return "drop", "only runs for the second build the launch test picks; it goes with that test"
        return None
    if True:
        return "drop", ("tests at launch whether a build's libraries and glibc version load, to fall back to another build; PortMaster already filters ports "
                        "by port.json's `min_glibc`, so one build that loads on every device needs no test")
    return None


def _rubylib(ctx, n, block):
    if not re.match(r"\s*export\s+RUBYLIB=", block):
        return None
    cfg = next((rel for rel, t in ctx.others if rel.endswith("mkxp.json") and re.search(r'"rubyLoadpath"\s*:', t)), None)
    if cfg:
        return "drop", f"`{cfg}` already sets Ruby's load path with `rubyLoadpath`; keep one of the two"
    return None


def _note_echo(ctx, n, block):
    """echo "fixed note" straight to the log, outside a function whose output is captured."""
    if not re.fullmatch(r"\s*(?:\[\[?[^\]]*\]\]?\s*(?:\|\||&&)\s*)?echo\s+(\"[^\"`$]*\"|'[^']*')\s*", block):
        return None
    for name, (a, b) in functions(ctx.raw).items():
        if a <= n[0] <= b and re.search(r"\$\(\s*" + re.escape(name) + r"\b|`\s*" + re.escape(name) + r"\b|\b" + re.escape(name) + r"\b[^\n]*\|", ctx.text):
            return None
    return "drop", "writes a fixed note to the log, a testing aid"


def _installer_unpack(ctx, n, block):
    """7za/unzip of a store installer the player copies in (not shipped in the port)."""
    m = re.search(r"(?:^|\s|\b(?:if|!)\s+)(\"?[^\s\"]*(?:7za|7z|7zr|unzip)\b[^\s\"]*\"?)\s+(?:x\s+)?(?:-\S+\s+)*\"?([^\s\"]+\.(?:exe|zip|7z|sh))\"?", block)
    if not m:
        return None
    tool, f = m.group(1).strip("\""), m.group(2)
    rel = re.sub(r"^(\$\{?GAMEDIR\}?/|\./)", "", f)
    if "$" in rel or (ctx.gamedir is not None and (ctx.gamedir / rel).exists()):
        return None
    name = rel.rsplit("/", 1)[-1]
    if "controlfolder" in tool:
        return "ok", f"unpacks `{name}`, the game files the player copies in, with PortMaster's 7-Zip"
    seven = "`\"$controlfolder/7zzs.$DEVICE_ARCH\"`" + (" with `-tzip`" if name.endswith(".sh") else "")
    if "/" not in tool and tool.endswith("unzip") and name.endswith((".sh", ".exe")):
        return "fix", (f"BusyBox `unzip` (ROCKNIX and others) reads a zip only from its start, so it stops on `{name}`, an installer with the zip appended; "
                       f"PortMaster's {seven} reads it on every CFW")
    if "/" in tool:
        return "shorter", f"unpacks `{name}`, the game files the player copies in, with a tool the port ships; PortMaster already ships 7-Zip as {seven}"
    return "ok", f"unpacks `{name}`, the game files the player copies in"


EXPLAINERS = [_dead, _repeat, _learn_isolation, _learn_section, _port_file_name, _soundfont, _archive_rm, _pipefail_extract, _handoff, _chmod_port_file, _rubylib, _engine_probe, _installer_unpack, _needed_export, _needed_patcher_vars, _patcher_questions, _self_export, _armhf_check, _setting, _unset_unset, _recheck_setup, _log_rotation, _device_echo, _arch_check, _dev_nodes, _trap_exit,
              _env_guard, _controller_default, _answers, _patcher_guard, _kill_gptokeyb, _patcher_env, _bg_wait, _runtime_copy, _setup_cleanup, _migration, _generator, _knob, _note_echo]


def explain(ctx, first, last):
    """(group, reason) for the block first..last (1-based, inclusive); NEEDED when the block is justified, (None, None) when
    no explainer knows it."""
    block = "\n".join(ctx.raw[first - 1:last])
    for fn in EXPLAINERS:
        r = fn(ctx, (first, last), block)
        if r:
            return r
    return None, None


def commented(ctx, n):
    """Does a comment right above the line (or above the if/for/case that holds it), or at its end, already say why it is there?"""
    tail = re.search(r"\s#\s*(.+)$", ctx.raw[n - 1])
    # a comment at the end of the line counts when it is a sentence (three words or more), not a unit such as "# bytes"
    if tail and len(tail.group(1).split()) >= 3 and not re.search(r"[\"'][^\"']*\s#[^\"']*[\"']", ctx.raw[n - 1]):
        return True
    i = n - 2
    for _ in range(3):
        if i < 0:
            return False
        s = ctx.raw[i].strip()
        if s.startswith("#"):
            return True
        if not re.match(r"(if|elif|for|while|case)\b", s):
            return False
        i -= 1
    return False
