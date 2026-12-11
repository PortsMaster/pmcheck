"""Per-block explanations for sh.template-diff: what each listed block does and what PortMaster, port.json or the
port's own setup already does instead, so the porter knows why a reviewer asks about it.

explain(ctx, first, last) returns the text for a block, "NEEDED" when the block is justified (it is then left out of the
listing), or None when there is no specific reason. Context is built once per script by Context(port, script_text,
port_json, helpers). Every text describes the script, never the porter.
"""
import json
import re

from . import data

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

    # ---------------------------------------------------------------- port knowledge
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
        maker = re.compile(r"\b(mkdir|touch|cp|mv|ln|tar|unzip|7z\w*|rsync|install|curl|wget)\b|>>?\s*\S")
        for line in self.raw:
            s = line.strip()
            if s.startswith("#") or guard.search(line):
                continue
            if word.search(line) and maker.search(line):
                return True
        return any(word.search(t) for _, t in self.others)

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
def _dead(ctx, n, block):
    for k in range(n[0], n[1] + 1):
        p = ctx.dead_path(k)
        if p:
            return (f"only runs when `{p}` exists, but the port doesn't ship it and nothing in the port creates it, "
                    "so it never runs (unless the game itself makes it). Drop it")
    path = next((p for v, p in ctx.dead_names.items() if re.search(r"\b" + re.escape(v) + r"\b", block)), None)
    path = path or next((ctx.dead_names[f] for f, (a, b) in functions(ctx.raw).items() if f in ctx.dead_names and a <= n[0] <= b), None)
    if path:
        return f"part of the `{path}` block, which never runs. Drop it with that block"
    return None


def _needed_export(ctx, n, block):
    """`export A B C` before the patcher: needed when the setup reads them."""
    m = re.fullmatch(r"\s*export((?:\s+[A-Za-z_]\w*)+)\s*", block)
    if not m or not ctx.patcher:
        return None
    names = m.group(1).split()
    template = {"GAMEDIR", "controlfolder"}
    if all(v in template or re.search(r"\$\{?" + v + r"\b", ctx.patcher[1]) for v in names):
        return "NEEDED"
    return None


def _log_rotation(ctx, n, block):
    if re.search(r"\b(mv|cp)\b[^#\n]*log\.txt[^#\n]*\blog[\w.]*\.(txt|log)|log\.(prev|old|bak|1)\b", block):
        return "keeps the previous run's log. That helps while testing; testers attach the log.txt of the run that failed. Drop it"
    return None


def _device_echo(ctx, n, block):
    if re.search(r"^\s*(echo|printf)\b", block, re.M) and re.search(r"\$\{?(CFW_NAME|DEVICE_NAME|DISPLAY_WIDTH|DEVICE_RAM)|/proc/meminfo", block):
        return ("writes the device details into log.txt. Harmless, but testers name their device in the report anyway, so reviewers usually ask "
                "for it to go")
    return None


def _arch_check(ctx, n, block):
    if not re.search(r"\buname\s+-m\b|\$\{?DEVICE_ARCH\}?\"?\s*!?=+\s*\"?(aarch64|armhf|x86_64)|(aarch64|armhf|x86_64)\"?\s*!?=+\s*\"?\$\{?DEVICE_ARCH", block):
        return None
    arch = ctx.arch()
    if arch:
        return (f"stops on other CPUs, but port.json's \"arch\": {json.dumps(arch)} already keeps PortMaster from offering the port anywhere else "
                "(and `uname -m` would be $DEVICE_ARCH). Drop it")
    return "stops on other CPUs: set port.json's \"arch\" instead, then PortMaster only offers the port where it runs. Drop the check"


def _dev_nodes(ctx, n, block):
    if re.search(r"\b(chmod|chgrp|chown)\b[^#\n]*(?<![>&\d])\s/dev/(?!null\b)|/dev/(?!null\b)[\w/]+\s+/dev/(?!null\b)", block):
        return ("changes the permissions of system device nodes. A port leaves the CFW as it is; a change like this, even one undone on exit, "
                "needs the crew's OK first")
    return None


def _trap_exit(ctx, n, block):
    m = re.search(r"^\s*trap\s+(['\"])(.*?)\1\s+EXIT\b", block, re.M)
    if not m:
        return None
    if "pm_message_end" not in m.group(2):
        return ("replaces the EXIT trap funcs.txt sets, so `pm_message_end` no longer runs at exit and a `pm_message` card can stay on screen. "
                "Add `pm_message_end` to this trap, or drop the trap if it only logs")
    own = [f for f in functions(ctx.raw) if re.search(r"\b" + re.escape(f) + r"\b", m.group(2))]
    what = f" ({', '.join(f'`{c}`' for c in own)})" if own else ""
    return ("replaces the EXIT trap funcs.txt sets (`pm_message_end`). It is only needed to undo something the script changed"
            f"{what}; when that block goes, this line goes too")


