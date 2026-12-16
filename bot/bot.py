"""Discord bot: admin-only /checkport <url> and the "Check port" message app -> pmcheck report (rules + Gemini advisory).

Env (see config.example.env):
  DISCORD_TOKEN, GUILD_ID, ADMIN_ROLE_IDS (comma separated), GEMINI_API_KEY,
  PMCHECK_GEMINI_MODEL (optional), MAX_DOWNLOAD_MB (default 1024),
  CHECK_DEADLINE (default 780: seconds for download + checks; Discord drops the reply after 15 minutes),
  GITHUB_TOKEN (optional, read-only; PR files come over git, the token only helps the GitHub API fallback)
"""
import asyncio
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import discord
from discord import app_commands

from pmcheck import __version__, drive as gdrive, ghpr

ALLOWED_HOSTS = {
    "cdn.discordapp.com", "media.discordapp.net",
    "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com", "raw.githubusercontent.com", "codeload.github.com",
    "drive.usercontent.google.com",
}
TOKEN = os.environ["DISCORD_TOKEN"]
GUILD = discord.Object(id=int(os.environ["GUILD_ID"]))
ADMIN_ROLES = {int(x) for x in os.environ.get("ADMIN_ROLE_IDS", "").split(",") if x.strip()}
MAX_BYTES = int(os.environ.get("MAX_DOWNLOAD_MB", "1024")) * 1024 * 1024
DEADLINE = min(int(os.environ.get("CHECK_DEADLINE", "780")), 840)   # the interaction token lasts 15 minutes
RULES_RESERVE = 90   # seconds kept back for a rules-only run when the AI review runs out of time

intents = discord.Intents.none()
intents.guilds = True
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
lock = asyncio.Lock()


def log(msg):
    print(msg, flush=True)   # journald adds the timestamp


def is_admin(member):
    return isinstance(member, discord.Member) and any(r.id in ADMIN_ROLES for r in member.roles)


def drive_download(url):
    """Direct download link for a Google Drive file share link, else None."""
    return gdrive.file_download(url)


async def drive_folder_zips(fid):
    """[(title, download url)] of the zips in a shared Drive folder (its embedded folder view; no API key needed)."""
    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.get(gdrive.folder_view(fid), allow_redirects=True, max_redirects=3) as r:
            if r.status != 200 or r.url.host != "drive.google.com":
                raise ValueError(f"could not list the Drive folder (HTTP {r.status}); share it with \"Anyone with the link\"")
            page = await r.text()
    return gdrive.folder_zips(page)


def url_ok(url):
    u = urlparse(url)
    if u.hostname == "github.com" and "/releases/download/" not in u.path and not u.path.lower().endswith(".zip"):
        return False   # a GitHub web page, not a file
    return u.scheme == "https" and u.hostname in ALLOWED_HOSTS


async def download(url, dest):
    timeout = aiohttp.ClientTimeout(total=600)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.get(url, allow_redirects=True, max_redirects=5) as r:
            if r.status != 200:
                raise ValueError(f"download failed: HTTP {r.status}")
            if r.url.host not in ALLOWED_HOSTS:
                raise ValueError(f"redirected to a host that is not allowed: {r.url.host}")
            if r.content_type.startswith("text/"):
                raise ValueError("the link is a web page, not a zip file")
            size = 0
            total = int(r.headers.get("Content-Length") or 0)
            if total:
                log(f"  downloading {total / 1048576:.1f} MB")
            with open(dest, "wb") as fh:
                async for chunk in r.content.iter_chunked(1 << 20):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ValueError(f"file is larger than {MAX_BYTES >> 20} MB")
                    fh.write(chunk)
            return size


async def run_pmcheck(zip_path, fmt, workdir, pr=False, ai=True, budget=600, pr_files=None):
    base = ghpr.base_json_path(zip_path) if pr else None
    # TMPDIR inside the per-check folder: even a killed check leaves nothing outside it.
    env = dict(os.environ, TMPDIR=str(workdir), PMCHECK_AI_BUDGET=str(max(0, int(budget) - 30)))
    args = [str(zip_path), "--format", fmt, "--warn-only", *(["--ai"] if ai else []), *(["--pr"] if pr else []),
            *(["--pr-files", str(pr_files)] if pr_files else []), *(["--pr-base", str(base)] if base and base.is_file() else [])]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-m", "pmcheck", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), max(budget, 10))
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"check timed out after {int(budget)}s")
    if proc.returncode not in (0, 1):
        raise ValueError(err.decode(errors="replace").strip()[-500:] or "pmcheck failed")
    return out.decode(errors="replace")


