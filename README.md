# pmcheck

A static packaging checker for PortMaster ports. It only parses files and runs `readelf`/`objdump`/`shellcheck`, and never executes port code.

- **Library + CLI**: `pmcheck <zip|folder|PR link> [--pr] [--format md|json|github] [--ai] [--warn-only]`. Testing zips accept either layout; `--pr` enforces the PortMaster-New layout. A `https://github.com/PortsMaster/PortMaster-New/pull/<n>` link downloads and checks the ports that PR touches.
- **Discord bot**: `/checkport <zip, Google Drive file or folder, or PR link>` and the **Check port** message app, admin roles only (rules + Gemini advisory review). Setup: `docs/bot-setup.md`.
- **PR check**: `workflows/port_check.yaml` → copy it to `PortMaster-New/.github/workflows/`. Rules only.

## Goal
A port check the porter can trust line by line. Each check explains a line in two parts:
- **Every line of a launch script gets a known explanation.** pmcheck says what the line does in this port (its use case) and what to do with it: never runs, can go, shorter form, needs a fix, needs the crew's OK, or fine as it is (fine lines are needed and not listed: the porter is never asked about a warranted line). A line that ends up under "Not in the template, no known reason" is a gap in pmcheck, not in the port.
- **The verdict follows today's standard.** That means PortMaster's current docs and rules (the porting docs, the hard rules, `funcs.txt`), PortMaster-New's own build and CI tools (`tools/build_release.py`: whatever it warns about or rejects, pmcheck reports first) and the site templates in `pmcheck/templates/site/`. Many merged PortMaster-New scripts are older than that standard, so "a merged port does it" never makes a line fine. A rule's text cites the templates or docs, never "merged ports".
- **A wrong note is worse than none.** Before a new explainer or rule ships:
  - run it over every merged script, only to confirm it never says something false about a script;
  - check that a valid variant stays clean (`tests/test_mutations.py`);
  - add a test with the real case that showed the gap.
- **Reviews feed the checker.** When a PR review finds a listed line with no reason, or a line pmcheck hid but should have reported (exempted or counted as standard by mistake), the fix is a new explainer in `pmcheck/explain.py` or a narrower exemption in `pmcheck/scriptnorm.py`. Examples: FreeDink (0.2.64: launcher handoff, soundfont, archive clean-up) Hylics (0.2.65: two-build launch test, `$DEVICE_ARCH` tests, installer unpacks) and MV PR 188 (0.2.67: a recomp launched from a binary the PR doesn't ship; the hard rules on where code comes from get their own `legal.*` checks) MV PR 193 (0.2.68: `bind_files` sources created in a `for` loop or by `cp`) PR 2945 (0.2.69: Steam stubs and emulators, a run script hiding `LD_PRELOAD`, a bind over PortMaster's own folder) and 20 Minutes Till Dawn (0.2.70: a launcher written by portmaster-unity's `pmu port new` and trimmed by hand: blocks that never run are listed whole, lines the generator wrote and nothing faults are not listed, and what the trim broke is reported) and the 2026-12-16 reviews (0.2.71: LÖVE 11.5 ships with PortMaster and needs no runtime entry, `availability` for ports that need the player's ROM or disc, an update that drops a porter or relabels a paid game, a screenshot copied from the cover, a kill name held in a path variable, a player-data folder the package doesn't ship, game data shipped despite "from your own disk images", decomps named in licence notices, the upstream repository's own decomp/AI notes, and Nintendo fan games, which go to Multiverse).
- **Text for porters describes the script, never the person.** Every finding comes with a concrete replacement.

## Run
```bash
pip install .            # Pillow; binutils + shellcheck from the OS
pmcheck port.zip
pmcheck --sweep PortMaster-New/ports      # rule hit counts across all ports
GEMINI_API_KEY=... pmcheck port.zip --ai  # adds the AI review section
python3 -m unittest discover -s tests -t .
```

Exit codes: 0 ok, 1 errors found (0 with `--warn-only`), 2 could not load.

