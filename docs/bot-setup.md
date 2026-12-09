# /checkport bot: setup guide

These steps deploy the admin-only Discord port checker on the build server: rules plus the Gemini advisory review.
Plan for about 30 minutes. Everything used is free.

## 0. What you need
- Admin rights on the PortMaster Discord server.
- A Google account, for the Gemini key.
- The build server (`pmuser`) with `sudo` once, to install podman.
- The `pmcheck` code in a **public** GitHub repo, `PortsMaster/pmcheck`. The PR check installs it on fork PRs, which get no secrets, so a private repo won't work. The repo holds no secrets: the token and the Gemini key stay in the server's env file.

## 1. Put the code on GitHub
Create `PortsMaster/pmcheck` as a **public** repo with no README, licence or .gitignore (the code brings its own). Then, on the machine that has `/root/compile/pmcheck`:
```bash
cd /root/compile/pmcheck
git init -b main && git add . && git commit -m "pmcheck 0.1.0"
git remote add origin git@github.com:PortsMaster/pmcheck.git
git push -u origin main
git tag v0.1.0 && git push --tags
```
The tag is also what the PR workflow pins later.

## 2. Create the Discord application
1. Open https://discord.com/developers/applications and choose **New Application**. Name it `PortMaster Checker`.
2. **Bot** tab:
   - Choose **Reset Token**, then copy the token. Discord shows it once; it becomes `DISCORD_TOKEN`.
   - Turn **Public Bot** off, so only you can invite it.
   - Under **Privileged Gateway Intents**, turn on **Message Content Intent** only. `/checkport` needs it to read the attachments of a linked message. Leave the other two off. The **Check port** message app works without it.
3. **Installation** tab: set **Install Link** to *None*.
4. **OAuth2 → URL Generator**:
   - Scopes: `bot` and `applications.commands`.
   - Bot permissions: `View Channels`, `Send Messages`, `Attach Files`, `Read Message History` (the last one is needed to fetch a linked message).
   - Open the generated URL, pick the PortMaster server, and choose **Authorize**.

## 3. Collect the server and role IDs
1. In Discord, go to **User Settings → Advanced** and turn on **Developer Mode**.
2. Right-click the server icon → **Copy Server ID**. This is `GUILD_ID`.
3. Go to **Server Settings → Roles**, right-click each role allowed to use the command (admins, reviewers) → **Copy Role ID**. Comma-separated, these become `ADMIN_ROLE_IDS`.

## 4. Create the Gemini API key
1. Open https://aistudio.google.com/apikey.
2. Choose **Create API key**, in a new project. Don't enable billing: the free tier needs none.
3. Copy the key. This is `GEMINI_API_KEY`.

On the free tier, Google may use the prompts to improve its models. That's fine here because port files are public anyway. You can check the free rate limits in AI Studio under the key's project. One `/checkport` is one request.

## 5. Install podman on the build server
```bash
sudo apt update && sudo apt install -y podman git
sudo loginctl enable-linger pmuser     # lets pmuser's services run without a login session
```
Everything after this runs as `pmuser`, with no sudo.

## 6. Get the code and build the image
```bash
cd ~/git-scripts
git clone https://github.com/PortsMaster/pmcheck.git
cd pmcheck
podman build -t pmcheck-bot -f bot/Containerfile .
```
The image is `python:3.12-slim` plus `binutils` and `shellcheck`, with pmcheck and discord.py installed. It runs as an unprivileged user.

## 7. Configure
```bash
mkdir -p ~/.config/systemd/user
cp bot/config.example.env ~/.config/pmcheck-bot.env
chmod 600 ~/.config/pmcheck-bot.env
nano ~/.config/pmcheck-bot.env
```
Fill in:
```
DISCORD_TOKEN=<token from step 2>
GUILD_ID=1122861252088172575
ADMIN_ROLE_IDS=1122861574328172635,1298913839919665284,1123158742175846432,1285521357752242187,1171201908615168001
GEMINI_API_KEY=<key from step 4>
PMCHECK_GEMINI_MODEL=gemini-flash-latest
MAX_DOWNLOAD_MB=1024
CHECK_DEADLINE=780
GITHUB_TOKEN=<token from "GitHub token" below>
```
- `gemini-flash-latest` follows Google's current Flash model, so retirements don't break it. To pin a model, list the ones your key can use:
  `curl -s -H "x-goog-api-key: $GEMINI_API_KEY" https://generativelanguage.googleapis.com/v1beta/models | grep '"name"'`
- `GITHUB_TOKEN` is optional. PR files come over anonymous git (HTTPS), which doesn't count against the GitHub API limit; a check makes one API call, for the PR title. The token only matters when git can't reach GitHub and the bot falls back to the API (about 5 calls plus one per file; 60 per hour per IP without a token, 5000 with one). Steps below.
- The bot refuses to start when `ADMIN_ROLE_IDS` is empty.

