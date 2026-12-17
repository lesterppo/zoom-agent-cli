---
name: zoom-agent
description: Join/attend Zoom meetings, check meeting existence, list participants, send meeting chat, and cron-schedule attendance via the zoom-agent CLI. Use when the user asks to join a Zoom meeting, attend on schedule, or check a Zoom link.
---

# zoom-agent

Pointer-JSON CLI; parse the single stdout line, follow `f` for full payloads.

```bash
zoom-agent doctor                                   # env/profile/egress
zoom-agent preflight <url|id>                       # exists? no browser
zoom-agent info <url|id>                            # parse; pwd never printed
zoom-agent login                                    # human signs in once
zoom-agent whoami
zoom-agent join <url|id> --duration 60              # muted, camera off, leaves
zoom-agent participants <url|id>
zoom-agent chat <url|id> "message"
zoom-agent test                                     # Zoom test meeting
zoom-agent attend --config meetings.yaml --validate
zoom-agent cron install --config meetings.yaml       # join due meetings
```

Rules: exit 3 `bot_blocked` means Zoom refused the automated join — report
it, do not retry with stealth; suggest `login` (signed-in profile) or manual
attendance. Never print passcodes. Join only meetings the user named or
configured. Headless box: prefix browser commands with `xvfb-run -a`.
