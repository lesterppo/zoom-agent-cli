# Zoom website map — browser-automation verified 2026-12-18

Method: signed-in cloud-browser mapping (Workplace Basic account, us05web
shard; session from the account owner's own takeover sign-in),
read-only — no settings changed, schedule form opened and cancelled, no
real meeting joined/recorded, no chat/invites. Plus VM Playwright legs
(anonymous) and the signed-in test-meeting join earlier the same morning.
UI language observed: Simplified Chinese (labels below in English; zh
variants handled in code). No bot wall/CAPTCHA on account pages; skeleton
loading is slow (seconds) on home/menus/meetings/settings.

## Surfaces

| Surface | URL pattern | Actions / fields |
|---|---|---|
| Sign-in | `zoom.us/signin` | email/Zoom Mail/phone + Next; SSO, Apple, Google, Facebook, Microsoft |
| Public home | `zoom.us` → `www.zoom.com/` | marketing; Sign In in header — sign-in state lives on the shard |
| Signed-in home | `us05web.zoom.us/myhome` 主页 | Top: Products/Solutions/Resources/Pricing; Schedule→`/meeting/schedule`, Join→`zoom.us/join`, Host menu (Video Off/On, Screen Share Only), Web App menu (Home/Chat/Phone/Meetings/Hub/Canvas/Contacts/Whiteboards), account menu (Profile/Settings/Plans & Billing/Help/Add Account/Sign Out/Download). Cards: Host (PMI link), Join, Schedule, booking links, Meetings card. Left tree nav (no hrefs, unreliable clicks) |
| Meetings | `us05web.zoom.us/meeting#/upcoming` 我的会议 | Tabs: Upcoming, Previous (date range), Attachments, Personal Meeting Room, Templates, Agenda. Empty state on this account — per-meeting row actions unverified |
| Schedule | `us05web.zoom.us/meeting/schedule` 安排会议 | Topic* (prefilled "<name>'s Zoom Meeting"), Start date+time, Duration h/m, Time Zone, Recurring, Meeting ID radio (Generate Automatically/PMI), Passcode checkbox (checked+disabled) + textbox/Edit, Waiting Room, Video Host/Participant On/Off, Calendar (Outlook/Google/Other), Options expander (join before host, mute on entry, auto-record, summary, captions, agenda), Host, Alternative Hosts, Description, Cancel/Save |
| Join form | `zoom.us/join` 加入会议 | Meeting ID or Personal Link Name, "Always join from browser" checkbox, Join (disabled until input), H.323/SIP link. No passcode field here |
| Interstitial | `us05web.zoom.us/j/<id>?pwd=...#success` | Join from Zoom Workplace app / Join from browser 通过浏览器加入， download link, "meeting didn't open?" dialog. **Join-from-browser can silently no-op** (soft bot block) |
| Web-client join | `app.zoom.us/wc/join/<id>?pwd=...` → `app.zoom.us/wc/<id>/join` | Preview: Meeting Passcode, Your Name (prefilled when signed in), `#input-for-name`/`#inputname`, Mute, Stop Video, `.preview-join-button`/legacy submit, mic/camera permission dialog with "continue without microphone and camera". **Direct route proven signed-in** |
| In-meeting | `app.zoom.us/wc/<id>/join` | Leave/離開/离开， mute/unmute my microphone, stop/start my video, no-device `audio`/`Video` aria-checked=false, participants 参会者， chat 聊天， share, reactions; camera-test skip, speaker-test close |
| Test meeting | `zoom.us/test` 加入测试会议 | Join → interstitial with fresh test id/pwd. Anonymous: hard bot refusal. Signed-in direct wc/join: PASS |
| Profile | `us05web.zoom.us/profile` | Personal, Meeting (PMI/host key labels only), Account, Sign-In, Where You're Signed In, Other |
| Settings | `us05web.zoom.us/profile/setting#tab-<name>` | Search Settings; tabs Zoom AI, General, Meeting, Recording, Mail & Calendar, Scheduler, Audio Conferencing, Zoom Apps, Whiteboard, My Notes, Canvas, Paper, Sheets, Slides, Tasks, Hub, Clips. Meeting subsections: General, Security, Schedule Meeting, In Meeting (Basic/Advanced), Email Notification, Other |
| Left nav | myhome tree | Home, My Products, AI, Meetings, Recordings, Summaries, Hub, Whiteboards, Notes, Clips, Canvas, Docs, Sheets, Slides, Tasks, Scheduler, My Account, Admin, Support — treeitems, no href, often no in-tab navigation; do not automate via sidebar |

## Automation rules derived

1. Anonymous join = `bot_blocked`. Signed-in persistent profile + direct
   `wc/join` = the working route. Never stealth/retry around the wall.
2. Normalize every invite to `app.zoom.us/wc/join/<id>`; skip interstitial.
3. DOM/screenshots expose PMI, passcodes, pwd links — mask in logs; CLI
   never prints passcodes.
4. Wait for skeleton loading; menus/dialogs sometimes ignore clicks —
   verify state after every action, prefer direct URLs over nav clicks.
5. Schedule/settings are map-only until explicitly ordered; never
   auto-submit a schedule form or change a setting.
