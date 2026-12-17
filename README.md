# zoom-agent

AI-agent-native, token-efficient CLI for Zoom's web client. One line of
pointer JSON on stdout per command; full payloads/screenshots on disk.

Successor to `lesterppo/zoom-cli` + `lesterppo/zoom-meeting-bot`, rebuilt
2026-12-18 after live VM + signed-in browser tests (see `MAP.md`).

## The one thing to know first

**Anonymous automated joins are refused by Zoom** — *"Automated bots aren't
allowed to join this meeting"* (live-verified 2026-12-18, test meeting, VM
and cloud egress). This CLI classifies that as `bot_blocked` (exit 3) and
never retries with stealth/fingerprint tricks.

**Signed-in joins work** via the direct web-client route
`app.zoom.us/wc/join/<id>` (the `zoom.us/j` interstitial "Join from browser"
button can silently no-op). So: sign in once into a persistent profile on a
machine you control, then join/attend/cron reuse it.

```bash
git clone https://github.com/lesterppo/zoom-agent-cli && cd zoom-agent-cli
./install.sh        # deps + Playwright Chromium + ~/.local/bin/zoom-agent
# manual equivalent:
# pip install -r requirements.txt && python3 -m playwright install chromium
# chmod +x zoom_agent.py && ln -sf "$PWD/zoom_agent.py" ~/.local/bin/zoom-agent

zoom-agent doctor
zoom-agent login                 # headed browser; YOU sign in, profile saved
zoom-agent whoami
zoom-agent test                  # Zoom live test meeting, signed-in profile
```

On a headless box run browser commands under `xvfb-run -a`.

## Commands

| Command | Mode | What |
|---|---|---|
| `map [--full]` | local | Zoom website surface map |
| `doctor` | local+HTTPS | python/playwright/xvfb/crontab/proxy/profile/egress |
| `info <url\|id>` | local | parse invite; passcode never printed |
| `preflight <url\|id>` | HTTPS | meeting exists? `ok`/`invalid`/`error`, no browser |
| `login [--profile-dir D]` | browser | human sign-in into persistent profile |
| `whoami` | browser | signed-in display name |
| `join <url\|id> [--name N] [--duration M] [--stay-min M] [--dry-run]` | browser | join muted/camera-off, stay, leave, evidence |
| `chat <url\|id> "msg" [--to X]` | browser | join, send chat, leave |
| `participants <url\|id>` | browser | join, list participants, leave |
| `test [--stay-min M]` | browser | self-test vs Zoom's live test meeting |
| `attend --config meetings.yaml [--meeting NAME] [--validate\|--dry-run]` | browser | join due meeting from config |
| `cron print\|install\|list\|remove [--every 5]` | local | cron job joining due meetings |

Exit codes: `0` ok · `1` error · `2` not-due/invalid · `3` bot_blocked/auth.

## Cron job to join meetings

```bash
cp meetings.example.yaml meetings.yaml   # fill in your meetings (gitignored)
zoom-agent attend --config meetings.yaml --validate
zoom-agent cron print   --config meetings.yaml
zoom-agent cron install --config meetings.yaml   # every 5 min due-check
zoom-agent cron list
zoom-agent cron remove
```

The installed line is flock-guarded (no overlapping joins), runs under
`xvfb-run`, and logs pointer JSON to `~/.zoom-agent/out/cron.log`. It joins
only inside a meeting's window (`join_lead_min` before to `join_grace_min`
after start), muted with camera off, and leaves after
`duration_min + 3` minutes.

No local crontab? `.github/workflows/zoom-attend.yml` is the GitHub Actions
cron equivalent (`*/5` due-check + manual dispatch test mode). Signed-in
CI joins restore Zoom-only cookies from a repo secret you set yourself:

```bash
zoom-agent login                                   # on your own machine
zoom-agent export-state --out zoom-storage-state.json   # Zoom domains only
base64 -w0 zoom-storage-state.json | gh secret set ZOOM_STORAGE_STATE_B64
gh secret set ZOOM_MEETINGS_YAML < meetings.yaml
```

The export file is a credential — never commit/share it, revoke by signing out of Zoom.
Actions secrets are encrypted and fork PRs never receive them, but a
private fork is still the safer home for a session secret. Without the secret, Actions joins
run anonymous and are expected to end `bot_blocked` (exit 3, red run with
evidence). GitHub secrets cap at 48KB; `export-state` reports the size.

## Proxied / TLS-intercepting networks

```bash
export ZOOM_BROWSER_PROXY=http://127.0.0.1:8888   # CONNECT forwarder
export ZOOM_IGNORE_HTTPS_ERRORS=1                  # intercept CA untrusted
```

Unset = stock behaviour. (VM finding: stock Chromium gets
`ERR_TUNNEL_CONNECTION_FAILED` against an authenticated egress proxy, then
`ERR_CERT_AUTHORITY_INVALID` through a forwarder.)

## Config

See `meetings.example.yaml`. `defaults` (display_name, duration_min,
join_lead/grace) merge under each meeting. `start` is daily `HH:MM` or
one-off `YYYY-MM-DD HH:MM` in the configured IANA timezone. Meeting
IDs/passcodes live only in `meetings.yaml` (gitignored) or CI secrets.

## Tests

```bash
python3 tests/test_zoom_agent.py     # offline unit tests
zoom-agent preflight 1234567890      # live: invalid, exit 2
zoom-agent test                      # live: signed-in test meeting
```
