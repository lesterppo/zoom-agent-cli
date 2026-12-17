#!/usr/bin/env python3
"""
zoom-agent — AI-agent-native, token-efficient CLI for Zoom's web client.

Successor to lesterppo/zoom-cli + lesterppo/zoom-meeting-bot, incorporating
live findings from 2026-12-18 VM + signed-in browser tests:

  * Anonymous automated joins are refused by Zoom ("Automated bots aren't
    allowed to join this meeting") — classified as `bot_blocked`, never
    retried with stealth/fingerprint tricks.
  * Signed-in joins work via the direct web-client route
    app.zoom.us/wc/join/<id> (the zoom.us/j interstitial "Join from browser"
    button can be a silent no-op). Use a persistent profile: `zoom-agent
    login` once on a machine you can sign in on, then join/attend reuse it.
  * Proxied / TLS-intercepting networks need ZOOM_BROWSER_PROXY +
    ZOOM_IGNORE_HTTPS_ERRORS=1 (unset = stock behaviour).

Commands:
  zoom-agent map [--full]                 website surface map (pointer JSON)
  zoom-agent doctor                       env/egress/profile checks
  zoom-agent info <url|id>                parse invite (passcode never printed)
  zoom-agent preflight <url|id>           HTTPS existence check, no browser
  zoom-agent login [--profile-dir D]      headed sign-in into persistent profile
  zoom-agent whoami [--profile-dir D]     signed-in display name, if any
  zoom-agent join <url|id> [--name N] [--duration M] [--stay-min M]
                          [--profile-dir D] [--dry-run]
  zoom-agent chat <url|id> "msg" [--to X] [--profile-dir D]
  zoom-agent participants <url|id> [--profile-dir D]
  zoom-agent test [--profile-dir D]       Zoom live test meeting self-test
  zoom-agent attend --config meetings.yaml [--meeting NAME] [--validate|--dry-run]
  zoom-agent cron print|install|list|remove [--config F] [--every 5]
                          [--crontab-file F] [--profile-dir D]

Output: one line of pointer JSON on stdout ({ok, r, id, f, ...}); verbose
logs on stderr only with ZOOM_DEBUG=1. Full payloads/screenshots on disk in
~/.zoom-agent/out/ (ZOOM_AGENT_OUT overrides).
Exit codes: 0 ok · 1 error · 2 not-due/invalid · 3 bot_blocked/auth.

Env:
  ZOOM_BROWSER_PROXY        e.g. http://127.0.0.1:8888 (CONNECT forwarder)
  ZOOM_IGNORE_HTTPS_ERRORS  1 = tolerate TLS-intercepting proxy CA
  ZOOM_PROFILE_DIR          default persistent profile dir
  ZOOM_AGENT_OUT            output dir (default ~/.zoom-agent/out)
  ZOOM_DEBUG                1 = verbose stderr logs
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:  # pragma: no cover
    sync_playwright = None
    PWTimeout = Exception

VERSION = "1.0.0"
OUT_DIR = os.environ.get("ZOOM_AGENT_OUT", os.path.expanduser("~/.zoom-agent/out"))
DEFAULT_PROFILE = os.environ.get(
    "ZOOM_PROFILE_DIR", os.path.expanduser("~/.zoom-agent/profile"))
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
DEBUG = os.environ.get("ZOOM_DEBUG") == "1"

LAUNCH_ARGS = [
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-dev-shm-usage",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--no-sandbox",
]

# Website surface map. Seeded from zoom-cli/zoom-meeting-bot reverse
# engineering (2026-08) + 2026-12-18 signed-in browser mapping; see MAP.md.
SITE_MAP = [
    {"surface": "signin", "url": "https://zoom.us/signin",
     "actions": ["email/phone + Next", "SSO", "Apple", "Google", "Facebook", "Microsoft"],
     "note": "human signs in (login command); no saved login assumed"},
    {"surface": "home", "url": "https://us05web.zoom.us/myhome",
     "actions": ["Schedule -> /meeting/schedule", "Join -> zoom.us/join",
                 "Host menu: Video Off/Video On/Screen Share Only",
                 "Web App menu: Home/Chat/Phone/Meetings/Hub/Canvas/Contacts/Whiteboards",
                 "account menu: Profile/Settings/Plans & Billing/Help/Sign Out"],
     "note": "shard host varies by account (us05web verified 2026-12-18); "
             "public zoom.us redirects to zoom.com, sign-in lives on shard"},
    {"surface": "meetings", "url": "https://us05web.zoom.us/meeting#/upcoming",
     "actions": ["Upcoming #/upcoming", "Previous #/previous", "Attachments",
                 "Personal Meeting Room", "Templates", "Agenda",
                 "Schedule a Meeting button"],
     "note": "empty-state account: per-meeting row actions unverified"},
    {"surface": "schedule", "url": "https://us05web.zoom.us/meeting/schedule",
     "actions": ["Topic*", "Start date+time", "Duration h/m", "Time Zone",
                 "Recurring", "Meeting ID: Generate Automatically/PMI",
                 "Passcode (checked, disabled)", "Waiting Room",
                 "Video Host/Participant On/Off", "Calendar Outlook/Google/Other",
                 "Options: join before host/mute on entry/auto-record/summary",
                 "Host", "Alternative Hosts", "Description", "Cancel/Save"],
     "note": "mapped read-only, cancelled; never auto-submit without order"},
    {"surface": "join-form", "url": "https://zoom.us/join",
     "actions": ["Meeting ID or Personal Link Name",
                 "Always join from browser checkbox", "Join (disabled until input)"],
     "note": "no passcode field at this step"},
    {"surface": "interstitial", "url": "https://us05web.zoom.us/j/<id>?pwd=...#success",
     "actions": ["Join from Zoom Workplace app", "Join from browser"],
     "note": "Join-from-browser can silently no-op; prefer wc/join"},
    {"surface": "web-client-join", "url": "https://app.zoom.us/wc/join/<id>?pwd=...",
     "actions": ["Meeting Passcode textbox", "Your Name (prefilled signed-in)",
                 "#input-for-name | #inputname", "Mute", "Stop Video",
                 ".preview-join-button | #unlogin-join-form .submit",
                 "continue without microphone and camera"],
     "note": "redirects to app.zoom.us/wc/<id>/join; signed-in join proven"},
    {"surface": "in-meeting", "url": "https://app.zoom.us/wc/<id>/join",
     "actions": ["Leave/離開/离开", "mute my microphone", "stop my video",
                 "audio/Video checked=false (no-device)", "participants/参会者",
                 "chat/聊天", "share", "reactions"]},
    {"surface": "test-meeting", "url": "https://zoom.us/test",
     "actions": ["Join -> interstitial", "Join from browser"],
     "note": "fresh test id/pwd per visit; anonymous bot-blocked"},
    {"surface": "profile", "url": "https://us05web.zoom.us/profile",
     "actions": ["Personal", "Meeting", "Account", "Sign-In",
                 "Where You're Signed In", "Other"],
     "note": "never report PMI/host key/passcodes/email"},
    {"surface": "settings", "url": "https://us05web.zoom.us/profile/setting#tab-<name>",
     "actions": ["Zoom AI", "General", "Meeting", "Recording",
                 "Mail & Calendar", "Scheduler", "Audio Conferencing",
                 "Zoom Apps", "Whiteboard", "Canvas", "Hub", "Clips"],
     "note": "read-only mapping; hash tabs; skeleton loading is slow"},
    {"surface": "left-nav", "url": "https://us05web.zoom.us/myhome (tree)",
     "actions": ["Home", "My Products", "AI", "Meetings", "Recordings",
                 "Summaries", "Hub", "Whiteboards", "Notes", "Clips",
                 "Canvas", "Docs", "Sheets", "Slides", "Tasks", "Scheduler"],
     "note": "treeitems expose no href and often do not navigate in-tab; "
             "do not automate via sidebar clicks"},
]


def log(*a):
    if DEBUG:
        print(*a, file=sys.stderr)


def out(ok: bool, r: str, **kw) -> dict:
    d = {"ok": ok, "r": r}
    d.update({k: v for k, v in kw.items() if v is not None})
    return d


def emit(d: dict) -> dict:
    print(json.dumps(d, ensure_ascii=False, default=str))
    return d


def save_payload(name: str, data) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{name}_{int(time.time())}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, default=str, indent=1)
    return path


# ---- URL parsing ----------------------------------------------------------

def parse_target(s: str) -> dict:
    """Extract meeting_id + passcode from an invite URL or bare id."""
    s = (s or "").strip()
    if re.match(r"^\d{6,12}$", s):
        return {"meeting_id": s, "passcode": "", "url": f"https://zoom.us/j/{s}"}
    m = re.search(r"/(?:j|wc/join)/(\d+)", s)
    if not m:
        raise ValueError(f"not a Zoom meeting URL or id: {s!r}")
    pm = re.search(r"[?&]pwd=([A-Za-z0-9._\-]+)", s)
    return {"meeting_id": m.group(1),
            "passcode": pm.group(1) if pm else "", "url": s}


def join_url(t: dict) -> str:
    """Direct web-client join URL (skips the app-handoff interstitial)."""
    base = f"https://app.zoom.us/wc/join/{t['meeting_id']}"
    return f"{base}?pwd={t['passcode']}" if t.get("passcode") else base


# ---- HTTPS preflight (no browser) -----------------------------------------

def preflight_once(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "text/html,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            final = resp.geturl()
            html = resp.read(200_000).decode("utf-8", errors="ignore")
    except Exception as e:
        log(f"preflight net err: {e}")
        return "error"
    tm = re.search(r"<title>([^<]*)</title>", html, re.I)
    title = tm.group(1).strip().lower() if tm else ""
    # invalid markers FIRST — Zoom issues wpk even for invalid meetings
    if "error - zoom" in title or "(3,001)" in html.lower():
        return "invalid"
    if "wpk=" in final or "wpk=" in url:
        return "ok"
    return "error"


def cmd_preflight(t: dict) -> tuple[dict, int]:
    url = join_url(t)
    states = []
    for _ in range(3):
        s = preflight_once(url)
        states.append(s)
        if s in ("ok", "invalid"):
            break
        time.sleep(1)
    state = "error"
    from collections import Counter
    for s, _n in Counter(states).most_common():
        if s != "error":
            state = s
            break
    code = 0 if state == "ok" else (2 if state == "invalid" else 1)
    return out(state == "ok", state, id=t["meeting_id"],
               url=url.split("?")[0]), code


# ---- state classification (pure text core is unit-testable) ---------------

def classify_text(body: str) -> str:
    """in_meeting handled by DOM; here: invalid|ended|bot_blocked|auth|waiting|other"""
    low = (body or "").lower().replace("’", "'")
    if "meeting link is invalid" in low or "(3,001)" in low:
        return "invalid"
    if "meeting has ended" in low or "has ended" in low:
        return "ended"
    # bot wall also says "sign in to join" — must precede generic auth
    if "automated bots aren't allowed" in low or \
       "automated bots are not allowed" in low:
        return "bot_blocked"
    if "sign in to continue" in low or "sign in to join" in low or \
       "you must sign in" in low:
        return "auth"
    if "wait for the host" in low or "waiting for the host" in low or \
       "waiting room" in low or "host will let you in" in low or \
       "please wait" in low:
        return "waiting"
    return "other"


def _visible_texts(page) -> str:
    try:
        return page.evaluate(
            "() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        return ""


def state_of(page) -> str:
    try:
        loc = page.locator(
            "button[aria-label='Leave'], button[aria-label='離開'], "
            "button[aria-label='离开']")
        if loc.count() and loc.first.is_visible():
            return "in_meeting"
    except Exception:
        pass
    try:
        if page.locator("button:has-text('No, Try Another Camera')").count():
            return "in_meeting"
    except Exception:
        pass
    return classify_text(_visible_texts(page))


# ---- browser session --------------------------------------------------------

@contextmanager
def browser_session(headless: bool = False, profile_dir: str | None = None,
                    storage_state: str | None = None):
    """Yield a Playwright page. profile_dir = persistent signed-in profile;
    storage_state = exported Zoom-domain cookies JSON (CI signed-in route)."""
    if sync_playwright is None:
        raise RuntimeError(
            "playwright not installed — pip install -r requirements.txt && "
            "python -m playwright install chromium")
    proxy = os.environ.get("ZOOM_BROWSER_PROXY", "").strip()
    ignore_https = os.environ.get("ZOOM_IGNORE_HTTPS_ERRORS") == "1"
    with sync_playwright() as p:
        if profile_dir:
            os.makedirs(profile_dir, exist_ok=True)
            kw = {"headless": headless, "args": LAUNCH_ARGS,
                  "viewport": {"width": 1280, "height": 900},
                  "ignore_https_errors": ignore_https}
            if proxy:
                kw["proxy"] = {"server": proxy}
            ctx = p.chromium.launch_persistent_context(profile_dir, **kw)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                yield page
            finally:
                ctx.close()
        else:
            kw = {"headless": headless, "args": LAUNCH_ARGS}
            if proxy:
                kw["proxy"] = {"server": proxy}
            browser = p.chromium.launch(**kw)
            ctx = browser.new_context(
                viewport={"width": 1280, "height": 900},
                ignore_https_errors=ignore_https,
                storage_state=storage_state or None)
            page = ctx.new_page()
            try:
                yield page
            finally:
                browser.close()


def _has_name_form(page) -> bool:
    for sel in ("#input-for-name", "#inputname"):
        try:
            if page.locator(sel).count() and \
               page.locator(sel).first.is_visible():
                return True
        except Exception:
            pass
    return False


def _click_text_any(page, texts, timeout=8000) -> bool:
    for t in texts:
        try:
            loc = page.get_by_text(t, exact=True)
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=timeout)
                return True
        except Exception:
            continue
    return False


def _click_any(page, selectors, timeout=5000) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel)
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=timeout)
                return True
        except Exception:
            continue
    return False


def preview_mute_video_off(page) -> tuple[bool, bool]:
    """Click preview Mute / Stop Video. Returns (clicked_mute, clicked_video)."""
    muted = _click_any(page, ["button[aria-label='Mute']",
                              "button[aria-label='靜音']",
                              "button[aria-label='静音']"])
    if muted:
        time.sleep(0.5)
    video = _click_any(page, ["button[aria-label='Stop Video']",
                              "button[aria-label='停止視訊']",
                              "button[aria-label='停止视频']"])
    if video:
        time.sleep(0.5)
    return muted, video


def handle_dialogs(page):
    """Privacy-preserving dialog handling: never enable mic/camera."""
    body = _visible_texts(page)
    # no-device continue (signed-in cloud-browser finding 2026-12-18)
    _click_text_any(page, ["Continue without microphone and camera",
                           "在没有麦克风和摄像头的情况下继续",
                           "在沒有麥克風和攝影機的情況下繼續"], timeout=3000)
    # camera self-view / camera test: skip, never enable video
    _click_text_any(page, ["Skip test", "跳过测试", "跳過測試",
                           "No, Try Another Camera"], timeout=3000)
    if "Do you see yourself?" in body or "你能看到自己嗎？" in body:
        _click_text_any(page, ["Yes", "是"], timeout=3000)
    # audio prompt: join computer audio only if present (stays muted)
    body = _visible_texts(page)
    if any(k in body for k in ("Join with Computer Audio",
                               "Join Audio by Computer",
                               "通過電腦音頻加入", "通过电脑音频加入",
                               "使用电脑音频加入")):
        _click_text_any(page, ["Join with Computer Audio",
                               "Join Audio by Computer",
                               "通過電腦音頻加入", "通过电脑音频加入",
                               "使用电脑音频加入"], timeout=3000)


def _mic_state(page) -> str:
    """muted|unmuted|no_device|unknown (fake-media + no-device toolbars)."""
    try:
        if page.locator("button[aria-label='unmute my microphone']").count():
            return "muted"
        if page.locator("button[aria-label='mute my microphone']").count():
            return "unmuted"
        # no-device toolbar: button[aria-label='audio'][aria-checked='false']
        loc = page.locator("button[aria-label='audio']")
        if loc.count():
            checked = loc.first.get_attribute("aria-checked")
            return "no_device" if checked == "false" else "unknown"
    except Exception:
        pass
    return "unknown"


def _video_state(page) -> str:
    """off|on|no_device|unknown"""
    try:
        if page.locator("button[aria-label='start my video']").count():
            return "off"
        if page.locator("button[aria-label='stop my video']").count():
            return "on"
        loc = page.locator("button[aria-label='Video']")
        if loc.count():
            checked = loc.first.get_attribute("aria-checked")
            return "no_device" if checked == "false" else "unknown"
    except Exception:
        pass
    return "unknown"


def ensure_muted_video_off(page, attempts: int = 3) -> tuple[bool, bool]:
    muted = video_off = False
    time.sleep(2)
    for _ in range(attempts):
        ms = _mic_state(page)
        if ms == "unmuted":
            _click_any(page, ["button[aria-label='mute my microphone']"],
                       timeout=8000)
            time.sleep(1)
        elif ms in ("muted", "no_device"):
            muted = True
        vs = _video_state(page)
        if vs == "on":
            _click_any(page, ["button[aria-label='stop my video']"],
                       timeout=8000)
            time.sleep(1)
        elif vs in ("off", "no_device"):
            video_off = True
        if muted and video_off:
            break
        try:
            page.mouse.move(640, 870)
        except Exception:
            pass
        time.sleep(1)
    return muted, video_off


def leave(page) -> bool:
    try:
        page.mouse.move(640, 860)
        time.sleep(1)
    except Exception:
        pass
    if _click_any(page, ["button[aria-label='Leave']",
                         "button[aria-label='離開']",
                         "button[aria-label='离开']"], timeout=8000):
        time.sleep(2)
        _click_text_any(page, ["Leave Meeting", "離開會議", "离开会议"],
                        timeout=5000)
        time.sleep(2)
        return True
    return False


def screenshot(page, name: str) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{name}_{int(time.time())}.png")
    page.screenshot(path=path)
    return path


class JoinError(RuntimeError):
    def __init__(self, state: str, shot: str | None = None):
        super().__init__(state)
        self.state = state
        self.shot = shot


def open_meeting(page, t: dict, name: str | None) -> str:
    """Navigate + join. Returns final state; raises JoinError on refusal."""
    url = join_url(t)
    try:
        page.goto(url, timeout=60000, wait_until="domcontentloaded")
    except Exception as e:
        log(f"goto warn: {e}")
    time.sleep(4)
    handle_dialogs(page)
    # wait for name form / in-meeting / refusal
    deadline = time.time() + 90
    while time.time() < deadline:
        if _has_name_form(page) or state_of(page) == "in_meeting":
            break
        st = state_of(page)
        if st in ("invalid", "ended", "auth", "bot_blocked"):
            raise JoinError(st, screenshot(page, st))
        body = _visible_texts(page)
        if any(x in body for x in ("Join from browser", "從瀏覽器加入",
                                   "从浏览器加入", "通过浏览器加入")):
            _click_text_any(page, ["Join from browser", "從瀏覽器加入",
                                   "从浏览器加入", "通过浏览器加入"],
                            timeout=5000)
        time.sleep(2)
    if state_of(page) != "in_meeting":
        # passcode prompt
        pwd = t.get("passcode", "")
        if pwd:
            for sel in ("input#input-for-passcode",
                        "input[placeholder*='passcode' i]"):
                try:
                    if page.locator(sel).count() and \
                       page.locator(sel).first.is_visible():
                        page.locator(sel).first.fill(pwd)
                        break
                except Exception:
                    continue
        if _has_name_form(page):
            if name:
                sel = "#input-for-name" if \
                    page.locator("#input-for-name").count() else "#inputname"
                page.locator(sel).first.fill(name)
                time.sleep(1)
            preview_mute_video_off(page)
            # JS click first: Playwright click races the enabled transition
            clicked = False
            for sel in (".preview-join-button",
                        "#unlogin-join-form button.submit",
                        "#unlogin-join-form .submit"):
                try:
                    page.wait_for_selector(sel, state="visible", timeout=15000)
                    page.evaluate(
                        "(s)=>{const b=document.querySelector(s);"
                        "if(b){b.click();return true}return false}", sel)
                    clicked = True
                    break
                except Exception:
                    continue
            if not clicked:
                raise JoinError("no-join-button",
                                screenshot(page, "no_join_button"))
    # wait for outcome
    t0 = time.time()
    st = "other"
    while time.time() - t0 < 150:
        time.sleep(4)
        handle_dialogs(page)
        st = state_of(page)
        log(f"post-join t={int(time.time()-t0)}s state={st}")
        if st in ("in_meeting", "waiting", "invalid", "ended",
                  "auth", "bot_blocked"):
            break
    if st not in ("in_meeting", "waiting"):
        raise JoinError(st, screenshot(page, st))
    handle_dialogs(page)
    return st


# ---- commands ---------------------------------------------------------------

def _join_error_result(e: JoinError, t: dict) -> tuple[dict, int]:
    code = 3 if e.state in ("bot_blocked", "auth") else \
        (2 if e.state in ("invalid", "ended") else 1)
    hint = ("Zoom refused the automated join; sign in via a persistent "
            "profile (login command) or attend manually — not retrying"
            if e.state == "bot_blocked" else None)
    return out(False, e.state, id=t["meeting_id"], f=e.shot, hint=hint), code


def cmd_join(t, name, duration_min, stay_min, headless, profile_dir,
             dry=False, storage_state=None) -> tuple[dict, int]:
    if dry:
        return out(True, "dry-run", id=t["meeting_id"], name=name,
                   url=join_url(t).split("?")[0],
                   duration_min=duration_min, stay_min=stay_min,
                   profile=bool(profile_dir)), 0
    try:
        with browser_session(headless, profile_dir, storage_state) as page:
            st = open_meeting(page, t, name)
            muted, video_off = ensure_muted_video_off(page)
            shot = screenshot(page, "joined")
            emit(out(True, "joined", id=t["meeting_id"], name=name, state=st,
                     muted=muted, video_off=video_off, f=shot))
            end = time.time() + stay_min * 60
            hb = 0
            while time.time() < end:
                time.sleep(min(20, max(1, end - time.time())))
                if state_of(page) == "ended":
                    break
                hb += 1
                if hb % 12 == 0:
                    screenshot(page, f"heartbeat_{hb}")
            left = leave(page)
            shot2 = screenshot(page, "left") if left else None
            return out(True, "left", id=t["meeting_id"], left=left,
                       f=shot2), 0
    except JoinError as e:
        return _join_error_result(e, t)


def cmd_chat(t, msg, name, to, headless, profile_dir, storage_state=None) -> tuple[dict, int]:
    try:
        with browser_session(headless, profile_dir, storage_state) as page:
            open_meeting(page, t, name)
            ensure_muted_video_off(page)
            if not _click_any(page, ["button[aria-label*='chat' i]",
                                     "button[aria-label*='聊天']"],
                              timeout=10000):
                return out(False, "no-chat-button", id=t["meeting_id"]), 1
            time.sleep(2)
            ce = page.locator(
                "[contenteditable='true'], "
                ".chat-rtf-box__chat-textarea-wrapper div[contenteditable]"
            ).first
            ce.wait_for(state="visible", timeout=10000)
            ce.click()
            ce.fill(msg)
            time.sleep(0.5)
            if to:
                try:
                    page.locator(".chat-receiver-list__receiver") \
                        .first.click(timeout=3000)
                    time.sleep(1)
                    _click_text_any(page, [to])
                    time.sleep(1)
                except Exception:
                    pass
            if not _click_any(page, ["button[aria-label='send']",
                                     ".chat-rtf-box__send"], timeout=5000):
                page.keyboard.press("Enter")
            time.sleep(2)
            leave(page)
            return out(True, "sent", id=t["meeting_id"], msg=msg[:60],
                       to=to or "Everyone"), 0
    except JoinError as e:
        return _join_error_result(e, t)


def cmd_participants(t, name, headless, profile_dir, storage_state=None) -> tuple[dict, int]:
    try:
        with browser_session(headless, profile_dir, storage_state) as page:
            open_meeting(page, t, name)
            ensure_muted_video_off(page)
            if not _click_any(page, ["button[aria-label*='participants' i]",
                                     "button[aria-label*='参会者']"],
                              timeout=10000):
                return out(False, "no-participants-button",
                           id=t["meeting_id"]), 1
            time.sleep(3)
            names = page.evaluate("""() => {
              const out = [];
              document.querySelectorAll(
                '.show-participants [class*="participant"] [class*="name"],'
                + '.show-participants [class*="participant-item"],'
                + '.participants-list [class*="name"]'
              ).forEach(el => {
                const r = el.getBoundingClientRect();
                const t = (el.innerText || '').trim();
                if (r.width > 0 && r.height > 0 && t && t.length < 60)
                  out.push(t);
              });
              return [...new Set(out)];
            }""")
            leave(page)
            f = save_payload("participants",
                             {"id": t["meeting_id"], "participants": names})
            return out(True, "participants", id=t["meeting_id"],
                       n=len(names), participants=names[:20], f=f), 0
    except JoinError as e:
        return _join_error_result(e, t)


def fresh_test_target(headless, profile_dir, storage_state=None) -> dict | None:
    with browser_session(headless, profile_dir, storage_state) as page:
        for _attempt in range(4):
            try:
                page.goto("https://zoom.us/test", timeout=45000,
                          wait_until="domcontentloaded")
            except Exception:
                continue
            time.sleep(5)
            _click_any(page, ["a.submit.join.user"], timeout=5000)
            time.sleep(3)
            _click_text_any(page, ["Join from browser", "從瀏覽器加入",
                                   "从浏览器加入", "通过浏览器加入"],
                            timeout=5000)
            time.sleep(6)
            m = re.search(r"zoom\.us/j/(\d+)\?pwd=([A-Za-z0-9._\-]+)",
                          page.url)
            if m:
                return {"meeting_id": m.group(1), "passcode": m.group(2),
                        "url": page.url}
    return None


def cmd_test(headless, profile_dir, stay_min=0, storage_state=None) -> tuple[dict, int]:
    t = fresh_test_target(headless, profile_dir, storage_state)
    if not t:
        return out(False, "no-test-meeting"), 1
    res, code = cmd_join(t, None if (profile_dir or storage_state) else "zoom-agent test",
                         1, stay_min, headless, profile_dir,
                         storage_state=storage_state)
    if res.get("ok"):
        res["r"] = "test-ok"
    return res, code


def cmd_login(profile_dir, timeout_s=600) -> tuple[dict, int]:
    """Headed persistent profile; human signs in, we only watch for success."""
    with browser_session(False, profile_dir) as page:
        page.goto("https://zoom.us/signin", timeout=60000,
                  wait_until="domcontentloaded")
        print("Sign in to Zoom in the opened browser window; "
              "waiting for signed-in home page…", file=sys.stderr)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            time.sleep(3)
            if re.search(r"zoom\.us/(myhome|profile|meeting)", page.url) \
               and "signin" not in page.url:
                return out(True, "signed-in", profile=profile_dir,
                           url=page.url.split("?")[0]), 0
        return out(False, "login-timeout", profile=profile_dir), 1


def cmd_whoami(profile_dir, headless=True, storage_state=None) -> tuple[dict, int]:
    if not storage_state and not os.path.isdir(profile_dir):
        return out(False, "no-profile", profile=profile_dir), 1
    with browser_session(headless, profile_dir if not storage_state else None,
                         storage_state) as page:
        try:
            page.goto("https://zoom.us/profile", timeout=45000,
                      wait_until="domcontentloaded")
        except Exception:
            pass
        time.sleep(4)
        if "signin" in page.url:
            return out(False, "signed-out", profile=profile_dir), 3
        body = _visible_texts(page)
        # display name heuristic: first short line that is not nav chrome
        name = None
        for line in body.splitlines():
            s = line.strip()
            if 2 <= len(s) <= 40 and "@" not in s and \
               s.lower() not in ("profile", "settings", "meetings",
                                 "home", "zoom", "my profile"):
                name = s
                break
        return out(True, "signed-in", profile=profile_dir, name=name,
                   url=page.url.split("?")[0]), 0



def filter_storage_state(state: dict) -> dict:
    """Keep only Zoom-domain cookies/origins — never export a Google/SSO
    session that happens to share the profile."""
    def zoom_domain(d: str) -> bool:
        d = (d or "").lstrip(".").lower()
        return d == "zoom.us" or d.endswith(".zoom.us") or \
            d == "zoom.com" or d.endswith(".zoom.com")
    cookies = [c for c in state.get("cookies", [])
               if zoom_domain(c.get("domain", ""))]
    origins = [o for o in state.get("origins", [])
               if zoom_domain(re.sub(r"^https?://", "", o.get("origin", ""))
                              .split("/")[0].split(":")[0])]
    return {"cookies": cookies, "origins": origins}


def cmd_export_state(profile_dir, out_path) -> tuple[dict, int]:
    """Export Zoom-only storage state from a signed-in profile for CI.
    The output file is a credential: mode 600, never commit or share it;
    load it into a GitHub Actions secret yourself."""
    if not os.path.isdir(profile_dir):
        return out(False, "no-profile", profile=profile_dir), 1
    if sync_playwright is None:
        return out(False, "error", error="playwright not installed"), 1
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            profile_dir, headless=True, args=LAUNCH_ARGS)
        try:
            state = filter_storage_state(ctx.storage_state())
        finally:
            ctx.close()
    if not state["cookies"]:
        return out(False, "no-zoom-cookies", profile=profile_dir,
                   hint="sign in first: zoom-agent login"), 1
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.chmod(out_path, 0o600)
    size = os.path.getsize(out_path)
    return out(True, "exported", f=out_path, cookies=len(state["cookies"]),
               bytes=size, b64_bytes=(size * 4 + 2) // 3,
               warn="credential file: set as GitHub secret yourself, "
                    "never commit/share; GitHub secret limit is 48KB"), 0


def cmd_doctor(profile_dir) -> tuple[dict, int]:
    checks = {}
    checks["python"] = sys.version.split()[0]
    checks["playwright"] = sync_playwright is not None
    checks["xvfb_run"] = bool(shutil.which("xvfb-run"))
    checks["crontab"] = bool(shutil.which("crontab"))
    checks["flock"] = bool(shutil.which("flock"))
    checks["proxy_env"] = bool(os.environ.get("ZOOM_BROWSER_PROXY"))
    checks["profile_exists"] = os.path.isdir(profile_dir)
    t0 = time.time()
    try:
        req = urllib.request.Request("https://app.zoom.us/",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            checks["zoom_https"] = resp.status
    except Exception as e:
        checks["zoom_https"] = f"error: {e}"
    checks["zoom_https_s"] = round(time.time() - t0, 2)
    ok = checks["playwright"] and isinstance(checks["zoom_https"], int)
    return out(ok, "doctor", version=VERSION, checks=checks), (0 if ok else 1)


# ---- config / attend ---------------------------------------------------------

def load_config(path: str) -> dict:
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("timezone", "Asia/Hong_Kong")
    cfg.setdefault("defaults", {})
    cfg.setdefault("meetings", [])
    return cfg


def next_start(m: dict, tz, now: datetime) -> datetime:
    s = str(m.get("start", "")).strip()
    if not s:
        return now
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    hh, mm = s.split(":")
    c = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    if c < now - timedelta(minutes=30):
        c += timedelta(days=1)
    return c


def plan_meeting(m: dict, tz, now) -> dict:
    start = next_start(m, tz, now)
    dur = int(m.get("duration_min") or 60)
    return {"name": m.get("name", "meeting"), "start": str(start),
            "end": str(start + timedelta(minutes=min(dur, 340) + 3)),
            "duration_min": dur,
            "display_name": m.get("display_name") or m.get("name")}


def select_due(cfg: dict, meeting_name: str, now: datetime):
    tz = ZoneInfo(cfg.get("timezone", "Asia/Hong_Kong"))
    defs = cfg.get("defaults", {})
    meetings = cfg.get("meetings", [])
    if meeting_name:
        m = next((x for x in meetings if x.get("name") == meeting_name), None)
        return ({**defs, **m} if m else None), tz
    for m in meetings:
        start = next_start(m, tz, now)
        lead = int(m.get("join_lead_min", defs.get("join_lead_min", 4)))
        grace = int(m.get("join_grace_min", defs.get("join_grace_min", 2)))
        now_min = now.replace(second=0, microsecond=0)
        if start - timedelta(minutes=lead) <= now_min <= \
           start + timedelta(minutes=grace):
            return {**defs, **m}, tz
    return None, tz


def cmd_attend(cfg_path, meeting_name, dry, validate, headless,
               profile_dir, storage_state=None) -> tuple[dict, int]:
    if not os.path.exists(cfg_path):
        return out(False, "config-not-found", config=cfg_path), 1
    cfg = load_config(cfg_path)
    tz = ZoneInfo(cfg.get("timezone", "Asia/Hong_Kong"))
    now = datetime.now(tz)
    defs = cfg.get("defaults", {})
    if validate and not meeting_name:
        plans = []
        for m in cfg.get("meetings", []):
            mm = {**defs, **m}
            parse_target(mm.get("zoom_url") or str(mm.get("meeting_id", "")))
            plans.append(plan_meeting(mm, tz, now))
        f = save_payload("validate", plans)
        return out(True, "valid", n=len(plans), plans=plans, f=f), 0
    chosen, _tz = select_due(cfg, meeting_name, now)
    if chosen is None:
        if meeting_name:
            return out(False, "meeting-not-found", name=meeting_name), 1
        return out(True, "no-meeting-due"), 2
    t = parse_target(chosen.get("zoom_url") or str(chosen.get("meeting_id", "")))
    t["passcode"] = t["passcode"] or str(chosen.get("passcode", ""))
    name = str(chosen.get("display_name") or chosen.get("name") or "Attendee")
    dur = int(chosen.get("duration_min") or 60)
    prof = profile_dir or chosen.get("profile_dir") or \
        (DEFAULT_PROFILE if os.path.isdir(DEFAULT_PROFILE) else None)
    return cmd_join(t, name, dur, min(dur, 340) + 3, headless, prof,
                    dry=dry or validate, storage_state=storage_state)


# ---- cron ---------------------------------------------------------------------

CRON_MARKER = "# zoom-agent attend (managed)"


def cron_line(cfg_path: str, every: int, profile_dir: str | None,
              python: str | None = None) -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    py = python or sys.executable or "python3"
    cfg_abs = os.path.abspath(cfg_path)
    prof = f" --profile-dir {os.path.abspath(profile_dir)}" if profile_dir else ""
    log_path = os.path.join(OUT_DIR, "cron.log")
    cmd = (f"cd {here} && flock -n /tmp/zoom-agent-attend.lock "
           f"xvfb-run -a {py} {os.path.join(here, 'zoom_agent.py')} attend "
           f"--config {cfg_abs}{prof} >> {log_path} 2>&1")
    return f"*/{every} * * * * {cmd} {CRON_MARKER}"


def _read_crontab(crontab_file: str | None) -> str:
    if crontab_file:
        return open(crontab_file).read() if os.path.exists(crontab_file) else ""
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def _write_crontab(content: str, crontab_file: str | None):
    if crontab_file:
        with open(crontab_file, "w", encoding="utf-8") as f:
            f.write(content)
        return
    if not shutil.which("crontab"):
        raise RuntimeError("no crontab command on this machine — "
                           "use cron print and install on a Linux host, "
                           "or the GitHub Actions workflow template")
    r = subprocess.run(["crontab", "-"], input=content, text=True,
                       capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"crontab install failed: {r.stderr.strip()}")


def cmd_cron(action, cfg_path, every, crontab_file,
             profile_dir) -> tuple[dict, int]:
    line = cron_line(cfg_path, every, profile_dir)
    if action == "print":
        return out(True, "cron-line", line=line), 0
    current = _read_crontab(crontab_file)
    kept = [ln for ln in current.splitlines() if CRON_MARKER not in ln]
    if action == "list":
        found = [ln for ln in current.splitlines() if CRON_MARKER in ln]
        return out(True, "cron-list", n=len(found), lines=found), 0
    if action == "install":
        os.makedirs(OUT_DIR, exist_ok=True)
        _write_crontab("\n".join(kept + [line]) + "\n", crontab_file)
        return out(True, "cron-installed", line=line,
                   target=crontab_file or "user crontab"), 0
    if action == "remove":
        _write_crontab("\n".join(kept) + ("\n" if kept else ""), crontab_file)
        return out(True, "cron-removed",
                   target=crontab_file or "user crontab"), 0
    return out(False, "bad-cron-action"), 1


# ---- main ---------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        prog="zoom-agent",
        description="AI-agent-native Zoom web-client CLI (pointer JSON out)")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, profile=True):
        p.add_argument("--headless", action="store_true")
        if profile:
            p.add_argument("--profile-dir", default=None,
                           help="persistent signed-in profile dir "
                                "(default: $ZOOM_PROFILE_DIR if it exists)")
            p.add_argument("--storage-state",
                           default=os.environ.get("ZOOM_STORAGE_STATE"),
                           help="exported Zoom cookies JSON (CI signed-in)")
        return p

    def prof(args):
        if getattr(args, "profile_dir", None):
            return args.profile_dir
        return DEFAULT_PROFILE if os.path.isdir(DEFAULT_PROFILE) else None

    p = sub.add_parser("map", help="Zoom website surface map")
    p.add_argument("--full", action="store_true")

    p = sub.add_parser("doctor", help="env/egress/profile checks")
    p.add_argument("--profile-dir", default=DEFAULT_PROFILE)

    p = sub.add_parser("info", help="parse invite URL/id")
    p.add_argument("target")

    p = sub.add_parser("preflight", help="HTTPS existence check")
    p.add_argument("target")
    p.add_argument("--passcode", default="")

    p = sub.add_parser("login", help="headed sign-in into persistent profile")
    p.add_argument("--profile-dir", default=DEFAULT_PROFILE)
    p.add_argument("--timeout", type=int, default=600)

    p = sub.add_parser("whoami", help="signed-in display name")
    p.add_argument("--profile-dir", default=DEFAULT_PROFILE)
    p.add_argument("--storage-state",
                   default=os.environ.get("ZOOM_STORAGE_STATE"))
    p.add_argument("--headless", action="store_true", default=True)

    p = sub.add_parser("export-state",
                       help="export Zoom-only cookies JSON for CI secret")
    p.add_argument("--profile-dir", default=DEFAULT_PROFILE)
    p.add_argument("--out", default="zoom-storage-state.json")

    p = common(sub.add_parser("join", help="attend a meeting, stay, leave"))
    p.add_argument("target")
    p.add_argument("--name", default=None)
    p.add_argument("--duration", type=int, default=60)
    p.add_argument("--stay-min", type=int, default=None)
    p.add_argument("--passcode", default="")
    p.add_argument("--dry-run", action="store_true")

    p = common(sub.add_parser("chat", help="join, send chat, leave"))
    p.add_argument("target")
    p.add_argument("message")
    p.add_argument("--name", default=None)
    p.add_argument("--to", default="")
    p.add_argument("--passcode", default="")

    p = common(sub.add_parser("participants", help="join, list, leave"))
    p.add_argument("target")
    p.add_argument("--name", default=None)
    p.add_argument("--passcode", default="")

    p = common(sub.add_parser("test", help="Zoom live test meeting"))
    p.add_argument("--stay-min", type=int, default=0)

    p = common(sub.add_parser("attend", help="join due meeting from config"))
    p.add_argument("--config", default="meetings.yaml")
    p.add_argument("--meeting", default="")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--validate", action="store_true")

    p = sub.add_parser("cron", help="cron job that joins due meetings")
    p.add_argument("action", choices=["print", "install", "list", "remove"])
    p.add_argument("--config", default="meetings.yaml")
    p.add_argument("--every", type=int, default=5,
                   help="minutes between due-checks (default 5)")
    p.add_argument("--crontab-file", default=None,
                   help="operate on this file instead of user crontab")
    p.add_argument("--profile-dir", default=None)

    args = ap.parse_args()
    try:
        if args.cmd == "map":
            if args.full:
                f = save_payload("site-map", SITE_MAP)
                emit(out(True, "map", n=len(SITE_MAP),
                         surfaces=[s["surface"] for s in SITE_MAP], f=f))
            else:
                emit(out(True, "map", n=len(SITE_MAP), map=SITE_MAP))
            return 0
        if args.cmd == "doctor":
            res, code = cmd_doctor(args.profile_dir)
            emit(res)
            return code
        if args.cmd == "info":
            t = parse_target(args.target)
            emit(out(True, "info", id=t["meeting_id"],
                     pwd_present=bool(t["passcode"]),
                     join=join_url(t).split("?")[0]))
            return 0
        if args.cmd == "preflight":
            t = parse_target(args.target)
            if args.passcode:
                t["passcode"] = args.passcode
            res, code = cmd_preflight(t)
            emit(res)
            return code
        if args.cmd == "login":
            res, code = cmd_login(args.profile_dir, args.timeout)
            emit(res)
            return code
        if args.cmd == "whoami":
            res, code = cmd_whoami(args.profile_dir, args.headless,
                                   args.storage_state)
            emit(res)
            return code
        if args.cmd == "export-state":
            res, code = cmd_export_state(args.profile_dir, args.out)
            emit(res)
            return code
        if args.cmd == "join":
            t = parse_target(args.target)
            if args.passcode:
                t["passcode"] = args.passcode
            stay = args.stay_min if args.stay_min is not None else \
                min(args.duration, 340) + 3
            name = args.name or (None if (prof(args) or args.storage_state) else "Attendee")
            res, code = cmd_join(t, name, args.duration, stay,
                                 args.headless, prof(args), dry=args.dry_run,
                                 storage_state=args.storage_state)
            emit(res)
            return code
        if args.cmd == "chat":
            t = parse_target(args.target)
            if args.passcode:
                t["passcode"] = args.passcode
            name = args.name or (None if (prof(args) or args.storage_state) else "Attendee")
            res, code = cmd_chat(t, args.message, name, args.to,
                                 args.headless, prof(args),
                                 storage_state=args.storage_state)
            emit(res)
            return code
        if args.cmd == "participants":
            t = parse_target(args.target)
            if args.passcode:
                t["passcode"] = args.passcode
            name = args.name or (None if (prof(args) or args.storage_state) else "Attendee")
            res, code = cmd_participants(t, name, args.headless, prof(args),
                                         storage_state=args.storage_state)
            emit(res)
            return code
        if args.cmd == "test":
            res, code = cmd_test(args.headless, prof(args), args.stay_min,
                                 storage_state=args.storage_state)
            emit(res)
            return code
        if args.cmd == "attend":
            res, code = cmd_attend(args.config, args.meeting, args.dry_run,
                                   args.validate, args.headless,
                                   args.profile_dir,
                                   storage_state=args.storage_state)
            emit(res)
            return code
        if args.cmd == "cron":
            res, code = cmd_cron(args.action, args.config, args.every,
                                 args.crontab_file, args.profile_dir)
            emit(res)
            return code
    except ValueError as e:
        emit(out(False, "bad-input", error=str(e)))
        return 1
    except RuntimeError as e:
        emit(out(False, "error", error=str(e)))
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