async def check_target(target, workdir, pr, end, pr_files=None):
    """Rules + AI review within the time left; when that runs out, the rules alone (they take seconds)."""
    left = end - time.monotonic()
    if left > RULES_RESERVE + 60:
        try:
            return json.loads(await run_pmcheck(target, "json", workdir, pr=pr, budget=left - RULES_RESERVE, pr_files=pr_files))
        except TimeoutError as e:
            log(f"  {e}; running the rules without the AI review")
    left = end - time.monotonic()
    if left < 15:
        raise ValueError("no time left for the check")
    result = json.loads(await run_pmcheck(target, "json", workdir, pr=pr, ai=False, budget=left, pr_files=pr_files))
    result["ai"] = "AI review skipped (time limit)."
    return result


def zip_attachments(message):
    return [a.url for a in message.attachments if a.filename.lower().endswith(".zip")]


def one_zip(zips):
    """The single .zip of a message; the bot checks one port zip per message."""
    if not zips:
        raise ValueError("that message has no .zip attachment")
    if len(zips) > 1:
        raise ValueError(f"that message has {len(zips)} zips; attach one port zip per message")
    return zips[0]


async def admin(inter):
    """False (and a private answer) when the user isn't a PortMaster admin."""
    if is_admin(inter.user):
        return True
    log("  rejected: not an admin")
    await inter.response.send_message("This command is for PortMaster admins.", ephemeral=True)
    return False


async def free(inter):
    """False (and a private answer) when another check is running."""
    if lock.locked():
        log("  rejected: another check is running")
        await inter.response.send_message("A check is already running, try again in a minute.", ephemeral=True)
        return False
    return True


