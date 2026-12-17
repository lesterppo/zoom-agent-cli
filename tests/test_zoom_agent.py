#!/usr/bin/env python3
"""Offline unit tests for zoom_agent (no network, no browser)."""
import os
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import zoom_agent as z

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} {extra}")


# URL parsing / normalization
t = z.parse_target("https://zoom.us/j/1234567890?pwd=abc.def-1")
check("parse invite", t["meeting_id"] == "1234567890" and t["passcode"] == "abc.def-1")
check("join_url wc", z.join_url(t) ==
      "https://app.zoom.us/wc/join/1234567890?pwd=abc.def-1")
t2 = z.parse_target("98765432101")
check("parse bare id", t2["meeting_id"] == "98765432101" and not t2["passcode"])
check("join_url no pwd", z.join_url(t2) ==
      "https://app.zoom.us/wc/join/98765432101")
try:
    z.parse_target("https://example.com/nope")
    check("parse rejects junk", False)
except ValueError:
    check("parse rejects junk", True)

# state classification (incl. 2026-12-18 bot wall)
cases = {
    "Automated bots aren't allowed to join this meeting. sign in to join": "bot_blocked",
    "Automated bots aren’t allowed to join this meeting": "bot_blocked",
    "Sign in to continue": "auth",
    "Please wait, waiting room": "waiting",
    "meeting link is invalid (3,001)": "invalid",
    "This meeting has ended": "ended",
    "Enter Meeting Info": "other",
}
for body, exp in cases.items():
    check(f"classify {exp}", z.classify_text(body) == exp,
          z.classify_text(body))

# config due selection + defaults merge
tz = ZoneInfo("Asia/Hong_Kong")
now = datetime(2026, 12, 18, 9, 28, tzinfo=tz)
cfg = {"timezone": "Asia/Hong_Kong",
       "defaults": {"display_name": "Default Name", "duration_min": 7,
                    "join_lead_min": 4, "join_grace_min": 2},
       "meetings": [{"name": "Standup",
                     "zoom_url": "https://zoom.us/j/1234567890?pwd=x",
                     "start": "09:30"}]}
chosen, _ = z.select_due(cfg, "", now)
check("due in lead window", chosen is not None and chosen["name"] == "Standup")
check("defaults merged", chosen["display_name"] == "Default Name"
      and chosen["duration_min"] == 7)
chosen2, _ = z.select_due(cfg, "", datetime(2026, 12, 18, 12, 0, tzinfo=tz))
check("not due midday", chosen2 is None)
chosen3, _ = z.select_due(cfg, "Standup", datetime(2026, 12, 18, 12, 0, tzinfo=tz))
check("forced by name", chosen3 is not None)
plan = z.plan_meeting({**cfg["defaults"], **cfg["meetings"][0]}, tz, now)
check("plan duration+3", plan["duration_min"] == 7 and "09:40" in plan["end"])

# cron line + install/list/remove on a temp crontab file
line = z.cron_line("meetings.yaml", 5, None)
check("cron line shape", line.startswith("*/5 * * * *")
      and "zoom_agent.py attend" in line and "flock" in line
      and z.CRON_MARKER in line)
with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "crontab")
    open(f, "w").write("0 9 * * * echo keep-me\n")
    res, code = z.cmd_cron("install", "meetings.yaml", 5, f, None)
    content = open(f).read()
    check("cron install", code == 0 and z.CRON_MARKER in content
          and "keep-me" in content)
    res, code = z.cmd_cron("install", "meetings.yaml", 5, f, None)
    check("cron install idempotent",
          open(f).read().count(z.CRON_MARKER) == 1)
    res, code = z.cmd_cron("list", "meetings.yaml", 5, f, None)
    check("cron list", res["n"] == 1)
    res, code = z.cmd_cron("remove", "meetings.yaml", 5, f, None)
    content = open(f).read()
    check("cron remove keeps others", z.CRON_MARKER not in content
          and "keep-me" in content)

# site map sanity
surfaces = {s["surface"] for s in z.SITE_MAP}
check("map surfaces", {"signin", "home", "meetings", "web-client-join",
                       "in-meeting", "test-meeting"} <= surfaces)


# storage-state domain filter: Zoom only, never Google/SSO cookies
state = {"cookies": [
    {"name": "a", "domain": ".zoom.us"},
    {"name": "b", "domain": "us05web.zoom.us"},
    {"name": "c", "domain": ".google.com"},
    {"name": "d", "domain": "evilzoom.us"},
], "origins": [
    {"origin": "https://app.zoom.us", "localStorage": []},
    {"origin": "https://accounts.google.com", "localStorage": []},
]}
f = z.filter_storage_state(state)
check("filter keeps zoom cookies", [c["name"] for c in f["cookies"]] == ["a", "b"])
check("filter keeps zoom origins", len(f["origins"]) == 1)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
