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

from pmcheck import __version__, ghpr

ALLOWED_HOSTS = {
    "cdn.discordapp.com", "media.discordapp.net",
    "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com", "raw.githubusercontent.com", "codeload.github.com",
}
TOKEN = os.environ["DISCORD_TOKEN"]
GUILD = discord.Object(id=int(os.environ["GUILD_ID"]))
ADMIN_ROLES = {int(x) for x in os.environ.get("ADMIN_ROLE_IDS", "").split(",") if x.strip()}
MAX_BYTES = int(os.environ.get("MAX_DOWNLOAD_MB", "1024")) * 1024 * 1024
DEADLINE = min(int(os.environ.get("CHECK_DEADLINE", "780")), 840)   # the interaction token lasts 15 minutes
RULES_RESERVE = 90   # seconds kept back for a rules-only run when the AI review runs out of time
MAX_ZIPS = 3   # zips checked from one message, as with PR ports
MESSAGE_LINK = re.compile(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?")

intents = discord.Intents.none()
intents.guilds = True
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
lock = asyncio.Lock()


def log(msg):
    print(msg, flush=True)   # journald adds the timestamp


def is_admin(member):
    return isinstance(member, discord.Member) and any(r.id in ADMIN_ROLES for r in member.roles)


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
    # TMPDIR inside the per-check folder: even a killed check leaves nothing outside it.
    env = dict(os.environ, TMPDIR=str(workdir), PMCHECK_AI_BUDGET=str(max(0, int(budget) - 30)))
    args = [str(zip_path), "--format", fmt, "--warn-only", *(["--ai"] if ai else []), *(["--pr"] if pr else []),
            *(["--pr-files", str(pr_files)] if pr_files else [])]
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


def message_link(url):
    """(guild, channel, message) IDs of a Discord message link, else None."""
    m = MESSAGE_LINK.fullmatch(url.strip())
    return tuple(int(g) for g in m.groups()) if m else None


def zip_attachments(message):
    return [a.url for a in message.attachments if a.filename.lower().endswith(".zip")]


async def linked_zips(link):
    """The .zip attachment links of a linked message, fetched fresh (the URLs come back newly signed)."""
    guild_id, channel_id, message_id = link
    try:
        msg = await client.get_partial_messageable(channel_id, guild_id=guild_id).fetch_message(message_id)
    except discord.NotFound:
        raise ValueError("that message no longer exists, or the bot can't see its channel")
    except discord.Forbidden:
        raise ValueError("the bot can't read that channel (it needs View Channel and Read Message History there)")
    zips = zip_attachments(msg)
    if zips:
        return zips
    if not msg.attachments and not msg.content and not msg.embeds:
        raise ValueError("the bot sees that message as empty: it needs the Message Content intent to read attachments "
                         "from a link. The **Check port** app on the message itself works without it")
    raise ValueError("that message has no .zip attachment")


async def gate(inter):
    """Admin and one-check-at-a-time checks; True when the check may start."""
    if not is_admin(inter.user):
        log("  rejected: not an admin")
        await inter.response.send_message("This command is for PortMaster admins.", ephemeral=True)
        return False
    if lock.locked():
        log("  rejected: another check is running")
        await inter.response.send_message("A check is already running, try again in a minute.", ephemeral=True)
        return False
    return True


@tree.command(name="checkport", description="Check a PortMaster port zip against the packaging guidelines", guild=GUILD)
@app_commands.describe(url="Port .zip link (Discord attachment or GitHub), a link to a Discord message with a .zip attached, or a PortMaster-New / PortMaster-MV-New pull request link")
@app_commands.default_permissions(manage_messages=True)
@app_commands.guild_only()
async def checkport(inter: discord.Interaction, url: str):
    url = url.strip()
    prn = ghpr.pr_number(url)
    link = message_link(url)
    name = f"PR #{prn}" if prn else f"message {link[2]}" if link else (Path(urlparse(url).path).name or "?")
    log(f"/checkport {name} by {inter.user}")
    if link and link[0] != GUILD.id:
        log("  rejected: message in another server")
        await inter.response.send_message("Link a message from this server.", ephemeral=True)
        return
    if not prn and not link and not url_ok(url):
        log(f"  rejected: host {urlparse(url).hostname}")
        await inter.response.send_message("Send a port .zip link (Discord attachment or GitHub release asset), a link to a Discord message with a .zip attached, or a PortMaster-New / PortMaster-MV-New pull request link.", ephemeral=True)
        return
    if await gate(inter):
        await run_check(inter, url, prn=prn, link=link)


@tree.context_menu(name="Check port", guild=GUILD)
@app_commands.default_permissions(manage_messages=True)
@app_commands.guild_only()
async def checkport_message(inter: discord.Interaction, message: discord.Message):
    log(f"Check port on message {message.id} by {inter.user}")
    zips = zip_attachments(message)
    if not zips:
        log("  rejected: no .zip attachment")
        await inter.response.send_message("That message has no .zip attachment.", ephemeral=True)
        return
    if await gate(inter):
        await run_check(inter, message.jump_url, zips=zips)


async def run_check(inter, url, prn=None, link=None, zips=None):
    """Download and check a PR, a message's zips or one zip link, then post the report."""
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
                title = None
                if link:
                    zips = await linked_zips(link)
                zips = zips or [url]
                if len(zips) > MAX_ZIPS:
                    raise ValueError(f"that message has {len(zips)} zips; the bot checks up to {MAX_ZIPS} at a time")
                targets = [tmp / ("port.zip" if len(zips) == 1 else f"port-{i + 1}.zip") for i in range(len(zips))]
                for z, target in zip(zips, targets):
                    await download(z, target)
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
        except (ValueError, TimeoutError, asyncio.TimeoutError, aiohttp.ClientError, json.JSONDecodeError, discord.HTTPException) as e:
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
    fs = [Finding(**{k: f.get(k, "" if k not in ("line",) else 0) for k in ("rule", "severity", "message", "file", "line", "fix", "snippet")})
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