@tree.command(name="checkport", description="Check a PortMaster port zip against the packaging guidelines", guild=GUILD)
@app_commands.describe(url="Port .zip link (Discord, GitHub, Google Drive file or folder) or a PortMaster-New / MV-New pull request link")
@app_commands.default_permissions(manage_messages=True)
@app_commands.guild_only()
async def checkport(inter: discord.Interaction, url: str):
    url = url.strip()
    prn = ghpr.pr_number(url)
    drive = drive_download(url)
    folder = gdrive.folder_id(url)
    name = f"PR #{prn}" if prn else "Google Drive file" if drive else "Google Drive folder" if folder else (Path(urlparse(url).path).name or "?")
    log(f"/checkport {name} by {inter.user}")
    if not await admin(inter):
        return
    if folder:
        try:
            files = await drive_folder_zips(folder)
        except (ValueError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            log(f"  rejected: {e}")
            await inter.response.send_message(f"{str(e)[0].upper()}{str(e)[1:]}.", ephemeral=True)
            return
        log(f"  folder: {', '.join(t for t, _ in files)}")
        if await free(inter):
            await run_check(inter, url, drive=True, files=files)
        return
    if not prn and not drive and not url_ok(url):
        log(f"  rejected: host {urlparse(url).hostname}")
        await inter.response.send_message("Send a port .zip link (Discord attachment, GitHub release asset, Google Drive file or folder) or a PortMaster-New / PortMaster-MV-New pull request link. On mobile, use Apps → Check port on the message with the zip.", ephemeral=True)
        return
    if await free(inter):
        await run_check(inter, drive or url, prn=prn, drive=bool(drive))


@tree.context_menu(name="Check port", guild=GUILD)
@app_commands.default_permissions(manage_messages=True)
@app_commands.guild_only()
async def checkport_message(inter: discord.Interaction, message: discord.Message):
    log(f"Check port on message {message.id} by {inter.user}")
    if not await admin(inter):
        return
    try:
        url = one_zip(zip_attachments(message))
    except ValueError as e:
        log(f"  rejected: {e}")
        await inter.response.send_message(f"{str(e)[0].upper()}{str(e)[1:]}.", ephemeral=True)
        return
    if await free(inter):
        await run_check(inter, url)


async def run_check(inter, url, prn=None, drive=False, files=None):
    """Download and check a PR, one port zip, or the zips of a Drive folder (files: [(title, download url)]), then post the report."""
    await inter.response.defer(thinking=True)
    async with lock:
        tmp = Path(tempfile.mkdtemp(prefix="pmbot-"))
        try:
            t0 = time.monotonic()
            end = t0 + DEADLINE
            pr_files = None
            if prn:
                info, targets = await asyncio.wait_for(asyncio.to_thread(ghpr.fetch, url, tmp / "ports", MAX_BYTES, log), DEADLINE / 2)
                title = f"PR #{prn}" + ("" if info.get("base", ghpr.REPO) == ghpr.REPO else f" ({info['base'].split('/')[1]})") + f": {info['title']}" + ("" if info["state"] == "open" else f" ({info['state']})")
                pr_files = tmp / "pr-files.txt"
                pr_files.write_text("\n".join(info.get("files", [])) + "\n")
            else:
                files = files or [(None, url)]
                targets, title = [tmp / f"port{i}.zip" for i in range(len(files))], None
                for target, (fname, furl) in zip(targets, files):
                    try:
                        await download(furl, target)
                    except ValueError as e:
                        what = f"{fname}: {e}" if fname else str(e)
                        raise ValueError(f"{what} (share the Drive file with \"Anyone with the link\")" if drive else what) from None
            log(f"  downloaded in {time.monotonic() - t0:.0f}s; running rules + AI review")
            results, mds = [], []
            for i, target in enumerate(targets):
                t1 = time.monotonic()
                share = end - (end - t1) * (len(targets) - i - 1) / (len(targets) - i)   # split what is left between the ports
                result = await check_target(target, tmp, bool(prn), share, pr_files)
                results.append(result)
                mds.append(await run_pmcheck_md_from(result))
                c = result["counts"]
                ai = result.get("ai")
                ai_state = f"{len(ai)} AI notes" if isinstance(ai, list) else (ai or "no AI")
                log(f"  {result['port']} done in {time.monotonic() - t1:.0f}s: {c['ERROR']} errors, {c['WARN']} warnings, {c['INFO']} notes; {ai_state}")
        except (ValueError, TimeoutError, asyncio.TimeoutError, aiohttp.ClientError, json.JSONDecodeError) as e:
            log(f"  failed: {e}")
            await inter.followup.send(f"❌ Check failed: {e}")
            return
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    # One output only: the full report inline when it fits, otherwise a headline plus the report as a file.
    md = "\n\n---\n\n".join(mds)
    if title:
        md = f"**{title}**\n<{url}>\n\n{md}"
    if len(md) <= 1900:
        await inter.followup.send(md, suppress_embeds=True)
        return
    counts = "; ".join(f"**{r['port']}**: {r['counts']['ERROR']} errors, {r['counts']['WARN']} warnings, {r['counts']['INFO']} notes" for r in results)
    head = (f"**{title}**\n" if title else "") + counts + f". Full report attached (pmcheck {__version__})."
    if any(f.get("rule") == "sh.reinvented" for r in results for f in r["findings"]):
        head += "\nThe launch script redoes work PortMaster already does; the first section of the report shows what replaces each block."
    from types import SimpleNamespace
    from pmcheck.guidance import guidance
    note = guidance([SimpleNamespace(rule=f["rule"], severity=f["severity"]) for r in results for f in r["findings"]], links=False)
    if note:
        head += "\n\n" + note
    fname = f"pmcheck-pr{prn}.md" if prn else f"pmcheck-{results[0]['port']}.md"
    await inter.followup.send(head, file=discord.File(io.BytesIO(md.encode()), filename=fname), suppress_embeds=True)


async def run_pmcheck_md_from(result):
    """Render markdown from the JSON result (avoids a second check and a second Gemini call)."""
    from pmcheck.findings import Finding
    from pmcheck.report import markdown
    fs = [Finding(**{k: f.get(k, {"line": 0, "listing": []}.get(k, "")) for k in ("rule", "severity", "message", "file", "line", "fix", "snippet", "listing")})
          for f in result["findings"]]
    return markdown(result["port"], fs, result.get("ai"))


def clean_stale():
    """Remove check folders left by a crash or kill (the container's /tmp is a RAM tmpfs, also wiped on restart)."""
    root = Path(tempfile.gettempdir())
    for d in list(root.glob("pmbot-*")) + list(root.glob("pmcheck-*")):
        shutil.rmtree(d, ignore_errors=True)


@client.event
async def on_ready():
    await tree.sync(guild=GUILD)
    print(f"pmcheck bot ready as {client.user}", flush=True)


if __name__ == "__main__":
    if not ADMIN_ROLES:
        sys.exit("ADMIN_ROLE_IDS is empty; refusing to start an unrestricted bot.")
    clean_stale()
    client.run(TOKEN)