### GitHub token (optional, for the API fallback)
1. Open https://github.com/settings/personal-access-tokens. You can also get there from your avatar (top right) → **Settings** → **Developer settings** at the bottom of the left menu → **Personal access tokens** → **Fine-grained tokens**.
2. Click **Generate new token**.
3. Fill in the form:
   - **Token name:** `pmcheck-bot`.
   - **Expiration:** up to 1 year. Note the date: when it expires, PR checks fail with the rate-limit message again.
   - **Resource owner:** your own account.
   - **Repository access:** **Public repositories** (read-only access to public repos, all the bot needs).
   - **Permissions:** leave everything as it is.
4. Click **Generate token** and copy it. It starts with `github_pat_`, and GitHub shows it only once.
5. Put it in `~/.config/pmcheck-bot.env` on the `GITHUB_TOKEN=` line, with no spaces or quotes:
   ```
   GITHUB_TOKEN=github_pat_xxxxxxxxxxxxxxxx
   ```
6. Check that GitHub accepts it (doesn't print the token):
   ```bash
   curl -s -H "Authorization: Bearer $(sed -n 's/^GITHUB_TOKEN=//p' ~/.config/pmcheck-bot.env)" https://api.github.com/rate_limit | grep -m1 '"limit"'
   ```
   `"limit": 5000` means it works. `"limit": 60` or `Bad credentials` means the line is wrong; fix it and check again.
7. If the bot already runs as a service, restart it, since it reads the env file only at start: `systemctl --user restart pmcheck-bot`.

To renew an expired token, open it on the same GitHub page, click **Regenerate token**, and do steps 5 to 7 again. The token stays in the env file on the server only; never put it in the repo.

## 8. First run in the foreground
```bash
podman run --rm --env-file ~/.config/pmcheck-bot.env \
  --read-only --tmpfs /tmp:rw,size=8g,mode=1777 \
  --cap-drop=ALL --security-opt no-new-privileges \
  localhost/pmcheck-bot:latest
```
Wait for `pmcheck bot ready as PortMaster Checker#1234`, then go to step 10 to test it. Stop it with Ctrl+C.

## 9. Run it as a service
```bash
cp bot/pmcheck-bot.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now pmcheck-bot
systemctl --user status pmcheck-bot
journalctl --user -u pmcheck-bot -f      # live log
```
The service restarts on failure and starts again on reboot, because of the linger from step 5.

## 10. Test in Discord
1. **Admin:** run `/checkport url:<link to a port zip>`.
   - To get a link, right-click a zip attachment in Discord and choose **Copy Link**. A GitHub release asset link also works.
   - After 10 to 60 seconds the bot posts the report once: inline when it's short, otherwise a one-line headline with `pmcheck-<port>.md` attached. The AI review is the last section.
2. **A message:** on a message with a port zip attached, open the message menu (right-click on desktop; long-press on mobile), then choose **Apps → Check port**. Or copy the message's link (**Copy Message Link**) and run `/checkport url:<message link>`. The bot checks every `.zip` attached to the message, up to 3. This is the way to go on Discord mobile, which can't copy attachment links.
3. **A PR:** `/checkport url:https://github.com/PortsMaster/PortMaster-New/pull/<number>`. The bot downloads every port folder the PR adds or changes (`ports/<name>/`, at the PR's latest commit, up to 3 ports) and checks it with the strict PR layout. The report starts with the PR title.
4. **Non-admin account:** the command is hidden, or answers *"This command is for PortMaster admins."*
5. **A link from another site, or a GitHub page that is not a PR:** the bot answers *"Send a port .zip link (Discord attachment or GitHub release asset), a link to a Discord message with a .zip attached, or a PortMaster-New / PortMaster-MV-New pull request link."*
6. **darkspasm as a check:** the original zip gives 1 error (`min_glibc`), 1 warning (duplicate `r1` in the hotkey section) and 1 note.

To follow checks live on the server: `journalctl --user -u pmcheck-bot -f`. Each check logs who ran it, the download, and the result:
```
/checkport darkspasm.zip by someadmin
  downloading 11.6 MB
  downloaded 11.6 MB in 2s; running rules + AI review
  done in 14s: 1 errors, 1 warnings, 2 notes; 3 AI notes
```

If the report shows `AI review unavailable (HTTP 429, rate limited)`, the free-tier limit was hit. The rules report is still complete.

## 11. Optional: lock the command down further in Discord
Go to **Server Settings → Integrations → PortMaster Checker → /checkport** (and **Check port**). There you can limit each command to the admin roles and to a single channel such as `#port-check`. This works on top of the role check in the bot's code.

## 12. Updating
**Rules, prompt or bot code:**
```bash
cd ~/git-scripts/pmcheck && git pull
podman build -t pmcheck-bot -f bot/Containerfile .
systemctl --user restart pmcheck-bot
```
- The AI rules live in `pmcheck/prompt/rules.md` (its "Valid, never report these" list stops repeat false positives). `pmcheck/prompt/reference.md` is the porting reference; only the section for the detected engine (gmloader, Westonpack, Godot, ...) is sent with each check. Editing either needs the same rebuild.
- Before changing rules, test locally: `pip install . && pmcheck some-port.zip` (add `--ai` with `GEMINI_API_KEY` set).

## Troubleshooting
| Symptom | Cause / fix |
|--|--|
| `/checkport` not in the command list | The commands sync to the guild at startup. Check `GUILD_ID`, restart, then reload Discord with Ctrl+R. |
| `KeyError: 'DISCORD_TOKEN'` | The env file wasn't passed; check the path in the service file. |
| `Improper token has been passed` | The token was reset or mistyped; reset it again in step 2. |
| `download failed: HTTP 404/403` | The Discord attachment link expired (they're signed for about 24 h); copy a fresh link, or link the message instead (the bot fetches fresh attachment links). |
| `the bot sees that message as empty` | **Message Content Intent** is off (step 2). Turn it on in the Developer Portal; no restart is needed. Or use **Apps → Check port** on the message. |
| `the bot can't read that channel` / `the bot can't see its channel` | Give the bot **View Channel** and **Read Message History** in that channel or thread, or use **Apps → Check port** on the message. |
| **Check port** missing from the message's **Apps** menu | Same as `/checkport` missing: the commands sync at startup; restart, then reload Discord. |
| `check timed out` / "AI review skipped (time limit)" | Download plus checks have to finish inside Discord's 15 minutes (`CHECK_DEADLINE`, max 840 s). The journal shows "downloaded in Ns" and "done in Ns" per port. |
| `AI review skipped: no GEMINI_API_KEY` | The key is missing from the env file. |
| `AI review unavailable (HTTP 503 ...)` | Google's free Flash model is overloaded. The bot retries twice (5 s, 20 s), then falls back to `gemini-flash-lite-latest` (`PMCHECK_GEMINI_FALLBACK`, empty disables it). If all fail, run the check again later; the rules report is complete either way. |
| A PR link answers `input is not a zip file or folder` | The bot is older than 0.1.4. Pull, rebuild and restart (step 12), then check `journalctl`: a PR check logs `/checkport PR #<n>`. |
| `git fetch failed: ...` / `git checkout failed: ...` | git's own last error line follows. A log line `git fetch unavailable (...); using the GitHub API` means git couldn't reach GitHub and the API fallback ran instead. |
| `GitHub API rate limit reached (..., no GITHUB_TOKEN set ...)` | More than 60 GitHub API calls in an hour from the server; set `GITHUB_TOKEN`. |
| `GitHub API rate limit reached (5000 requests/hour for this GITHUB_TOKEN)` | The token's hourly limit was used up; wait for the reset. |
| `GitHub's secondary rate limit stopped the downloads` | Big PRs (many MB of blobs) can trip GitHub's burst limit even with a token. The bot already waits and retries; run the check again a few minutes later. |
| `GitHub returned HTTP 403 ...: <message>` | GitHub's own reason follows the colon (e.g. the token has no access to that repo). |
| `GitHub is rate limiting file downloads (HTTP 429)` | raw.githubusercontent.com limits anonymous downloads per IP; set `GITHUB_TOKEN`. |
| `AI review unavailable (no answer ... within 150s)` | The model hung; the bot already tried the fallback model. Run the check again. |
| `AI review unavailable (HTTP 404 ...)` | The model name is retired; set `PMCHECK_GEMINI_MODEL=gemini-flash-latest` and restart. |

## Security summary
- Port code is never executed: zips are only parsed, plus `readelf`/`objdump`/`shellcheck`.
- Nothing is kept: each check runs in its own folder under the container's `/tmp`, which is deleted when the check ends, also on failure or timeout. `/tmp` is a RAM tmpfs (8 GB cap) that disappears on every restart, and leftovers from a crash are removed when the bot starts.
- Zips that contain `..` paths, absolute paths or symlinks, or that expand into a zip bomb, are rejected.
- Only Discord and GitHub https links are accepted, with a size cap and one check at a time.
- The container runs read-only and unprivileged, with no capabilities, and with memory, CPU and process limits.
- The Gemini review only sees text files and can't act. Its output is advisory.