## Tests
- `tests/test_mutations.py`: about 100 planted errors, each injected into a clean port, must be caught at the right severity; about 50 valid variants (template lines, quoted paths, wrapper scripts, shim builds ...) must add no ERROR or WARN. Every false positive found in a real port gets a valid variant here.
- `tests/test_rules.py`: rule details, layouts, zip safety.
- Real-port corpus (local, not in this repo): `/root/compile/pmcheck-corpus/run.py` checks about 120 ports (testing-thread zips, PRs, a PortMaster-New sample, Cebion's ports) against a reviewed baseline and prints every new or vanished finding.

## Rules
`pmcheck/rules.py` (one `@check` function per area), `pmcheck/ini.py` (gptokeyb2), lists in `pmcheck/data.py`.
The AI prompt is `pmcheck/prompt/rules.md`, so admins can edit it without touching code.
gptokeyb2 key names: `pmcheck/g2keys.json`, generated from `gptokeyb2/src/keys.c`.
Standard launch-script lines (`sh.nonstandard`): `pmcheck/script_lines.json`, normalized lines found in at least 10 merged PortMaster-New scripts plus the percentiles of non-standard lines per merged port. Refresh it with `tools/build_script_lines.py` (instructions at the top of the file) when the template changes.
What merged ports ship besides the script (`files.extra-code`, `sh.launch-indirection`): `pmcheck/port_files.json`, the Python helpers shared by several ports (by hash), how much Python of its own ordinary ports ship, and that no merged script starts the game through another script. Refresh it with `tools/build_port_files.py <PortMaster-New checkout>` (sparse checkout of `*.sh`, `*.py`, `patchscript*`; never `git ls-tree -l` on a blobless clone).

Which builds of the shared loaders merged ports ship (`files.loader-build`): `pmcheck/known_binaries.json`, git blob ids of every `*.aarch64` and `*.so*` file at least 20 ports ship, read from `git ls-tree -r` without downloading any file. Refresh it with `tools/build_known_binaries.py <ls-tree output>`.
Templates and peers (`sh.template-diff`, `sh.length`, the AI review's comparison): `pmcheck/templates/site/` (the website's script templates, refresh with `tools/build_site_templates.py <script-templates.md>`), `pmcheck/templates/new/` (templates for engines the site doesn't have yet, plus `_patterns.sh` with documented building blocks), `pmcheck/templates/gen/` (launchers a generator writes, e.g. `pmu.sh` from portmaster-unity's `pmu port new`: the generator's code lines with pmcheck's one-line note above each group; a script made from one has those lines left out of the listing unless a rule faults them, refresh by hand when the generator's template changes), and `pmcheck/script_peers.json` (every merged script with kind tags and hashed lines, refresh with `tools/build_peers.py <PortMaster-New checkout>`).
Why each `sh.template-diff` block is there (`pmcheck/explain.py`): blocks are grouped by what to do with them (never runs / can go / shorter form / needs a fix / needs the crew's OK / not in the template, no known reason; a block an explainer calls fine is needed and left out), one short line each, in `Finding.listing` (rendered as lists so a raw .md reads well too). A block with no explainer but a comment right above it is only counted. One explainer per known pattern, e.g. a block guarded by a port path that isn't shipped and that nothing creates (never runs), `${X+x}` / `${X:-}` defaults nothing sets, a second EXIT trap, a `uname -m` check next to port.json's `arch`, clean-up the setup already does, a variable naming a shipped file (`FRONTEND=minife.${DEVICE_ARCH}`, needed), removing the archive the script just unpacked (needed), `SDL_SOUNDFONTS` pointing at a shipped `.sf2` (fine, needs FluidSynth in the CFW's SDL2_mixer), a launcher handoff (the port's own picker writes its choice to a file the script reads back), a `(set -o pipefail; gunzip | tar)` subshell (shorter), a launch library test (`LD_TRACE_LOADED_OBJECTS`/`ldd`) that picks between two builds and everything inside it (can go: `min_glibc` already filters), `RUBYLIB` next to an mkxp.json `rubyLoadpath`, a fixed `echo` note, a player's installer unpacked with a bundled 7za (shorter), `chmod +x` of a shipped binary (needed), a `$DEVICE_ARCH` test against port.json's single `arch` (always true / never runs; a multi-arch port's test is left alone). Blocks that never run (a guard on a port path nothing ships or creates, a function nothing calls, a `case` no pattern of which matches the value a sourced `port.env` sets) and a `chmod`/`mkdir -p` the script already ran are listed whole, including lines that otherwise count as template or game-specific: a clean script has neither. A comment at the end of a line counts as a comment when it is a sentence. A line the port needs (an `export` the patchscript reads) drops out of the list; a block with no explainer is listed without a note. A wrong note is worse than none. The verdict (needed, fine, can go, fix) follows PortMaster's current docs and the site templates, never what merged ports happen to do: many merged scripts predate today's standard. The sweep over merged ports only checks that no note says something false about a script.
Hard-rules checks (`port.rom-source`, `port.apk-source`, `files.anticheat`, `port.listed`): where the player's files come from, a compatibility host that answers an online game's anti-cheat, and a second port of a game the main or Multiverse catalog already lists (`data.listed_ports()`, both catalogs cached six hours, skipped with `PMCHECK_OFFLINE=1`).
Scripts that write into PortMaster's own folder (`sh.controlfolder-write`, ERROR): a folder made at `~/.local/share/PortMaster` makes every other port's header pick that empty folder. `tools/find_controlfolder_writers.py <folder|script.sh>` runs the same check on loose `.sh` files, e.g. a device's `ROMS/Ports`.
Scripts that redo PortMaster's own work (`sh.reinvented`, shown first in the report): a score from script length, shell functions, a generator banner, the blocks in `data.REINVENT_SIGNALS` (each with what PortMaster provides instead) and the related findings in `data.REINVENT_RULES`. WARN at `REINVENT_WARN`, ERROR at `REINVENT_ERROR`, calibrated so no merged port reaches ERROR. The text is read by the porter: it describes the script, never the person.

## Bot deployment (build server)
```bash
podman build -t pmcheck-bot -f bot/Containerfile .
cp bot/config.example.env ~/.config/pmcheck-bot.env   # fill in token, guild, admin role IDs, Gemini key
cp bot/pmcheck-bot.service ~/.config/systemd/user/ && systemctl --user enable --now pmcheck-bot
```
Discord app: bot scope + `applications.commands`, no privileged intents. The bot refuses to start without `ADMIN_ROLE_IDS`.