def _env_guard(ctx, n, block):
    if not re.search(r"\[\[?\s+-[nz]\s+\"?\$\{(\w+)\+x\}\"?\s*\]\]?\s*(?:\|\||&&)\s*export\s+\1=", block):
        return None
    where = "port.env" if any(r.endswith("port.env") for r, _ in ctx.helpers) else "the script"
    return ("sets the value only when the environment doesn't have it already. Players start ports from the menu, so only the default "
            f"ever applies: write each one as a plain `export NAME=value` line in {where}")


def _controller_default(ctx, n, block):
    if re.search(r"SDL_GAMECONTROLLERCONFIG=\"?\$\{SDL_GAMECONTROLLERCONFIG:?-", block):
        return ("keeps an SDL_GAMECONTROLLERCONFIG from the environment first, which nothing sets for a port; `get_controls` already "
                "puts the device's mapping in $sdl_controllerconfig. Template: `export SDL_GAMECONTROLLERCONFIG=\"$sdl_controllerconfig\"`")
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
        if assigned_elsewhere:
            continue
        tested = re.search(r"\bcase\s+\"?\$\{" + v + r":?-\}|\[\[?\s+(-[nz]\s+)?\"?\$\{" + v + r":?-\}", block)
        if tested or not m.group(2):
            return (f"only acts when `{v}` is set, and nothing in the port sets it (players can't set it from the menu), so it never runs. "
                    "Drop it, or set the value the port needs directly")
        return (f"reads `{v}` from the environment first, which players can't set from the menu, so only the default `{m.group(2)}` ever "
                f"applies. Write `{v}={m.group(2)}` directly, or drop the line if it is a testing aid")
    return None


def _setup_cleanup(ctx, n, block):
    if not re.search(r"\brm\s+-\w*r", block) and not re.search(r"^\s*for\s+\w+\s+in\b[^\n]*(setup|donor)", block, re.M):
        return None
    if not re.search(r"setup|donor|patch", block):
        return None
    words = [w for w in re.findall(r"\b(setup|donor|gamedata/\.setup|patches?)\b", block)]
    where = (ctx.patcher_line(r"\brm\s+-\w*r[^#;]*donor") or ctx.patcher_line(r"\brm\s+-\w*r[^#;]*\"\$S\"")) if words else None
    if where:
        return (f"deletes the setup's folders, which the setup itself already removes when it finishes ({where}). Drop it")
    return "deletes files the setup leaves behind: say which install leaves them, or let the setup remove its own files"


def _migration(ctx, n, block):
    c = ctx.comment_above(n[0]).lower()
    if re.search(r"\b(older|earlier|previous|old)\s+(release|version|install|setup)|set up by an older|from an older", c):
        return ("handles installs made by an earlier release of this port. A port that isn't in PortMaster yet has none; drop it, and add it in "
                "an update only if a released version really installed that way")
    return None


def _answers(ctx, n, block):
    if not re.search(r"answers\.env", block):
        return None
    env = ctx.setup_env()
    if re.search(r"^\s*QUESTIONS=(''|\"\")?\s*$", env, re.M):
        return "loads the answers to the setup's questions, but setup.env says this port asks none (`QUESTIONS=''`), so there is nothing to load. Drop it"
    return None


def _patcher_guard(ctx, n, block):
    if re.search(r"\[\[?\s+-f\s+\"?\$\{?controlfolder\}?/utils/patcher\.txt", block):
        return "PortMaster always ships utils/patcher.txt; the Patcher template sources it without a check. Drop the test"
    return None


EXPLAINERS = [_dead, _needed_export, _log_rotation, _device_echo, _arch_check, _dev_nodes, _trap_exit, _env_guard,
              _controller_default, _answers, _patcher_guard, _setup_cleanup, _migration, _knob]


def explain(ctx, first, last):
    """Text for the block first..last (1-based, inclusive), 'NEEDED' when the block is justified, or None for no specific reason."""
    block = "\n".join(ctx.raw[first - 1:last])
    for fn in EXPLAINERS:
        t = fn(ctx, (first, last), block)
        if t:
            return t
    return None
