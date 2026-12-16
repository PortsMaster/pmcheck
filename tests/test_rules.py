"""python3 -m unittest discover -s tests   (from the repo root)"""
import io
import re
import json
import os
import shutil
import stat
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from pmcheck.model import load, LoadError
from pmcheck.rules import run_all
from pmcheck.ini import check_ini
from pmcheck.gptk import check_gptk

FIX = Path(__file__).parent / "fixtures"

GOOD_SH = """#!/bin/bash

XDG_DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}

if [ -d "/opt/system/Tools/PortMaster/" ]; then
  controlfolder="/opt/system/Tools/PortMaster"
elif [ -d "/opt/tools/PortMaster/" ]; then
  controlfolder="/opt/tools/PortMaster"
elif [ -d "$XDG_DATA_HOME/PortMaster/" ]; then
  controlfolder="$XDG_DATA_HOME/PortMaster"
else
  controlfolder="/roms/ports/PortMaster"
fi

source $controlfolder/control.txt
[ -f "${controlfolder}/mod_${CFW_NAME}.txt" ] && source "${controlfolder}/mod_${CFW_NAME}.txt"
get_controls

GAMEDIR=/$directory/ports/testgame
cd "$GAMEDIR"
mkdir -p "$GAMEDIR/conf/testgame"
bind_directories ~/.testgame "$GAMEDIR/conf/testgame"

$GPTOKEYB2 "testgame" &
pm_platform_helper "$GAMEDIR/testgame.aarch64"
./testgame.aarch64

pm_finish
"""

PORT_JSON = {
    "version": 4, "name": "testgame.zip", "items": ["Test Game.sh", "testgame"], "items_opt": [],
    "attr": {"title": "Test Game", "porter": ["Cebion"], "desc": "A test game.", "desc_md": None,
             "inst": "Ready to run.", "inst_md": None, "genres": ["puzzle"], "image": None, "rtr": True,
             "exp": False, "runtime": [], "store": [], "availability": "full", "reqs": [], "arch": ["aarch64"],
             "min_glibc": "2.34"},
}

GAMEINFO = """<?xml version="1.0" encoding="utf-8"?>
<gameList><game>
<path>./Test Game.sh</path><name>Test Game</name><desc>A test game.</desc>
<releasedate>20260101T000000</releasedate><developer>Someone</developer><publisher>Open Source</publisher>
<genre>Puzzle</genre><image>./testgame/screenshot.png</image>
</game></gameList>
"""

README = "## Notes\n\nThanks.\n\n## Controls\n\n| A | Jump |\n\n## Compile\n\nmake\n"


