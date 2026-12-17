# AGENTS.md — zoom-agent

AI-agent-native Zoom web-client CLI. Single file `zoom_agent.py`, pointer
JSON on stdout, exit 0/1/2/3 (ok/error/not-due-invalid/bot_blocked-auth).

## Invariants (live-verified 2026-12-18 unless noted)

- **Anonymous joins are bot-blocked by Zoom.** Classify `bot_blocked`
  before generic `auth` (the wall also says "sign in to join"). Never add
  stealth, fingerprint spoofing, or retry loops around it. The legitimate
  route is a persistent signed-in profile (`login` command, human signs in).
- **Always normalize to `app.zoom.us/wc/join/<id>?pwd=...`** — the
  `zoom.us/j` interstitial "Join from browser" button can silently no-op.
- **Passcodes never print.** `info` emits `pwd_present` only; logs redact
  `pwd=`; meeting data only in gitignored `meetings.yaml` / CI secrets.
- **Mute + camera-off by default**, enforced in-meeting (preview resets).
  Handle both toolbars: fake-media (`mute my microphone` /
  `stop my video`) and no-device (`audio`/`Video` aria-checked=false).
  Dialogs: continue-without-mic/camera, skip camera test — never enable
  mic/camera, record, or chat unless the command is `chat`.
- **Join button JS-click first** — Playwright click races its enabled
  transition. Two form variants: SPA `#input-for-name` +
  `.preview-join-button`, legacy `#inputname` + `#unlogin-join-form .submit`.
- **Preflight is HTTPS-only**: `wpk=` = exists, `Error - Zoom`/`(3,001)` =
  invalid (check invalid first; wpk issues even for invalid with pwd).
- **Cron line is flock-guarded**, marker `# zoom-agent attend (managed)`,
  install is idempotent, remove preserves other crontab lines.
- Proxied networks: `ZOOM_BROWSER_PROXY` + `ZOOM_IGNORE_HTTPS_ERRORS=1`.

## Verify

`python3 tests/test_zoom_agent.py` (offline), `zoom-agent doctor`,
`zoom-agent preflight <id>`, `zoom-agent test` (signed-in profile).
Never edit selectors without a live test-meeting check. See `MAP.md`.