def png(w, h, shade=0):
    raw = b"".join(b"\x00" + bytes([shade]) * (w * 3) for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def make_port(root, **over):
    root = Path(root)
    gd = root / "testgame"
    (gd / "licenses").mkdir(parents=True)
    (root / "Test Game.sh").write_text(over.get("sh", GOOD_SH))
    shutil.copy(FIX / "hello.aarch64", gd / "testgame.aarch64")
    pj = json.loads(json.dumps(PORT_JSON))
    for k, v in over.get("attr", {}).items():
        pj["attr"][k] = v
    (gd / "port.json").write_text(json.dumps(pj))
    (gd / "gameinfo.xml").write_text(over.get("gameinfo", GAMEINFO))
    (gd / "README.md").write_text(README)
    (gd / "testing_thread.txt").write_text("x")
    (gd / "screenshot.png").write_bytes(png(*over.get("shot", (640, 480)), shade=1))   # not the same file as the cover
    (gd / "cover.png").write_bytes(png(640, 480))
    (gd / "licenses" / "LICENSE.testgame").write_text("MIT")
    for i in range(over.get("extra_files", 0)):
        (gd / "data").mkdir(exist_ok=True)
        (gd / "data" / f"f{i}.dat").write_text("x")
    return root


def rules_of(path, sev=None, pr=False):
    port = load(path, pr=pr)
    try:
        return {f.rule for f in run_all(port) if sev is None or f.severity == sev}
    finally:
        port.cleanup()


class Report(unittest.TestCase):
    def test_markdown_escapes_finding_text(self):
        from pmcheck.report import md
        # code-looking words become code spans (no markdown inside them, and viewers can't mangle $VARS)
        self.assertEqual(md("libgl_*.txt / LIX_CURSOR_MIN_SCALE"), "`libgl_*.txt` / `LIX_CURSOR_MIN_SCALE`")
        self.assertEqual(md("log path not $GAMEDIR/log.txt"), "log path not `$GAMEDIR/log.txt`")
        # ordinary prose is still escaped, links are kept whole and wrapped (no Discord embed)
        self.assertEqual(md("5 * 3 and/or 1/3"), "5 \\* 3 and/or 1/3")
        self.assertEqual(md("see https://x.y/the_game/a.sh."), "see <https://x.y/the_game/a.sh>.")
        self.assertEqual(md("use `libgl_${CFW_NAME}.txt`"), "use `libgl_${CFW_NAME}.txt`")


class GoodPort(unittest.TestCase):
    def test_clean(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            self.assertEqual(rules_of(t, "ERROR"), set())
            self.assertEqual(rules_of(t, "WARN"), set())


def to_pr_layout(root, names=("port.json", "README.md", "gameinfo.xml", "screenshot.png", "cover.png")):
    for n in names:
        (Path(root) / "testgame" / n).rename(Path(root) / n)


class Layouts(unittest.TestCase):
    def test_zip_accepts_pr_layout(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            to_pr_layout(t)
            self.assertEqual(rules_of(t, "ERROR") | rules_of(t, "WARN"), set())

    def test_zip_accepts_mixed(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            to_pr_layout(t, ("screenshot.png", "README.md"))
            self.assertEqual(rules_of(t, "ERROR") | rules_of(t, "WARN"), set())

    def test_pr_mode_rejects_zip_layout(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            self.assertIn("structure.pr-layout", rules_of(t, pr=True))

    def test_pr_mode_accepts_pr_layout(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "testgame"          # ports/<name>/ in PortMaster-New
            make_port(root)
            to_pr_layout(root)
            self.assertEqual(rules_of(root, "ERROR", pr=True), set())

    def test_pr_name_must_match_folder(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "othername"
            make_port(root)
            to_pr_layout(root)
            self.assertIn("port.json.name", rules_of(root, "ERROR", pr=True))

    def test_zip_stray_top_file(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "notes.txt").write_text("x")
            self.assertIn("structure.top-level", rules_of(t))


class Planted(unittest.TestCase):
    """Errors Ganimoth planted in a darkspasm copy, rebuilt on the test port."""
    def test_script_in_gamedir(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "Test Game.sh").rename(Path(t) / "testgame" / "Test Game.sh")
            got = rules_of(t)
            self.assertIn("structure.script-in-gamedir", got)
            self.assertNotIn("structure.no-gamedir", got)

    def test_image_without_extension(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, gameinfo=GAMEINFO.replace("screenshot.png", "screenshot"))
            self.assertIn("gameinfo.image", rules_of(t, "ERROR"))

    def test_empty_arch_entry(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"arch": [""]})
            port = load(t)
            try:
                fs = [f for f in run_all(port) if f.rule == "port.json.arch"]
            finally:
                port.cleanup()
            self.assertEqual(len(fs), 1)
            self.assertIn('["aarch64"]', fs[0].fix)

    def test_echo_before_exit(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace("cd \"$GAMEDIR\"\n", 'cd "$GAMEDIR"\nif [ ! -f x ]; then\n  echo "Missing game files."\n  exit 1\nfi\n'))
            self.assertIn("sh.echo-message", rules_of(t))

    def test_printf_continuation_is_not_log_split(self):
        cfg = 'cd "$GAMEDIR"\nprintf \'[autoload]\\n\\nA="*%s"\\n\' \\\n  "$GAMEDIR/shim/a.gd" > "$GAMEDIR/override.cfg"\n'
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', cfg, 1))
            self.assertNotIn("sh.log-split", rules_of(t))

    def test_template_diff_explains_each_block(self):
        # the blocks crossyroad's script had: each gets what it does and what already covers it
        extra = ('cd "$GAMEDIR"\nmv -f "$GAMEDIR/log.txt" "$GAMEDIR/log.prev.txt" 2>/dev/null\n'
                 'if [ "$(uname -m)" != aarch64 ]; then\n  pm_finish\n  exit 1\nfi\n'
                 'hwdec_nodes=()\nif [ -d "$GAMEDIR/hwdec" ]; then\n  hwdec_prepare "$GAMEDIR/hwdec" && hwdec_nodes+=(x)\nfi\n'
                 'hwdec_restore() {\n  for e in "${hwdec_nodes[@]}"; do\n    chmod 600 "$e"\n  done\n}\n'
                 "trap 'hwdec_restore; pm_message_end' EXIT\n"
                 'export SDL_GAMECONTROLLERCONFIG="${SDL_GAMECONTROLLERCONFIG:-$sdl_controllerconfig}"\n'
                 '[ -n "${TG_A+x}" ] || export TG_A=1\n[ -n "${TG_B+x}" ] || export TG_B=1\n'
                 'case "${TG_STICK:-}" in auto) export TG_STICK=1 ;; esac\n'
                 '[ -f "$GAMEDIR/Game.dll.config" ] && cp -f "$GAMEDIR/Game.dll.config" "$GAMEDIR/x.config"\n'
                 ': "${TG_OUT:=alsa}"\n[ -n "${TG_OUT:-}" ] && export TG_OUT\n'
                 'export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}"\nunset TG_SIZE\n'
                 'read -r am an < <(/lib/ld-linux-armhf.so.3 --version 2>/dev/null |\n  sed -n \'1s/.*version \\([0-9]*\\)\\.\\([0-9]*\\).*/\\1 \\2/p\')\n'
                 'scale=$(cat "$GAMEDIR/scale.txt" 2>/dev/null)\ncase "$scale" in 0.5|0.75) ;; *) scale=0.75 ;; esac\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', extra, 1))
            (Path(t) / "testgame" / "gamedata").mkdir()
            (Path(t) / "testgame" / "setup.txt").write_text("# scale.txt: render scale the setup saved\n")
            port = load(t)
            try:
                f = next(x for x in run_all(port) if x.rule == "sh.template-diff")
            finally:
                port.cleanup()
        groups = {h.split(" (")[0]: items for h, items in f.listing}
        reasons = {a: r for items in groups.values() for a, _, _, r in items}
        text = "\n".join(f"{a} {r}" for a, r in reasons.items())
        for want in ("keeps the previous log", "`\"arch\": [\"aarch64\"]`", "`hwdec` isn't in the port",
                     "only used by the `hwdec` block", "`get_controls` already sets", "plain `export NAME=value`", "nothing in the port sets `TG_STICK`"):
            self.assertIn(want, text)
        self.assertIn("Never runs", groups)
        self.assertIn("Shorter form", groups)
        game_file = [a for items in groups.values() for a, _, code, r in items if "Game.dll.config" in code]
        self.assertTrue(all(a not in [x[0] for x in groups["Never runs"]] for a in game_file), "a game file may be the player's: not 'never runs'")
        self.assertNotIn("TG_OUT", text, ': "${TG_OUT:=alsa}" sets it')
        for want in ("exports `LD_LIBRARY_PATH` with the value it already has", "nothing in the port sets `TG_SIZE`",
                     "the Unity template does this 32-bit check"):
            self.assertIn(want, text)
        self.assertNotIn("scale.txt", text, "a setting the setup saved is warranted: not listed")
        self.assertFalse(any(h.startswith("Fine as it is") for h in groups))

    def test_template_diff_explains_a_launcher_handoff(self):
        # FreeDink (PR 2934): MiniFE picks the D-Mod, writes the arguments to a file, the script reads them back and starts the game
        extra = ('FRONTEND=minife.${DEVICE_ARCH}\n'
                 'if [ -f gamedata.tar.gz ]; then\n'
                 '  if ! (set -o pipefail; gunzip -c gamedata.tar.gz | tar --no-same-owner -xf -); then\n    pm_finish\n    exit 1\n  fi\n'
                 '  rm -f gamedata.tar.gz\nfi\n'
                 'export SDL_SOUNDFONTS="$GAMEDIR/TimGM6mb.sf2"\n'
                 'SELECTION_FILE="$GAMEDIR/.minife-selection"\n'
                 'if "./$FRONTEND" "$SELECTION_FILE"; then\n  GAME_ARGS=()\n'
                 "  while IFS= read -r -d '' argument; do\n    GAME_ARGS+=(\"$argument\")\n  done < \"$SELECTION_FILE\"\n"
                 '  ./testgame.aarch64 "${GAME_ARGS[@]}"\nfi\n'
                 'sleep 1\nsync\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('$GPTOKEYB2 "testgame" &\npm_platform_helper "$GAMEDIR/testgame.aarch64"\n./testgame.aarch64\n', extra, 1))
            gd = Path(t) / "testgame"
            for name in ("minife.aarch64", "TimGM6mb.sf2", "gamedata.tar.gz"):
                (gd / name).write_bytes(b"x")
            (gd / "gamedata").mkdir()   # with a gamedata folder, a missing port folder is the port's, not the player's
            port = load(t)
            try:
                found = list(run_all(port))
                from pmcheck import explain
                ctx = explain.Context(port, port.read_text(port.scripts[0]), json.loads((gd / "port.json").read_text()))
                shipped = explain._soundfont(ctx, (1, 1), 'export SDL_SOUNDFONTS="$GAMEDIR/TimGM6mb.sf2"')
                missing = explain._soundfont(ctx, (1, 1), 'export SDL_SOUNDFONTS="$GAMEDIR/soundfonts/gm.sf2"')
            finally:
                port.cleanup()
        self.assertEqual(shipped[0], "ok")
        self.assertIn("the `TimGM6mb.sf2` soundfont the port ships", shipped[1])
        self.assertEqual(missing, ("fix", "`soundfonts/gm.sf2` isn't in the port and nothing creates it, so MIDI music has no soundfont"))
        # with the warranted lines (launcher handoff, soundfont) needed, the one "shorter" line is under template-diff's size threshold
        f = next((x for x in found if x.rule == "sh.template-diff"), None)
        by_code = {code: (h.split(" (")[0].split(",")[0], r) for h, items in (f.listing if f else []) for _, _, code, r in items}
        text = "\n".join(f"{c} | {g} | {r}" for c, (g, r) in by_code.items())
        self.assertNotIn("FRONTEND=", text, "a variable naming a shipped file is needed")
        self.assertNotIn("rm -f gamedata.tar.gz", text, "removing the unpacked archive is the documented pattern")
        self.assertIn("without the subshell and `set -o pipefail`", explain._pipefail_extract(None, (1, 1), "  if ! (set -o pipefail; gunzip -c gamedata.tar.gz | tar --no-same-owner -xf -); then")[1])
        self.assertNotIn("SELECTION_FILE", text, "the port's own launcher handoff is warranted: not listed")
        self.assertNotIn("SDL_SOUNDFONTS", text, "a shipped soundfont is warranted: not listed")
        self.assertIn("sh.extract-guard", {x.rule for x in found})

    def _pmu_port(self, t, trimmed):
        """A launcher written by portmaster-unity's `pmu port new` (templates/gen/pmu.sh), as a porter trimmed it or as written."""
        gen = (Path(__file__).parent.parent / "pmcheck" / "templates" / "gen" / "pmu.sh").read_text()
        body = "\n".join(l for l in gen.splitlines()[1:] if not l.strip().startswith("#")).replace("@@READY@@", ".setup_done")
        # the apk route's lines and the variants of the same line (the file keeps both forms) stay out of one script
        drop = ('ABI=$(', 'UA_HOST=ua_host64', 'if [ "$ABI"', '$UA_HOST', 'export UA_FPS=${UA_FPS:-10}')
        lines = [l for l in body.splitlines() if not any(d in l for d in drop)]
        body = "\n".join(lines)
        body = re.sub(r'\n  if \[ ! -f "\$GAMEDIR/\.setup_done" \]; then\n    if \[ -f "\$GAMEDIR/setup/patchscript" \]; then\n    fi\n  fi\n',
                      '\n  if [ ! -f "$GAMEDIR/.setup_done" ]; then\n    pm_finish\n    exit 1\n  fi\n', body)
        body = body.replace('\nfi\n\nfi\n', '\nfi\n', 1)
        if trimmed:
            # what the trim took out: the EXIT trap, the learning run's throwaway HOME and silent sound, the gptokeyb2 -c
            body = body.replace("trap 'pmhwdec_restore; pm_message_end' EXIT\n", "")
            body = body.replace(' HOME="$L/home" XDG_CONFIG_HOME="$L/xdg/config" XDG_DATA_HOME="$L/xdg/data" \\\n      XDG_CACHE_HOME="$L/xdg/cache" XDG_STATE_HOME="$L/xdg/state"', "")
            body = body.replace(" SDL_AUDIODRIVER=dummy", "")
            body += '\nunset UA_PIC ${!UA_PIC_*} ${!UA_LOCKSTEP*}\nif [ "${ANALOG_STICKS:-2}" = 0 ]; then\n  case "${UA_DPAD_STICK:-}" in auto|auto,both) export UA_DPAD_STICK=1 ;; esac\nfi\n'
            launch = '$GPTOKEYB2 "ua_host" &\npm_platform_helper "$GAMEDIR/ua_host"\n./ua_host "$GAMEDIR"\n'
        else:
            launch = ('export SDL_GAMECONTROLLERCONFIG="$sdl_controllerconfig"\n'
                      '$GPTOKEYB2 "ua_host" -c "$GAMEDIR/testgame.ini" &\npm_platform_helper "$GAMEDIR/ua_host"\n./ua_host "$GAMEDIR"\n')
        sh = GOOD_SH.split("mkdir -p")[0] + body + "\n" + launch + "\npm_finish\n"
        make_port(t, sh=sh)
        gd = Path(t) / "testgame"
        (gd / "port.env").write_text("export UA_POINTER=1\nexport UA_DPAD_STICK=1\n")
        (gd / "testgame.ini").write_text("[config]\n\n[controls]\n")
        (gd / "gamedata").mkdir()
        (gd / "setup").mkdir()
        # portmaster-unity's setup only probes pmhwdec/ (a redirect to /dev/null makes nothing)
        (gd / "setup" / "patchscript").write_text("#!/bin/bash\n# made with `pmu port new`\n" + "".join(f"echo {i}\n" for i in range(300))
                                                  + 'chmod +x "$GAMEDIR/pmhwdec/pmhwdec-cedard" 2>/dev/null\n')
        elf = (FIX / "hello.aarch64").read_bytes() + b"\0SteamAPI_Init\0SteamAPI_RestartAppIfNecessary\0"
        (gd / "ua_host").write_bytes(elf)
        (gd / "README.md").write_text(README.replace("Thanks.", "Thanks. The port uses portmaster-unity's Steam stub "
                                                     "(https://github.com/wild1walker/portmaster-unity/blob/main/runtime/host/steamstub.c), "
                                                     "which makes the game behave as though Steam is not running."))
        if not trimmed:
            (gd / "pmhwdec").mkdir()
            (gd / "pmhwdec" / "pmhwdec-cedard").write_bytes(b"x")
        port = load(t)
        try:
            return list(run_all(port))
        finally:
            port.cleanup()

    def test_template_diff_knows_a_trimmed_pmu_launcher(self):
        # 20 Minutes Till Dawn (2026-12): `pmu port new`'s launcher, trimmed by hand; the trim removed what made blocks work
        with tempfile.TemporaryDirectory() as t:
            found = self._pmu_port(t, trimmed=True)
        rules = {x.rule for x in found}
        f = next(x for x in found if x.rule == "sh.template-diff")
        text = "\n".join(f"{code} | {h.split(' (')[0]} | {r}" for h, items in f.listing for _, _, code, r in items)
        self.assertIn('if [ -d "$GAMEDIR/pmhwdec" ]; then | Never runs | `pmhwdec` isn\'t in the port', text)
        self.assertIn("pmhwdec_restore() { | Never runs", text)
        self.assertIn("`testgame/port.env` sets `UA_DPAD_STICK=1`, which none of the case's patterns (`auto`, `auto,both`) match", text)
        self.assertIn("nothing in the port sets these variables", text)
        self.assertRegex(text, r'chmod \+x "\$GAMEDIR/ua_host" \| Can go \| line \d+ already does the same')
        self.assertIn("the learning run starts the game with the player's own `HOME` and sound on", text)
        self.assertNotIn("learn_stamp=", text, "the generator's learning run is needed: not listed")
        self.assertNotIn("Fine as it is", text)
        self.assertNotIn("Not in the template, no known reason", text)
        self.assertIn("Delete what is listed under 'Never runs' and 'Can go'", f.fix)
        self.assertIn("sh.controller-config", rules)
        self.assertIn("ini.unused", rules)
        self.assertNotIn("patcher.length", rules, "portmaster-unity's generated patchscript is not the porter's to shorten")
        stub = next(x for x in found if x.rule == "legal.steam-stub")
        self.assertEqual((stub.severity, stub.fix), ("INFO", ""))
        self.assertIn("Nothing to change", stub.message)

    def test_template_diff_leaves_a_whole_pmu_launcher_alone(self):
        with tempfile.TemporaryDirectory() as t:
            found = self._pmu_port(t, trimmed=False)
        rules = {x.rule for x in found}
        self.assertNotIn("sh.controller-config", rules)
        self.assertNotIn("ini.unused", rules)
        f = next((x for x in found if x.rule == "sh.template-diff"), None)
        text = "" if f is None else "\n".join(f"{code} | {h.split(' (')[0]} | {r}" for h, items in f.listing for _, _, code, r in items)
        self.assertNotIn("the learning run starts the game", text)
        self.assertNotIn("`pmhwdec` isn't in the port", text, "pmhwdec/ ships here")
        self.assertNotIn("defined but nothing calls it", text, "the EXIT trap calls pmhwdec_restore")

    def test_template_diff_explains_a_two_build_launcher(self):
        # Hylics (PR 2918): a launch library test picks a second mkxp-z build, an itch.io exe unpacked with a bundled 7za
        extra = ('if [ -f "./Game_1.exe" ]; then\n  if ./tools/7za x "Game_1.exe"; then\n    rm -f "Game_1.exe"\n  fi\nfi\n'
                 'engine="$GAMEDIR/testgame.${DEVICE_ARCH}"\nruntime="$GAMEDIR/rt"\n'
                 'if [ "$DEVICE_ARCH" = aarch64 ] && [ -f "$runtime/new.aarch64" ]; then\n'
                 '  if libraries=$(LD_TRACE_LOADED_OBJECTS=1 "$runtime/new.aarch64" 2>&1) &&\n     [[ "$libraries" != *"not found"* ]]; then\n'
                 '    engine="$runtime/new.aarch64"\n    export LD_LIBRARY_PATH="$runtime/lib"\n    export RUBYLIB="$stdlib:$stdlib/aarch64-linux"\n  fi\n'
                 '  [ "$engine" = "$runtime/new.aarch64" ] || echo "Using the original engine"\nfi\n'
                 'if [ "$DEVICE_ARCH" != aarch64 ]; then\n  exit 1\nfi\n'
                 '$ESUDO chmod +x "$engine"\n$GPTOKEYB "${engine##*/}" &\n"$engine"\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('$GPTOKEYB2 "testgame" &\npm_platform_helper "$GAMEDIR/testgame.aarch64"\n./testgame.aarch64\n', extra, 1))
            gd = Path(t) / "testgame"
            (gd / "rt").mkdir()
            (gd / "rt" / "new.aarch64").write_bytes(b"x")
            (gd / "rt" / "mkxp.json").write_text('{"rubyLoadpath": ["./rt/ruby"]}')
            (gd / "tools").mkdir()
            (gd / "tools" / "7za").write_bytes(b"x")
            port = load(t)
            try:
                found = list(run_all(port))
            finally:
                port.cleanup()
        f = next(x for x in found if x.rule == "sh.template-diff")
        text = "\n".join(f"{code} | {h.split(' (')[0]} | {r}" for h, items in f.listing for _, _, code, r in items)
        self.assertIn("always true: port.json's `\"arch\": [\"aarch64\"]` only offers the port on aarch64", text)
        self.assertIn("never true", text)
        self.assertIn("tests at launch whether a build's libraries and glibc version load", text)
        self.assertIn("only runs for the second build the launch test picks", text)
        self.assertIn("`testgame/rt/mkxp.json` already sets Ruby's load path", text)
        self.assertIn("writes a fixed note to the log", text)
        self.assertIn("unpacks `Game_1.exe`, the game files the player copies in, with a tool the port ships; PortMaster already ships 7-Zip as `\"$controlfolder/7zzs.$DEVICE_ARCH\"`", text)
        self.assertNotIn("-tzip", text, "an itch.io .exe is a 7-Zip self-extractor, not a zip")
        self.assertNotIn("chmod", text, "chmod +x of a shipped binary is needed")
        self.assertNotIn('rm -f "Game_1.exe"', text, "removing the unpacked installer is needed")
        self.assertNotIn("No known reason", text)
        kill = next(x for x in found if x.rule == "sh.gptokeyb-name")
        self.assertEqual(kill.fix, '$GPTOKEYB "testgame" &')

    def test_arch_check_of_a_multi_arch_port_is_not_explained_away(self):
        from pmcheck import explain
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"arch": ["aarch64", "x86_64"]})
            port = load(t)
            try:
                ctx = explain.Context(port, GOOD_SH, json.loads((Path(t) / "testgame" / "port.json").read_text()))
                self.assertEqual(explain._arch_check(ctx, (1, 1), 'if [ "$DEVICE_ARCH" = x86_64 ]; then')[0], "ok")
                self.assertEqual(explain._installer_unpack(ctx, (1, 1), 'unzip "$GAMEDIR/gog_game_1.sh" "data/noarch/game/*"')[0], "fix")
                self.assertEqual(explain._installer_unpack(ctx, (1, 1), '"$GAMEDIR/unzip" "$GAMEDIR/gog_game_1.sh" "data/noarch/game/*"')[0], "shorter")
                # an echo inside a function whose output is captured is a return value, not a note
                ctx.raw = ['pick() {', '  echo "a"', '}', 'X=$(pick)']
                ctx.text = "\n".join(ctx.raw)
                self.assertIsNone(explain._note_echo(ctx, (2, 2), '  echo "a"'))
            finally:
                port.cleanup()

    def test_unknown_file_follows_build_release(self):
        # PR 2931 (Moto Racer): build_release.py's "Unknown file" for anything but the scripts, folders and the metadata it knows
        import sys
        sys.path.insert(0, str(Path(__file__).parent))
        from test_mutations import to_pr
        for name, want in (("testgame-source.zip", True), ("testing_thread.txt", True), ("cover.small.png", False), ("Screenshot.JPG", False), (".gitignore", False)):
            with tempfile.TemporaryDirectory() as t:
                t = Path(t) / "testgame"
                make_port(t)
                to_pr(t)
                (t / name).write_bytes(b"x")
                self.assertEqual("structure.unknown-file" in rules_of(t, pr=True), want, name)

    def test_extract_guard_only_without_a_missing_data_branch(self):
        block = ('if [ -f "$GAMEDIR/gamedata.tar.gz" ]; then\n  gunzip -c "$GAMEDIR/gamedata.tar.gz" | tar --no-same-owner -xf -\n  rm -f "$GAMEDIR/gamedata.tar.gz"\n'
                 '{branch}fi\n')
        for branch, ship, want in (("", True, True), ('elif [ ! -f "$GAMEDIR/data/x" ]; then\n  exit 1\n', True, False), ("", False, False)):
            with tempfile.TemporaryDirectory() as t:
                make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', 'cd "$GAMEDIR"\n' + block.format(branch=branch), 1))
                if ship:
                    (Path(t) / "testgame" / "gamedata.tar.gz").write_bytes(b"x")
                self.assertEqual("sh.extract-guard" in rules_of(t), want, (branch, ship))

    def test_kill_name_cut_by_an_expansion(self):
        for name in ('"${BINARY:0:15}"', '"${BINARY%%.*}"', '"${exe##*/}"'):
            sh_ = GOOD_SH.replace('$GPTOKEYB2 "testgame" &', 'BINARY=testgamelongername.${DEVICE_ARCH}\nexe="$GAMEDIR/testgamelongername"\n$GPTOKEYB2 ' + name + ' &', 1)
            with tempfile.TemporaryDirectory() as t:
                make_port(t, sh=sh_)
                port = load(t)
                try:
                    f = [x for x in run_all(port) if x.rule == "sh.gptokeyb-name"]
                finally:
                    port.cleanup()
            self.assertEqual(len(f), 1, name)
            self.assertNotIn("regex", f[0].message)
            self.assertEqual(f[0].fix, '$GPTOKEYB2 "testgamelongern" &', name)

    def test_listing_renders_and_survives_json(self):
        from pmcheck.findings import Finding
        from pmcheck.report import markdown, as_json, github
        f = Finding("sh.template-diff", "INFO", "7 lines differ.", file="Game.sh", line=3,
                    listing=[["Never runs", [[3, 5, 'if [ -d "$GAMEDIR/x" ]; then', "`x` isn't in the port"]]], ["2 more lines have a comment", []]])
        back = [Finding(**{k: d.get(k, {"line": 0, "listing": []}.get(k, "")) for k in ("rule", "severity", "message", "file", "line", "fix", "snippet", "listing")})
                for d in json.loads(as_json("game", [f]))["findings"]]   # what the bot does with pmcheck's JSON
        out = markdown("game", back)
        self.assertIn("**Never runs:**", out)
        self.assertIn('- Lines 3-5 `if [ -d "$GAMEDIR/x" ]; then`: `x` isn\'t in the port.', out)
        self.assertIn("2 more lines have a comment.", out)
        self.assertIn("Never runs:%0A- Lines 3-5", github([f]))

    def test_generated_unity_patchscript_has_no_length_note(self):
        # portmaster-unity's setup is the same in every port made with it (merged hollowknight's has 282 code lines)
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', 'cd "$GAMEDIR"\nexport PATCHER_FILE="$GAMEDIR/tools/patchscript"\n'
                                                              'source "$controlfolder/utils/patcher.txt"\n', 1))
            p = Path(t) / "testgame" / "tools"
            p.mkdir()
            (p / "patchscript").write_text("#!/bin/bash\n# First-run setup (made with `pmunity port new`)\n" + "echo x\n" * 300)
            self.assertNotIn("patcher.length", rules_of(t))

    def test_patcher_through_a_variable_and_gamedir_prefix(self):
        # patcher="$controlfolder/utils/patcher.txt"; source "$patcher" is PortMaster's patcher; GAMEDIR="$GAMEDIR" cmd sets nothing
        extra = ('cd "$GAMEDIR"\npatcher="$controlfolder/utils/patcher.txt"; [ -f "$patcher" ] || patcher="$controlfolder/patcher.txt"\n'
                 'if [ -f "$patcher" ]; then\n  export PATCHER_FILE="$GAMEDIR/tools/patchscript"\n  source "$patcher"\n'
                 'else\n  GAMEDIR="$GAMEDIR" "$GAMEDIR/tools/patchscript"\nfi\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', extra, 1))
            p = Path(t) / "testgame" / "tools"
            p.mkdir()
            (p / "patchscript").write_text("#!/bin/bash\necho x\n")
            port = load(t)
            try:
                fs = list(run_all(port))
            finally:
                port.cleanup()
            found = {f.rule for f in fs}
            self.assertNotIn("sh.own-patcher", found)
            self.assertNotIn("sh.gamedir-search", found)
        # the explanations template-diff gives these blocks (it lists them only past its size threshold)
        from types import SimpleNamespace
        from pmcheck import explain
        ctx = SimpleNamespace(text=extra)
        self.assertIn("names a file PortMaster doesn't have", explain._patcher_guard(ctx, (2, 2), 'patcher="$controlfolder/utils/patcher.txt"; [ -f "$patcher" ] || patcher="$controlfolder/patcher.txt"')[1])
        self.assertIn("names a file PortMaster doesn't have", explain._patcher_guard(ctx, (5, 5), '  source "$patcher"')[1])
        self.assertIn("without PortMaster's patcher", explain._patcher_guard(ctx, (7, 7), '  GAMEDIR="$GAMEDIR" "$GAMEDIR/tools/patchscript"')[1])
        self.assertIsNone(explain._patcher_guard(ctx, (4, 4), '  export PATCHER_FILE="$GAMEDIR/tools/patchscript"'))
        ctx = SimpleNamespace(text='./game &\npid=$!\nwait $pid\n')
        self.assertEqual(explain._bg_wait(ctx, (2, 2), "pid=$!")[0], "shorter")
        ctx = SimpleNamespace(text='./game &\npid=$!\ntrap "kill $pid" TERM\nwait $pid\n')
        self.assertIsNone(explain._bg_wait(ctx, (2, 2), "pid=$!"))
        ctx = SimpleNamespace(text='./game &\ngame=$!\nwhile kill -0 $game; do sleep 1; done\nwait $game\n')
        self.assertIsNone(explain._bg_wait(ctx, (2, 2), "game=$!"))

    def test_runtime_shipped_in_the_port_and_unknown_runtime(self):
        os.environ["PMCHECK_OFFLINE"] = "1"
        extra = ('cd "$GAMEDIR"\nNET="$GAMEDIR/bin/dotnet"; NET_FILE="$controlfolder/libs/dotnet-10.0.15.squashfs"\n'
                 '[ -f "$NET_FILE" ] || NET_FILE="$GAMEDIR/libs/dotnet-10.0.15.aarch64.squashfs"\n'
                 '$ESUDO mkdir -p "$NET"\n$ESUDO umount "$NET" 2>/dev/null\n$ESUDO mount "$NET_FILE" "$NET"\n"$NET/dotnet" game.dll\n$ESUDO umount "$NET"\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', extra, 1))
            (Path(t) / "testgame" / "libs").mkdir()
            (Path(t) / "testgame" / "libs" / "dotnet-10.0.15.aarch64.squashfs").write_bytes(b"hsqs" + b"\0" * 100)
            port = load(t)
            try:
                fs = list(run_all(port))
            finally:
                port.cleanup()
            bundled = [f for f in fs if f.rule == "runtime.bundled"]
            self.assertTrue(bundled and "not one of PortMaster's runtimes yet" in bundled[0].message)
            rt = [f.message for f in fs if f.rule == "port.json.runtime"]
            self.assertFalse(any("aarch64" in m for m in rt))      # the port's own copy is not a runtime to list
            self.assertNotIn("sh.nonstandard", [f.rule for f in fs])   # mounting the runtime on a folder of its own

    def test_ordinary_launcher_lines_are_not_template_diff(self):
        extra = ('cd "$GAMEDIR"\nBINARY=dhewm3\nGAME=""\n$ESUDO chmod +x "$GAMEDIR/launcher" "$GAMEDIR/$BINARY"\n'
                 'if [[ -z "$GAME" ]]; then\n  GAME=$(./launcher "$GAMEDIR")\n  pm_gptokeyb_finish\nfi\n'
                 'while true; do\n  ./$BINARY\n  pm_gptokeyb_finish\n  [ -f "$GAMEDIR/again" ] || break\n  continue\ndone\n'
                 'godot_dir=/tmp/godot\n$ESUDO mkdir -p "$godot_dir" "$GAMEDIR/conf"\n[[ "$PM_CAN_MOUNT" != "N" ]] && $ESUDO umount "$godot_dir"\n'
                 'for r in "$a" "$b"; do\n  echo "$r"\ndone\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', extra, 1))
            self.assertNotIn("sh.template-diff", rules_of(t))
            self.assertNotIn("sh.nonstandard", rules_of(t))

    def test_runtime_mount_helper_is_the_template_block(self):
        from pmcheck import templates
        helper = ('mount_runtime() {\n  if [ ! -f "$controlfolder/libs/$1.squashfs" ]; then\n'
                  '    $ESUDO "$controlfolder/harbourmaster" --quiet --no-check runtime_check "$1.squashfs"\n  fi\n'
                  '  $ESUDO mkdir -p "$2"\n  $ESUDO mount "$controlfolder/libs/$1.squashfs" "$2"\n}\n'
                  'mount_runtime "$a" "$b" || exit 1\nmount_runtime "$c" "$d" || exit 1\nweird_thing --odd\n')
        extra = [raw for _, raw in templates.extra_lines(helper, ["site/standard-basic"])]
        self.assertEqual(extra, ["weird_thing --odd"])

    def test_identical_libs_are_not_also_duplicates(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            gd = Path(t) / "testgame"
            (gd / "libs.aarch64").mkdir()
            lib = FIX / "libfoo.so.1"
            if not lib.exists():
                self.skipTest("fixture libfoo.so.1 missing")
            for n in ("libfoo.so", "libfoo.so.1", "libfoo.so.1.2.3"):
                shutil.copy(lib, gd / "libs.aarch64" / n)
            found = [f for f in run_all(load(t)) if f.rule in ("libs.identical", "libs.duplicate")]
            self.assertEqual([f.rule for f in found].count("libs.duplicate"), 0)

    def test_empty_licenses(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "licenses" / "LICENSE.testgame").unlink()
            self.assertIn("licenses.empty", rules_of(t))


class Reviews0271(unittest.TestCase):
    """Cases from the 2026-12-16 reviews: Carmen, Ship of Harkinian (MV PR 197), OpenTennis, Diablo II Reimagined, a Drive folder."""

    def found(self, t, setup=None, base=None):
        if setup:
            setup(Path(t), Path(t) / "testgame")
        port = load(t)
        port.pr_base = base
        try:
            return list(run_all(port))
        finally:
            port.cleanup()

    def test_love_runtime_ships_with_portmaster(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"runtime": ["love_11.5"]})
            f = next(x for x in self.found(t) if x.rule == "port.json.runtime")
        self.assertEqual(f.severity, "WARN")
        self.assertIn("comes with PortMaster itself", f.message)
        self.assertEqual(f.fix, '"runtime": []')

    def test_player_rom_is_not_free(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"rtr": False, "availability": "free", "inst": "You need to provide your own roms. Put them in baseroms."})
            self.assertIn("port.json.availability", {x.rule for x in self.found(t)})
        with tempfile.TemporaryDirectory() as t:
            # a free download, and /roms/ in the launch script's header, are not a dump of a game the player owns
            make_port(t, attr={"rtr": False, "availability": "free", "inst": "Download the game free at itch.io and copy data.win into assets."})
            self.assertNotIn("port.json.availability", {x.rule for x in self.found(t)})
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"rtr": False, "availability": "free", "inst": "Place the BIOS ROM files in the bios folder."})
            self.assertNotIn("port.json.availability", {x.rule for x in self.found(t)}, "an emulator's system ROMs are not the game")

    def test_update_keeps_porters_and_paid(self):
        base = {"attr": {"porter": ["Jeod", "beniamino", "monkeyx-net"], "availability": "paid"}}
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"porter": ["beniamino", "monkeyx-net"], "availability": "free", "rtr": False,
                               "inst": "You need to provide your own roms."})
            fs = self.found(t, base=base)
        gone = next(x for x in fs if x.rule == "port.json.porter-removed")
        self.assertIn("`Jeod`", gone.message)
        self.assertEqual(gone.fix, '"porter": ["Jeod", "beniamino", "monkeyx-net"]')
        avail = [x for x in fs if x.rule == "port.json.availability"]
        self.assertEqual(len(avail), 1, "one availability note, the update's")
        self.assertIn('from "paid" to "free"', avail[0].message)
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"porter": ["Jeod", "beniamino", "monkeyx-net", "new"]})
            self.assertNotIn("port.json.porter-removed", {x.rule for x in self.found(t, base=base)})

    def test_screenshot_copied_from_cover(self):
        def same(root, gd):
            (gd / "screenshot.png").write_bytes((gd / "cover.png").read_bytes())
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            self.assertIn("images.screenshot-copy", {x.rule for x in self.found(t, same)})

    def test_kill_name_variable_holding_a_path(self):
        sh = GOOD_SH.replace('$GPTOKEYB2 "testgame" &', 'binary="$GAMEDIR/testgame.aarch64"\n$GPTOKEYB2 "$binary" &')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=sh)
            f = next(x for x in self.found(t) if x.rule == "sh.gptokeyb-name")
        self.assertIn("holds a path", f.message)
        self.assertEqual(f.fix, '$GPTOKEYB2 "testgame.aarch64" &')

    def test_shipped_game_data(self):
        def data(root, gd):
            (gd / "README.md").write_text(README.replace("Thanks.", "Thanks. Art, text and songs come from your own disk images."))
            (gd / "world.lua").write_text("-- generated by export_lua.py; do not edit\nlocal W = {}\n")
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            f = next(x for x in self.found(t, data) if x.rule == "legal.shipped-data")
        self.assertIn("`testgame/world.lua`", f.message)
        def reads(root, gd):
            data(root, gd)
            (root / "Test Game.sh").write_text(GOOD_SH.replace("./testgame.aarch64", 'for f in "$GAMEDIR/gamedata/"*.dsk; do ./testgame.aarch64 "$f"; done'))
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            self.assertNotIn("legal.shipped-data", {x.rule for x in self.found(t, reads)}, "the port reads the player's disks")

    def test_player_folder_missing(self):
        sh = GOOD_SH.replace("./testgame.aarch64", 'for rom in "$GAMEDIR/baseroms/"*.z64; do ROMS+=("$rom"); done\n./testgame.aarch64 "${ROMS[@]}"')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=sh)
            f = next(x for x in self.found(t) if x.rule == "files.data-folder")
        self.assertIn("`baseroms/`", f.message)
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=sh)
            def ship(root, gd):
                (gd / "baseroms").mkdir()
                (gd / "baseroms" / "PUT_ROMS_HERE.txt").write_text("x")
            self.assertNotIn("files.data-folder", {x.rule for x in self.found(t, ship)})

    def test_decomp_in_licence_notice(self):
        def notice(root, gd):
            (gd / "licenses" / "THIRD-PARTY-NOTICES.txt").write_text("monster AI, quests and items follow D2MOO's reconstruction\nof the original code.\n")
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            f = next(x for x in self.found(t, notice) if x.rule == "legal.decomp")
        self.assertIn('"reconstruction of the original code"', f.message)

    def test_upstream_decomp_repo(self):
        from unittest import mock
        from pmcheck import data
        info = {"repo": "someone/remaster", "created": "2026-10-07T12:50:52Z", "ai": ["CLAUDE.md"],
                "decomp": ("docs/DEVELOPING.md", "rebuild the private analysis folder (decompilation, save states)")}
        def readme(root, gd):
            (gd / "README.md").write_text(README.replace("Thanks.", "Thanks to [the author](https://github.com/someone/remaster)."))
        with tempfile.TemporaryDirectory() as t, mock.patch.object(data, "upstream_repo", return_value=info) as up:
            make_port(t)
            f = next(x for x in self.found(t, readme) if x.rule == "legal.upstream")
            up.assert_called_with("someone", "remaster")
        self.assertEqual(f.severity, "WARN")
        self.assertIn("`CLAUDE.md`", f.message)
        with tempfile.TemporaryDirectory() as t, mock.patch.object(data, "upstream_repo", return_value=dict(info, decomp=None)):
            make_port(t)
            self.assertNotIn("legal.upstream", {x.rule for x in self.found(t, readme)}, "AI files alone are no decomp")

    def test_nintendo_fan_game(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"title": "Pokemon Uranium", "desc": "A fan made RPG with 150 original Pokemon."})
            self.assertIn("legal.fangame", {x.rule for x in self.found(t)})
        for desc in ("A Metroid-like platformer.", "A fan game of Sonic the Hedgehog."):
            with tempfile.TemporaryDirectory() as t:
                make_port(t, attr={"title": "Something", "desc": desc})
                self.assertNotIn("legal.fangame", {x.rule for x in self.found(t)}, desc)

    def test_drive_folder_listing(self):
        from pmcheck import drive
        page = ('<div class="flip-entry"><a href="https://drive.google.com/file/d/1EPO4atkc9Z8jPpnLDH_ac3SPKu-nUxHZ/view?usp=drive_web" target="_blank">'
                '<div class="flip-entry-info"><div class="flip-entry-title">koreader.zip</div></div></a></div>'
                '<div class="flip-entry"><a href="https://drive.google.com/file/d/1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA/view" target="_blank">'
                '<div class="flip-entry-info"><div class="flip-entry-title">notes &amp; info.txt</div></div></a></div>')
        self.assertEqual(drive.folder_id("https://drive.google.com/drive/folders/1urXsckc9TQuB47z40s7kZGila8jNSeeS?usp=sharing"), "1urXsckc9TQuB47z40s7kZGila8jNSeeS")
        self.assertIsNone(drive.folder_id("https://drive.google.com/file/d/1EPO4atkc9Z8jPpnLDH_ac3SPKu-nUxHZ/view"))
        self.assertEqual(drive.folder_files(page)[1][0], "notes & info.txt")
        self.assertEqual(drive.folder_zips(page), [("koreader.zip", "https://drive.usercontent.google.com/download?id=1EPO4atkc9Z8jPpnLDH_ac3SPKu-nUxHZ&export=download&confirm=t")])
        with self.assertRaises(ValueError):
            drive.folder_zips(page.replace("koreader.zip", "koreader.7z"))


class Relaxed(unittest.TestCase):
    def test_no_testing_thread_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "testing_thread.txt").unlink()
            self.assertNotIn("files.testing-thread", rules_of(t))

    def test_prebuilt_loader_needs_no_compile(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            gd = Path(t) / "testgame"
            (gd / "testgame.aarch64").rename(gd / "gmloadernext.aarch64")
            (gd / "README.md").write_text(README.split("## Compile")[0])
            self.assertNotIn("readme.section", rules_of(t))

    def test_compiled_binary_needs_compile(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "README.md").write_text(README.split("## Compile")[0])
            self.assertIn("readme.section", rules_of(t))


    def test_tool_binary_in_tools_folder_needs_compile(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            gd = Path(t) / "testgame"
            (gd / "tools").mkdir()
            (gd / "testgame.aarch64").rename(gd / "tools" / "mytool")
            (gd / "README.md").write_text(README.split("## Compile")[0])
            self.assertIn("readme.section", rules_of(t))

    def test_xna_effect_is_not_game_content(self):
        effect = b"XNBw\x05\x00" + b"\x01" + b"yMicrosoft.Xna.Framework.Content.EffectReader, MonoGame.Framework" + b"MGFX\x00" * 4
        texture = b"XNBw\x05\x00" + b"\x01" + b"\x2eMicrosoft.Xna.Framework.Content.Texture2DReader" + b"\x00" * 40
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "Mask.xnb").write_bytes(effect)
            self.assertNotIn("files.game-content", rules_of(t))
            (Path(t) / "testgame" / "Sprite.xnb").write_bytes(texture)
            self.assertIn("files.game-content", rules_of(t))

    def test_readme_rename_hint(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            gd = Path(t) / "testgame"
            (gd / "README.md").rename(gd / "testgame.md")
            port = load(t)
            try:
                f = [f for f in run_all(port) if f.rule == "files.missing"]
            finally:
                port.cleanup()
            self.assertEqual(len(f), 1)
            self.assertIn("Rename testgame/testgame.md to testgame/README.md", f[0].fix)


class HotkeyLicenceLog(unittest.TestCase):
    def test_no_gptokeyb(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('$GPTOKEYB2 "testgame" &\n', ""))
            self.assertIn("sh.no-gptokeyb", rules_of(t, "ERROR"))

    def test_classic_gptokeyb_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace("$GPTOKEYB2", "$GPTOKEYB"))
            self.assertNotIn("sh.no-gptokeyb", rules_of(t))

    def test_rtr_needs_game_licence(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            lic = Path(t) / "testgame" / "licenses"
            (lic / "LICENSE.testgame").rename(lic / "LICENSE.zlib")
            self.assertIn("licenses.game", rules_of(t, "ERROR"))
            (lic / "permission.png").write_bytes(png(10, 10))
            self.assertNotIn("licenses.game", rules_of(t))

    def test_not_rtr_no_game_licence_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"rtr": False})
            lic = Path(t) / "testgame" / "licenses"
            (lic / "LICENSE.testgame").rename(lic / "LICENSE.zlib")
            self.assertNotIn("licenses.game", rules_of(t))

    def test_old_log_line(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', 'cd "$GAMEDIR"\nexec > "$GAMEDIR/log.txt" 2>&1\n'))
            self.assertIn("sh.log-old", rules_of(t, "WARN"))
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', 'cd "$GAMEDIR"\n> "$GAMEDIR/log.txt" && exec > >(tee "$GAMEDIR/log.txt") 2>&1\n'))
            self.assertNotIn("sh.log-old", rules_of(t))


class OtherIni(unittest.TestCase):
    def test_helper_ini_not_gptokeyb(self):
        with tempfile.TemporaryDirectory() as t:
            sh = GOOD_SH.replace("./testgame.aarch64\n", 'layout="$GAMEDIR/helper.ini"\nHELPER_LAYOUT="$layout" ./testgame.aarch64\n')
            make_port(t, sh=sh)
            (Path(t) / "testgame" / "helper.ini").write_text("[controls]\na = context_click\nkind = wheel\n")
            rules = rules_of(t)
            self.assertFalse({r for r in rules if r.startswith("ini.")}, rules)

    def test_ini_via_variable_checked(self):
        with tempfile.TemporaryDirectory() as t:
            sh = GOOD_SH.replace('$GPTOKEYB2 "testgame" &', 'CTRL="$GAMEDIR/testgame.ini"\n$GPTOKEYB2 "testgame" -c "$CTRL" &')
            make_port(t, sh=sh)
            (Path(t) / "testgame" / "testgame.ini").write_text("[controls]\na = return\n")
            self.assertIn("ini.key", rules_of(t))


class ScriptNoise(unittest.TestCase):
    def sh_rules(self, extra):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', 'cd "$GAMEDIR"\n' + extra))
            return rules_of(t)

    def test_echo_progress_and_state_ok(self):
        r = self.sh_rules('echo "Creating swap..."\n$ESUDO zramctl --find || {\n  echo "1" > "$GAMEDIR/state"\n  exit 1\n}\n')
        self.assertNotIn("sh.echo-message", r)

    def test_echo_before_exit_flagged(self):
        r = self.sh_rules('if [ ! -f x ]; then\n  echo "Game files missing"\n  exit 1\nfi\n')
        self.assertIn("sh.echo-message", r)

    def test_bind_quoted_target_with_spaces(self):
        r = self.sh_rules('mkdir -p "$GAMEDIR/savedata"\nbind_directories "$HOME/.local/share/Some Studio/Game" "$GAMEDIR/savedata"\n')
        self.assertNotIn("sh.bind-source", r)

    def test_kill_gptokeyb_obsolete(self):
        self.assertIn("sh.kill-gptokeyb", self.sh_rules('source "$controlfolder/utils/patcher.txt"\n$ESUDO kill -9 $(pidof gptokeyb) 2>/dev/null\n'))

    def test_bind_source_via_variable(self):
        r = self.sh_rules('CONF="$GAMEDIR/conf/"\nmkdir -p "$GAMEDIR/conf"\nbind_directories "$HOME/.thing" "$CONF"\n')
        self.assertNotIn("sh.bind-source", r)

    def test_tty_message(self):
        r = self.sh_rules('if [ ! -f x ]; then\n  printf "\\033c" > $CUR_TTY\n  echo "Missing x" > $CUR_TTY\n  exit 1\nfi\n')
        self.assertIn("sh.tty-message", r)

    def test_sdl_driver_default_is_warn(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('cd "$GAMEDIR"\n', 'cd "$GAMEDIR"\nexport SDL_AUDIODRIVER=${SDL_AUDIODRIVER:-alsa}\n'))
            self.assertIn("sh.sdl-driver", rules_of(t, "WARN"))
            self.assertNotIn("sh.sdl-driver", rules_of(t, "ERROR"))

    def test_xdg_prefix_on_command_ok(self):
        self.assertNotIn("sh.xdg", self.sh_rules('XDG_DATA_HOME="$GAMEDIR/conf" ./testgame.aarch64 --version\n'))

    def test_gameinfo_image_case(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, gameinfo=GAMEINFO.replace("./testgame/screenshot.png", "./TestGame/screenshot.png"))
            port = load(t)
            try:
                f = [x for x in run_all(port) if x.rule == "gameinfo.image"]
            finally:
                port.cleanup()
            self.assertTrue(f and "wrong case" in f[0].message and "./testgame/screenshot.png" in f[0].fix, f)

    def test_xdg_default_ok(self):
        self.assertNotIn("sh.xdg", self.sh_rules('export XDG_DATA_HOME="$HOME/.local/share"\n'))


class SDL3(unittest.TestCase):
    def test_upstream_sdl3_with_gpu_compute(self):
        # SDL3 GPU API with compute pipelines: the shim has no compute yet, so its plain "ship the shim" fix is wrong
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            gd = Path(t) / "testgame"
            shutil.copy(FIX / "gpucompute.aarch64", gd / "testgame.aarch64")
            (gd / "libs.aarch64").mkdir()
            shutil.copy(FIX / "hello.aarch64", gd / "libs.aarch64" / "libSDL3.so.0")
            port = load(t)
            try:
                f = [x for x in run_all(port) if x.rule == "libs.sdl3"]
            finally:
                port.cleanup()
            self.assertEqual(len(f), 1)
            self.assertIn("compute pipelines", f[0].message)
            self.assertIn("Disable the compute passes", f[0].fix)

    def test_needed_by_unlinked_lib(self):
        # libbar.so.1 NEEDs libcairo.so.2, but the game binary does not link libbar
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            libs = Path(t) / "testgame" / "libs.aarch64"
            libs.mkdir()
            shutil.copy(FIX / "libbar.so.1", libs / "libbar.so.1")
            (Path(t) / "testgame" / "licenses" / "LICENSE.bar").write_text("MIT")
            port = load(t)
            try:
                f = [x for x in run_all(port) if x.rule == "bin.needed"]
            finally:
                port.cleanup()
            self.assertEqual(len(f), 1)
            self.assertIn("libcairo.so.2", f[0].message)
            self.assertIn("only matters if the game loads it at runtime", f[0].message)

    def test_upstream_sdl3_is_error(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            libs = Path(t) / "testgame" / "libs.aarch64"
            libs.mkdir()
            shutil.copy(FIX / "hello.aarch64", libs / "libSDL3.so.0")
            port = load(t)
            try:
                fs = {(f.rule, f.severity) for f in run_all(port) if f.rule.startswith("libs.")}
            finally:
                port.cleanup()
            self.assertEqual(fs, {("libs.sdl3", "ERROR")})


class PRLink(unittest.TestCase):
    def test_pr_number(self):
        from pmcheck.ghpr import pr_number
        self.assertEqual(pr_number("https://github.com/PortsMaster/PortMaster-New/pull/2853"), 2853)
        self.assertEqual(pr_number("https://github.com/PortsMaster/PortMaster-New/pull/2853/files"), 2853)
        self.assertIsNone(pr_number("https://github.com/someone/PortMaster-New/pull/1"))
        self.assertIsNone(pr_number("http://github.com/PortsMaster/PortMaster-New/pull/1"))
        self.assertIsNone(pr_number("https://github.com.evil.example/PortsMaster/PortMaster-New/pull/1"))


class BadPorts(unittest.TestCase):
    def check(self, rule, **over):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, **over)
            self.assertIn(rule, rules_of(t))

    def test_min_glibc(self):
        self.check("port.json.min_glibc", attr={"min_glibc": ""})

    def test_porter(self):
        self.check("port.json.porter", attr={"porter": ["A, B"]})

    def test_genre(self):
        self.check("port.json.genres", attr={"genres": ["platform"]})

    def test_runtime_label(self):
        self.check("port.json.runtime", attr={"runtime": ["Westonpack 0.2"]})

    def test_runtime_published_after_the_snapshot(self):
        from unittest import mock
        from pmcheck import data
        with tempfile.TemporaryDirectory() as t:
            make_port(t, attr={"runtime": ["dotnet-99.0.1.squashfs"]})
            self.assertIn("port.json.runtime", rules_of(t))   # unknown offline: still an error
            with mock.patch.object(data, "runtime_in_live_catalog", return_value=True):
                self.assertNotIn("port.json.runtime", rules_of(t))
            with mock.patch.object(data, "runtime_in_live_catalog", return_value=False):
                self.assertIn("port.json.runtime", rules_of(t))

    def test_no_script_does_not_cascade_into_items_errors(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "Test Game.sh").unlink()
            got = rules_of(t)
            self.assertIn("structure.no-script", got)
            self.assertNotIn("port.json.items", got)

    def test_screenshot_size(self):
        self.check("images.screenshot-size", shot=(320, 240))

    def test_gameinfo_image(self):
        self.check("gameinfo.image", gameinfo=GAMEINFO.replace("./testgame/screenshot.png", "./screenshot.png"))

    def test_gameinfo_cover_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, gameinfo=GAMEINFO.replace("screenshot.png", "cover.png"))
            self.assertNotIn("gameinfo.image", rules_of(t))

    def test_gameinfo_cover_missing(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, gameinfo=GAMEINFO.replace("screenshot.png", "cover.png"))
            (Path(t) / "testgame" / "cover.png").unlink()
            self.assertIn("gameinfo.image", rules_of(t, "ERROR"))

    def test_no_cover_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "cover.png").unlink()
            self.assertEqual(rules_of(t, "WARN"), set())

    def test_cover_location(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "cover.png").rename(Path(t) / "testgame" / "licenses" / "cover.png")
            self.assertIn("files.cover-location", rules_of(t))

    def test_too_many_files(self):
        self.check("structure.too-many-files", extra_files=120)

    def test_sdl_driver(self):
        self.check("sh.sdl-driver", sh=GOOD_SH.replace("get_controls\n", "get_controls\nexport SDL_VIDEODRIVER=kmsdrm\n"))

    def test_above_header(self):
        self.check("sh.boilerplate", sh=GOOD_SH.replace("\nXDG_DATA_HOME", "\nFOO=1\nXDG_DATA_HOME", 1))

    def test_crlf(self):
        self.check("sh.crlf", sh=GOOD_SH.replace("\n", "\r\n"))

    def test_harbourmaster_template_message(self):
        block = ('if [ ! -f "$controlfolder/harbourmaster" ]; then\n  pm_message "This port requires the latest PortMaster to run."\n'
                 '  sleep 5\n  exit 1\nfi\n')
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace("pm_finish", block + "pm_finish"))
            self.assertNotIn("sh.pm-message-error", rules_of(t))

    def test_crlf_reported_once(self):
        # the script is parsed without the CRs: no per-line shellcheck/bash noise on top of sh.crlf
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace("\n", "\r\n"))
            r = rules_of(t, "ERROR")
            self.assertIn("sh.crlf", r)
            self.assertFalse({"sh.shellcheck", "sh.syntax"} & r, r)

    def test_wrapper_folder_in_zip(self):
        # autoinstall extracts as-is: a wrapping folder puts the .sh one level too deep
        import zipfile
        with tempfile.TemporaryDirectory() as t:
            src = Path(t) / "src"
            make_port(src)
            for wrapped in (True, False):
                z = Path(t) / f"port{wrapped}.zip"
                with zipfile.ZipFile(z, "w") as zf:
                    for f in src.rglob("*"):
                        rel = f.relative_to(src)
                        zf.write(f, f"testgame/{rel}" if wrapped else str(rel))
                r = rules_of(z, "ERROR")
                self.assertEqual("structure.wrapper" in r, wrapped, r)

    def test_duplicate_meta(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            shutil.copy(Path(t) / "testgame" / "README.md", Path(t) / "README.md")
            self.assertIn("structure.duplicate-meta", rules_of(t, "WARN"))

    def test_wrapped_pr_folder(self):
        # a zipped PR folder: <name>/{Port.sh, port.json, ..., <name>/}
        with tempfile.TemporaryDirectory() as t:
            inner = Path(t) / "testgame"
            make_port(inner)
            for n in ("port.json", "README.md", "gameinfo.xml", "screenshot.png", "cover.png"):
                (inner / "testgame" / n).rename(inner / n)
            r = rules_of(t)
            self.assertNotIn("structure.script-in-gamedir", r)
            self.assertNotIn("licenses.missing", r)
            self.assertFalse({"structure.no-gamedir", "files.missing"} & r, r)

    def test_tar_z(self):
        self.check("sh.tar-z", sh=GOOD_SH.replace("pm_finish", 'tar -xzf "data.tar.gz"\npm_finish'))

    def test_bind_source(self):
        self.check("sh.bind-source", sh=GOOD_SH.replace('mkdir -p "$GAMEDIR/conf/testgame"\n', ""))

    def test_pm_message_order(self):
        self.check("sh.pm_message-order", sh=GOOD_SH.replace("pm_finish", 'pm_message --title "x" "Hello"\npm_finish'))

    def test_home(self):
        self.check("sh.home", sh=GOOD_SH.replace("cd \"$GAMEDIR\"", 'cd "$GAMEDIR"\nexport HOME="$GAMEDIR"'))

    def test_banned_sdl(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            libs = Path(t) / "testgame" / "libs.aarch64"
            libs.mkdir()
            # any aarch64 ELF named like SDL2 is enough for the name rule; give it a .so name and DYN type via the PIE fixture
            shutil.copy(FIX / "hello.aarch64", libs / "libSDL2-2.0.so.0")
            self.assertIn("libs.banned", rules_of(t))

    def test_image_too_big(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "cover.png").write_bytes(png(64, 64) + os.urandom(120 * 1024))
            self.assertIn("images.size", rules_of(t))

    def test_image_size_just_over_limit_is_not_shown_as_equal(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            img = Path(t) / "testgame" / "cover.png"
            img.write_bytes(png(64, 64) + b"\0" * (100 * 1024 + 700 - len(png(64, 64))))
            port = load(t)
            try:
                msgs = [f.message for f in run_all(port) if f.rule == "images.size"]
            finally:
                port.cleanup()
            self.assertEqual(len(msgs), 1)
            self.assertIn("100.7 KB (limit 100 KB)", msgs[0])


class Ini(unittest.TestCase):
    def test_bad_key(self):
        rules = {f.rule for f in check_ini('[controls]\ny = "lshift"\n', "x.ini")}
        self.assertIn("ini.key", rules)

    def test_stick_deadzone(self):
        rules = {f.rule for f in check_ini('[controls]\nleft_analog_up = "up"\n', "x.ini")}
        self.assertIn("ini.deadzone", rules)

    def test_empty_key(self):
        self.assertEqual([f.rule for f in check_ini('[controls]\nup = \\"\n', "x.ini")], [])

    def test_duplicate_button(self):
        rules = {f.rule for f in check_ini('[controls:hotkey]\nr1 = a\nr1 = pop_state\n', "x.ini")}
        self.assertIn("ini.duplicate", rules)

    def test_same_button_other_section_ok(self):
        rules = {f.rule for f in check_ini('[controls]\nr1 = a\n[controls:hotkey]\nr1 = b\n', "x.ini")}
        self.assertNotIn("ini.duplicate", rules)

    def test_good(self):
        txt = '[config]\ndeadzone_x = 10000\ndeadzone_y = 10000\n[controls]\na = "space"\nleft_analog_up = "up"\n'
        self.assertEqual([f.rule for f in check_ini(txt, "x.ini")], [])


class Gptk(unittest.TestCase):
    def rules(self, txt):
        return [f.rule for f in check_gptk(txt, "x.gptk")]

    def test_good(self):
        txt = 'back = esc\nstart = enter\na = \\"\nb = space\nup = up\nup = repeat\nleft_analog_up = mouse_movement_up\nx = mouse_slow\ndeadzone_mode = scaled_radial\ndeadzone = 2000\n'
        self.assertEqual(self.rules(txt), [])

    def test_empty_value(self):
        self.assertIn("gptk.empty", self.rules("a = \nb = space\n"))

    def test_bad_key(self):
        self.assertIn("gptk.key", self.rules("a = return\n"))

    def test_select_is_back(self):
        fs = list(check_gptk("select = esc\n", "x.gptk"))
        self.assertEqual(fs[0].rule, "gptk.button")
        self.assertEqual(fs[0].fix, "back = esc")

    def test_classic_script_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t, sh=GOOD_SH.replace('$GPTOKEYB2 "testgame" &', '$GPTOKEYB "testgame.aarch64" -c "./testgame.gptk" &'))
            (Path(t) / "testgame" / "testgame.gptk").write_text("back = esc\nstart = enter\n")
            self.assertEqual(rules_of(t, "ERROR") | rules_of(t, "WARN"), set())

    def test_sections_mean_gptokeyb2(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            (Path(t) / "testgame" / "testgame.gptk").write_text('[controls]\ny = "lshift"\n')
            got = rules_of(t)
            self.assertIn("ini.key", got)
            self.assertFalse(any(r.startswith("gptk.") for r in got))


class ZipSafety(unittest.TestCase):
    def zip_with(self, name, data=b"x", symlink=False):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            zi = zipfile.ZipInfo(name)
            if symlink:
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(zi, data)
        f = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        f.write(buf.getvalue())
        f.close()
        return f.name

    def test_traversal(self):
        p = self.zip_with("../evil.sh")
        with self.assertRaises(LoadError):
            load(p)
        os.unlink(p)

    def test_absolute(self):
        p = self.zip_with("/etc/evil")
        with self.assertRaises(LoadError):
            load(p)
        os.unlink(p)

    def test_symlink_not_extracted(self):
        p = self.zip_with("game/link", b"/etc/passwd", symlink=True)
        port = load(p)
        try:
            self.assertFalse((port.root / "game" / "link").exists())
            self.assertTrue(port.symlinks)
        finally:
            port.cleanup()
            os.unlink(p)

    def test_zip_round_trip(self):
        with tempfile.TemporaryDirectory() as t:
            make_port(t)
            zp = Path(t).parent / (Path(t).name + ".zip")
            with zipfile.ZipFile(zp, "w") as z:
                for f in Path(t).rglob("*"):
                    z.write(f, f.relative_to(t))
            try:
                self.assertEqual(rules_of(zp, "ERROR"), set())
            finally:
                zp.unlink()


@unittest.skipUnless(os.environ.get("PMCHECK_MCRUST"), "set PMCHECK_MCRUST=/path/to/mcrust.zip")
class Mcrust(unittest.TestCase):
    def test_review_findings(self):
        got = rules_of(os.environ["PMCHECK_MCRUST"])
        for r in ("port.json.min_glibc", "port.json.porter", "images.size",
                  "structure.too-many-files", "runtime.bundled", "licenses.component"):
            self.assertIn(r, got)


if __name__ == "__main__":
    unittest.main()


class Guidance(unittest.TestCase):
    def fs(self, *rules):
        from pmcheck.findings import Finding, WARN
        return [Finding(r, WARN, "x") for r in rules]

    def test_quiet_for_a_small_list(self):
        from pmcheck.guidance import guidance
        self.assertEqual(guidance(self.fs("sh.template-diff", "images.size")), "")

    def test_layout_note_with_links(self):
        from pmcheck.guidance import guidance
        note = guidance(self.fs("sh.boilerplate", "files.missing"))
        self.assertIn("does not meet the PortMaster standard yet and cannot be accepted", note)
        self.assertIn("2 of the 2 findings below are about how the package", note)
        self.assertIn("portmaster.games/contribute/porting/packaging/", note)
        self.assertIn("discord.com/channels/1122861252088172575/1232622554984878120", note)
        self.assertNotIn("AI assistant", note)

    def test_ai_note_needs_three_script_findings(self):
        from pmcheck.guidance import guidance
        self.assertEqual(guidance(self.fs("sh.env-knobs", "sh.umask")), "")
        note = guidance(self.fs("sh.env-knobs", "sh.umask", "sh.launch-indirection"), links=False)
        self.assertIn("AI assistant", note)
        self.assertIn("<https://discord.com/channels/1122861252088172575/1232622554984878120>", note)

    def test_report_leads_with_the_note(self):
        from pmcheck.report import markdown
        md = markdown("p", self.fs("sh.boilerplate", "files.missing"))
        self.assertLess(md.index("findings below are about how the package"), md.index("## ⚠️ WARN"))


class FileTooBig(unittest.TestCase):
    def finding(self, name):
        from unittest import mock
        from pmcheck import data
        with tempfile.TemporaryDirectory() as t, mock.patch.object(data, "GIT_FILE_LIMIT", 1000):
            make_port(t)
            (Path(t) / "testgame" / name).write_bytes(b"x" * 5000)
            port = load(t)
            try:
                return next(f for f in run_all(port) if f.rule == "structure.file-too-big" and f.file.endswith(name))
            finally:
                port.cleanup()

    def test_single_file_gets_the_split_and_join_example(self):
        f = self.finding("testgame.port")
        self.assertIn("split -b 95M", f.snippet)
        self.assertIn('cat "${PART_FILES[@]}" > "testgame.port"', f.snippet)
        self.assertIn("pm_show_error", f.snippet)
        self.assertIn("already compressed", f.fix)

    def test_archive_gets_the_tar_example(self):
        f = self.finding("data.tar.gz")
        self.assertIn("gunzip -c | tar --no-same-owner -xf -", f.snippet)
        self.assertIn("gamedata.tar.gz.part.*", f.snippet)
