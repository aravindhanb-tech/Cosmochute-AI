"""Teams groups and people, free/busy, and meeting booking, all under the signed-in user's delegated token.

READ
  teams.chats        your chats and group chats: name, type, every member, member count, the latest post
  teams.members      exact member list + count of a chat (Chat.ReadBasic / ChatMember.Read), a team
                     (TeamMember.Read.All) or a channel (ChannelMember.Read.All)
  people.find        resolve a name: company directory (User.ReadBasic.All) when granted, else the people you share
                     chats and meetings with
  calendar.free_busy busy blocks of you and others (POST /me/calendar/getSchedule) and the open slots you share
WRITE (staged; the user reviews, then approves; idempotent)
  calendar.book_meeting   POST /me/events, optionally as a Teams meeting

A part whose Graph permission is missing is never returned as an empty answer: it is listed in `missing` with the
exact permission, and everything the token can read is still returned.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import urllib.parse
from typing import Any

from backend.aios import untrusted
from backend.aios.m365_tools import Perms, _chat_name, _item, _ms, _name_match, _norm, _ref, _sender, _ts, _utc
from backend.aios.workflows import Ctx, Skipped

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_BUSY = {"busy", "oof", "tentative", "workingElsewhere"}
# Windows time-zone names Graph returns in workingHours -> IANA (Graph uses Windows names; Python needs IANA)
_WIN_TZ = {"UTC": "UTC", "India Standard Time": "Asia/Kolkata", "Pacific Standard Time": "America/Los_Angeles",
           "Mountain Standard Time": "America/Denver", "Central Standard Time": "America/Chicago",
           "Eastern Standard Time": "America/New_York", "GMT Standard Time": "Europe/London",
           "W. Europe Standard Time": "Europe/Berlin", "Central Europe Standard Time": "Europe/Budapest",
           "Romance Standard Time": "Europe/Paris", "AUS Eastern Standard Time": "Australia/Sydney",
           "Singapore Standard Time": "Asia/Singapore", "Tokyo Standard Time": "Asia/Tokyo",
           "China Standard Time": "Asia/Shanghai", "Arabian Standard Time": "Asia/Dubai"}


# ---------------------------------------------------------------- chats and groups

def _all_chats(perms: Perms) -> list[dict[str, Any]]:
    chats = perms.pages("/me/chats?$expand=members,lastMessagePreview&$top=50", "Your Teams chats", max_pages=4)
    if not chats and not perms.missing:
        chats = perms.pages("/me/chats?$expand=members&$top=50", "Your Teams chats", max_pages=4)
    return chats


def _members_of_chat(perms: Perms, ch: dict[str, Any]) -> list[dict[str, str]]:
    raw = ch.get("members")
    if raw is None and perms.need("chat_members", "Chat members"):
        cid = _ms().graph_id(ch.get("id", ""), "chat id")
        raw = perms.pages(f"/chats/{cid}/members", "Chat members", max_pages=3)
    return [{"name": m.get("displayName") or m.get("email") or "Unknown", "email": (m.get("email") or "").lower(),
             "user_id": m.get("userId") or ""} for m in raw or []]


def _chat_view(perms: Perms, ch: dict[str, Any], me: str, scanned: list) -> dict[str, Any]:
    members = _members_of_chat(perms, ch)
    prev = ch.get("lastMessagePreview") or {}
    last = None
    if prev:
        who = (((prev.get("from") or {}).get("user") or {}).get("displayName")) or "Unknown sender"
        u = untrusted.scan(_ms().html_to_text((prev.get("body") or {}).get("content", "")), "teams:chat")
        scanned.append(u)
        last = {"from": who, "when": prev.get("createdDateTime"), "snippet": u.text[:300],
                "you": bool(me) and (((prev.get("from") or {}).get("user") or {}).get("id") == me)}
    return {"ref": _ref(ch.get("id", "")), "chat_id": ch.get("id", ""), "name": _chat_name(ch, me), "topic": ch.get("topic") or "",
            "kind": {"oneOnOne": "1:1", "group": "group", "meeting": "meeting"}.get(ch.get("chatType") or "", "chat"),
            "members": members, "member_count": len(members), "last": last, "web_url": ch.get("webUrl") or ""}


def _match_chat(want: str, c: dict[str, Any]) -> bool:
    return _name_match(want, c["name"], c["topic"], *[m["name"] for m in c["members"]])


def teams_chats(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Your chats and group chats with members, member counts and the latest post; optional name / kind filter and
    the recent posts of the matching chat(s)."""
    perms = Perms.load(ctx.actor_id)
    me = ctx.principal.oid
    scanned: list[untrusted.Untrusted] = []
    chats: list[dict[str, Any]] = []
    if perms.need("chats", "Your Teams chats"):
        chats = [_chat_view(perms, ch, me, scanned) for ch in _all_chats(perms)]
    want, kind = str(args.get("name") or args.get("chat") or "").strip(), str(args.get("kind") or "").lower()
    if kind in ("group", "1:1", "meeting"):
        chats = [c for c in chats if c["kind"] == kind]
    matched = [c for c in chats if _match_chat(want, c)] if want else chats
    awaiting = bool(args.get("awaiting"))
    if awaiting:                                          # someone else posted last, recently: a reply may be expected
        since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(args.get("days") or 7))).strftime("%Y-%m-%dT%H:%M:%S")
        matched = [c for c in matched if c["last"] and not c["last"].get("you") and c["last"].get("from") != "Unknown sender"
                   and str(c["last"].get("when") or "") >= since and (c["last"].get("snippet") or "").strip()]
    matched.sort(key=lambda c: (c["last"] or {}).get("when") or "", reverse=True)
    posts: list[dict[str, Any]] = []
    if args.get("posts") and matched and len(matched) <= 3 and perms.need("chat_messages", "Messages in your chats"):
        from backend.aios.m365_tools import _chat_messages

        since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(args.get("days") or 30))
        for c in matched:
            for m in _chat_messages(perms, c["chat_id"], since)[: int(args.get("limit") or 15)]:
                it = _item(m, c["name"], "chat", c["web_url"], scanned)
                it["you"] = _sender(m)[1] == me
                posts.append(it)
        posts.sort(key=lambda m: m["when"] or "", reverse=True)
    for c in matched:
        c.pop("chat_id", None)
    return {"query": want, "kind": kind, "chats": matched[: int(args.get("max") or 30)], "total": len(matched),
            "awaiting": awaiting, "days": int(args.get("days") or 7) if awaiting else None,
            "groups": sum(1 for c in chats if c["kind"] == "group"), "all_chats": len(chats), "posts": posts,
            "posts_requested": bool(args.get("posts")),
            "quarantine_note": untrusted.quarantine_note(scanned), **perms.report()}


def teams_members(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Exact member list and count of a chat, a team, or a channel (by name)."""
    perms = Perms.load(ctx.actor_id)
    me = ctx.principal.oid
    want = str(args.get("name") or args.get("chat") or args.get("team") or args.get("channel") or "").strip()
    kind = str(args.get("kind") or "").lower()
    groups: list[dict[str, Any]] = []
    teams_seen: list[str] = []
    if not args.get("team") and not args.get("channel") and kind != "team" and perms.need("chats", "Your Teams chats"):
        for ch in _all_chats(perms):
            c = _chat_view(perms, ch, me, [])           # members come expanded; /chats/{id}/members only when they don't
            if kind in ("group", "1:1", "meeting") and c["kind"] != kind:
                continue
            if not want or _match_chat(want, c):
                groups.append({"where": c["name"], "kind": f"{c['kind']} chat", "members": c["members"], "count": c["member_count"],
                               "web_url": c["web_url"]})
    if (want or kind == "team") and (args.get("team") or args.get("channel") or kind == "team" or not groups) \
            and perms.need("teams", "Your teams"):
        for t in perms.pages("/me/joinedTeams?$select=id,displayName", "Your teams", max_pages=2):
            tid = _ms().graph_id(t["id"], "team id")
            if (not want or _name_match(want, t.get("displayName", ""))) and not args.get("channel"):
                if perms.need("team_members", f"Members of the team {t.get('displayName')}"):
                    ms = perms.pages(f"/teams/{tid}/members", "Team members", max_pages=5)
                    groups.append({"where": t.get("displayName"), "kind": "team", "count": len(ms),
                                   "members": [{"name": m.get("displayName") or "Unknown", "email": (m.get("email") or "").lower()} for m in ms]})
                else:
                    teams_seen.append(t.get("displayName") or "")
                continue
            if not perms.has("channels"):
                continue
            for c in perms.pages(f"/teams/{tid}/channels?$select=id,displayName,webUrl", "Team channels", max_pages=1):
                if _name_match(want, c.get("displayName", ""), f"{t.get('displayName')} {c.get('displayName')}"):
                    if perms.need("channel_members", f"Members of the channel {c.get('displayName')}"):
                        cid = _ms().graph_id(c["id"], "channel id")
                        ms = perms.pages(f"/teams/{tid}/channels/{cid}/members", "Channel members", max_pages=5)
                        groups.append({"where": f"{t.get('displayName')} › {c.get('displayName')}", "kind": "channel", "count": len(ms),
                                       "members": [{"name": m.get("displayName") or "Unknown", "email": (m.get("email") or "").lower()} for m in ms]})
    groups.sort(key=lambda g: -g["count"])
    return {"query": want, "kind": kind, "groups": groups[:20], "total": len(groups), "teams_without_members": teams_seen,
            **perms.report()}


# ---------------------------------------------------------------- people

def _known_people(perms: Perms) -> dict[str, dict[str, str]]:
    """People you share chats or meetings with (no directory permission needed)."""
    out: dict[str, dict[str, str]] = {}
    if perms.has("chats"):
        for ch in perms.pages("/me/chats?$expand=members&$top=50", "Your Teams chats", max_pages=2):
            for m in ch.get("members") or []:
                e = (m.get("email") or "").lower()
                if e and m.get("displayName"):
                    out.setdefault(e, {"name": m["displayName"], "email": e, "source": "your Teams chats"})
    if perms.has("calendar"):
        now = dt.datetime.now(dt.timezone.utc)
        q = urllib.parse.urlencode({"startDateTime": _utc(now - dt.timedelta(days=90)), "endDateTime": _utc(now + dt.timedelta(days=60)),
                                    "$top": "100", "$select": "attendees,organizer"})
        for ev in perms.pages(f"/me/calendarView?{q}", "Meetings and attendees", max_pages=3):
            for a in [*(ev.get("attendees") or []), ev.get("organizer") or {}]:
                ea = a.get("emailAddress") or {}
                e = (ea.get("address") or "").lower()
                if e and ea.get("name"):
                    out.setdefault(e, {"name": ea["name"], "email": e, "source": "your meetings"})
    return out


def find_people(perms: Perms, name: str, me_email: str = "") -> tuple[list[dict[str, str]], bool]:
    """-> (matches, directory_searched)."""
    name = name.strip()
    if _EMAIL.match(name):
        return [{"name": name, "email": name.lower(), "source": "email address"}], False
    found: dict[str, dict[str, str]] = {}
    searched = False
    if perms.need("people_search", "Company directory search"):
        searched = True
        v = name.replace("'", "''")
        flt = " or ".join(f"startswith({f},'{v}')" for f in ("displayName", "givenName", "surname", "mail", "userPrincipalName"))
        q = urllib.parse.urlencode({"$filter": flt, "$select": "id,displayName,mail,userPrincipalName,jobTitle,department", "$top": "15"})
        for u in perms.pages(f"/users?{q}", "Company directory search", max_pages=1):
            e = (u.get("mail") or u.get("userPrincipalName") or "").lower()
            if e:
                found[e] = {"name": u.get("displayName") or e, "email": e, "job_title": u.get("jobTitle") or "",
                            "department": u.get("department") or "", "source": "company directory"}
    known = _known_people(perms)
    for e, p in known.items():
        if _name_match(name, p["name"], e.split("@")[0]):
            found.setdefault(e, p)
    found.pop(me_email.lower(), None)
    if not found:                                   # "Jahnavi" for Janhavi, "Amith" for Amit: one letter or two off
        for e, p in {**known, **{x["email"]: x for x in _directory_near(perms, name) if searched}}.items():
            if e != me_email.lower() and _close_name(name, p["name"]):
                found.setdefault(e, p)
    return list(found.values()), searched


def _close_name(want: str, full: str) -> bool:
    """A misspelt name: every word typed is within a letter or two of a word of the person's name (RapidFuzz)."""
    from rapidfuzz import fuzz

    parts = [w for w in _norm(full).split() if len(w) > 1]
    typed = [w for w in _norm(want).split() if len(w) > 2]
    return bool(typed and parts) and all(max(fuzz.ratio(t, w) for w in parts) >= 80 for t in typed)


def _directory_near(perms: Perms, name: str) -> list[dict[str, str]]:
    """Directory people whose name starts like the misspelt one (same first two letters)."""
    w = _norm(name).split()
    if not w or len(w[0]) < 3:
        return []
    v = w[0][:2].replace("'", "''")
    q = urllib.parse.urlencode({"$filter": f"startswith(givenName,'{v}') or startswith(displayName,'{v}')",
                                "$select": "displayName,mail,userPrincipalName", "$top": "50"})
    out = []
    for u in perms.pages(f"/users?{q}", "Company directory search", max_pages=1):
        e = (u.get("mail") or u.get("userPrincipalName") or "").lower()
        if e:
            out.append({"name": u.get("displayName") or e, "email": e, "source": "company directory"})
    return out


def people_find(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    perms = Perms.load(ctx.actor_id)
    name = str(args.get("name") or args.get("person") or "").strip()
    if not name:
        raise Skipped("Tell me the person's name or email address.")
    people, searched = find_people(perms, name, _me_email(ctx))
    return {"query": name, "people": people[:15], "total": len(people), "directory_searched": searched, **perms.report()}


def _me_email(ctx: Ctx) -> str:
    return (getattr(ctx.principal, "mail", "") or getattr(ctx.principal, "upn", "") or "").lower()


def resolve(perms: Perms, names: list[str], me_email: str) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Each name -> exactly one person; returns (resolved, unresolved-with-candidates)."""
    ok, bad = [], []
    for n in names:
        n = str(n or "").strip()
        if not n:
            continue
        if re.fullmatch(r"(?:him|her|them|he|she|they|his|hers)", n, re.I):
            bad.append({"name": n, "candidates": []})      # "send him a message" with nobody named: ask, never guess
            continue
        people, _ = find_people(perms, n, me_email)
        exact = [p for p in people if _norm(p["name"]) == _norm(n) or p["email"] == n.lower()]
        first = [p for p in people if (_norm(p["name"]).split() or [""])[0] == _norm(n)
                 or p["email"].split("@")[0].split(".")[0] == _norm(n)]      # "Amit" -> Amit Kumar, not Amitabh Rao
        pick = exact if len(exact) == 1 else first if len(first) == 1 else people
        if len(pick) == 1:
            ok.append(pick[0])
        else:
            bad.append({"name": n, "candidates": people[:6]})
    return ok, bad


# ---------------------------------------------------------------- free / busy

def _tz(offset_min: Any) -> dt.timezone:
    try:
        return dt.timezone(-dt.timedelta(minutes=int(offset_min)))        # browser getTimezoneOffset sign convention
    except (TypeError, ValueError):
        return dt.timezone.utc


def _iana(name: str):
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(_WIN_TZ.get(name, name))
    except Exception:
        return None


def _schedule(perms: Perms, emails: list[str], start: dt.datetime, end: dt.datetime) -> list[dict[str, Any]]:
    body = {"schedules": emails, "availabilityViewInterval": 30,
            "startTime": {"dateTime": start.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"},
            "endTime": {"dateTime": end.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}}
    ms = _ms()
    try:
        return (ms.graph(perms.actor_id, "POST", "/me/calendar/getSchedule", body=body) or {}).get("value", [])
    except ms.GraphError as e:
        if e.status in (401, 403):
            perms.missing.append({"part": "Free/busy", "permission": f"Microsoft refused ({e.status} {e.code or 'Forbidden'})",
                                  "any_of": "your account or tenant policy blocks this"})
        else:
            perms.errors.append(f"Free/busy: Microsoft returned {e.status} {e.code or ''}".strip())
    except PermissionError as e:
        perms.errors.append(f"Free/busy: {e}")
    return []


def _utc_dt(s: str) -> dt.datetime | None:
    d = _ts(s)
    return d.astimezone(dt.timezone.utc) if d else None


def _parse_schedules(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        busy = []
        for it in r.get("scheduleItems") or []:
            s, e = _utc_dt((it.get("start") or {}).get("dateTime")), _utc_dt((it.get("end") or {}).get("dateTime"))
            if s and e:
                busy.append({"start": _utc(s), "end": _utc(e), "status": it.get("status") or "busy"})
        wh = r.get("workingHours") or {}
        out.append({"email": (r.get("scheduleId") or "").lower(), "busy": busy, "error": (r.get("error") or {}).get("message") or "",
                    "working": {"days": [d.lower() for d in wh.get("daysOfWeek") or []], "start": wh.get("startTime") or "",
                                "end": wh.get("endTime") or "", "tz": ((wh.get("timeZone") or {}).get("name")) or ""}})
    return out


def _in_hours(s: dt.datetime, e: dt.datetime, w: dict[str, Any], fallback_tz: dt.tzinfo) -> bool:
    tz = _iana(w.get("tz") or "") or fallback_tz
    ls, le = s.astimezone(tz), e.astimezone(tz)
    days = w.get("days") or ["monday", "tuesday", "wednesday", "thursday", "friday"]
    if ls.strftime("%A").lower() not in days:
        return False
    try:
        h0 = dt.time.fromisoformat((w.get("start") or "09:00:00")[:8])
        h1 = dt.time.fromisoformat((w.get("end") or "17:00:00")[:8])
    except ValueError:
        h0, h1 = dt.time(9), dt.time(17)
    day0 = ls.replace(hour=0, minute=0, second=0, microsecond=0)
    return (day0 + dt.timedelta(hours=h0.hour, minutes=h0.minute) <= ls
            and le <= day0 + dt.timedelta(hours=h1.hour, minutes=h1.minute))


def free_slots(scheds: list[dict[str, Any]], start: dt.datetime, end: dt.datetime, minutes: int, tz: dt.tzinfo,
               limit: int = 8) -> list[dict[str, str]]:
    step = dt.timedelta(minutes=30)
    dur = dt.timedelta(minutes=max(15, min(int(minutes or 30), 480)))
    t = start.astimezone(dt.timezone.utc).replace(second=0, microsecond=0)
    if t.minute % 30:
        t += dt.timedelta(minutes=30 - t.minute % 30)          # start on the next half hour
    out = []
    while t + dur <= end and len(out) < limit:
        e = t + dur
        ok = all(_in_hours(t, e, s["working"], tz) for s in scheds) and not any(
            b["status"] in _BUSY and _utc_dt(b["start"]) < e and _utc_dt(b["end"]) > t for s in scheds for b in s["busy"])
        if ok:
            out.append({"start": _utc(t), "end": _utc(e)})
            t = e
        else:
            t += step
    return out


def _window(args: dict[str, Any], tz: dt.tzinfo) -> tuple[dt.datetime, dt.datetime]:
    now = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
    day = parse_day(str(args.get("day") or ""), tz)
    if day:
        part = {"morning": (8, 12), "afternoon": (12, 18), "evening": (17, 21)}.get(str(args.get("part") or "").lower())
        if part:
            s = dt.datetime.combine(day, dt.time(part[0]), tz)
            return max(now, s), dt.datetime.combine(day, dt.time(part[1]), tz)
        s = dt.datetime.combine(day, dt.time(0), tz)
        return max(now, s), s + dt.timedelta(days=1)
    s, e = _ts(args.get("start")), _ts(args.get("end"))
    if s and e and e > s:
        return max(now, s), min(e, s + dt.timedelta(days=31))
    return now, now + dt.timedelta(days=max(1, min(int(args.get("days_ahead") or 5), 31)))


def calendar_free_busy(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """When the named people (and you) are busy, and the open slots you all share."""
    perms = Perms.load(ctx.actor_id)
    tz = _tz(args.get("tz_offset_min"))
    names = args.get("people") or args.get("person") or []
    names = [names] if isinstance(names, str) else list(names)
    names = [x for n in names for x in re.split(r"\s*(?:,|\band\b|&)\s*", str(n)) if x.strip()][:10]
    start, end = _window(args, tz)
    me = _me_email(ctx)
    people, unresolved = resolve(perms, names, me) if names else ([], [])
    scheds: list[dict[str, Any]] = []
    if perms.need("free_busy", "Free/busy"):
        emails = ([me] if me else []) + [p["email"] for p in people]
        scheds = _parse_schedules(_schedule(perms, emails, start, end)) if emails else []
    by = {s["email"]: s for s in scheds}
    for p in people:
        s = by.get(p["email"]) or {}
        p.update(busy=s.get("busy", []), schedule_error=s.get("error", ""))
    usable = [s for s in scheds if not s["error"]]
    slots = free_slots(usable, start, end, int(args.get("duration") or 30), tz) if usable else []
    return {"window": f"{_utc(start)} → {_utc(end)}", "start": _utc(start), "end": _utc(end), "people": people,
            "unresolved": unresolved, "me_busy": (by.get(me) or {}).get("busy", []), "slots": slots,
            "duration": int(args.get("duration") or 30), **perms.report()}


# ---------------------------------------------------------------- natural-language day/time (user's local time)

_WD = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_day(text: str, tz: dt.tzinfo) -> dt.date | None:
    t = text.lower().strip()
    if not t:
        return None
    today = dt.datetime.now(tz).date()
    if "today" in t:
        return today
    if "day after tomorrow" in t:
        return today + dt.timedelta(days=2)
    if "tomorrow" in t:
        return today + dt.timedelta(days=1)
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*\b|\b([a-z]{3})[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?\b", t)
    if m:
        d, mon = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        if mon in _MON:
            cand = dt.date(today.year, _MON[mon], int(d))
            return cand if cand >= today else dt.date(today.year + 1, _MON[mon], int(d))
    for i, w in enumerate(_WD):
        if re.search(rf"\b{w[:3]}(?:{w[3:]})?\b", t):
            ahead = (i - today.weekday()) % 7 or 7
            if "next" in t and ahead < 7:
                ahead += 7 if re.search(rf"next\s+week", t) else 0
            return today + dt.timedelta(days=ahead)
    return None


def parse_time(text: str) -> dt.time | None:
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\b|\b(\d{1,2}):(\d{2})\b", text.lower())
    if not m:
        return dt.time(12) if re.search(r"\bnoon\b", text, re.I) else None
    if m.group(4):
        h, mi = int(m.group(4)), int(m.group(5))
    else:
        h, mi = int(m.group(1)) % 12, int(m.group(2) or 0)
        if m.group(3).startswith("p"):
            h += 12
    return dt.time(h, mi) if 0 <= h < 24 and 0 <= mi < 60 else None


def parse_duration(text: str) -> int | None:
    t = text.lower()
    if re.search(r"\bhalf\s+an?\s+hour\b", t):
        return 30
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)\b", t) or re.search(r"\ban?\s+(hour)\b", t)
    if m:
        return int(float(m.group(1)) * 60) if m.group(1)[0].isdigit() else 60
    m = re.search(r"\b(\d{1,3})\s*(m|min|mins|minute|minutes)\b", t)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- WRITE: book a meeting (staged -> reviewed -> approved)

def _fmt(d: dt.datetime, tz: dt.tzinfo) -> str:
    l = d.astimezone(tz)
    off = l.utcoffset() or dt.timedelta(0)
    sign = "+" if off >= dt.timedelta(0) else "-"
    hh, mm = divmod(abs(int(off.total_seconds())) // 60, 60)
    return l.strftime("%a %d %b %Y, %H:%M") + f" (UTC{sign}{hh:02d}:{mm:02d})"


def book_preview(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    perms = Perms.load(ctx.actor_id)
    tz = _tz(p.get("tz_offset_min"))
    subject = (str(p.get("subject") or "").strip() or "Meeting")[:200]
    title = f"Book “{subject}”"
    if not perms.has("book_meeting"):
        ms = _ms()
        return {"title": title, "target": "Outlook Calendar", "summary": [],
                "blocked": f"Booking needs the Microsoft permission {ms.CAPABILITY_ASK['book_meeting']}, which isn't on your sign-in."}
    names = p.get("attendees") or []
    names = [names] if isinstance(names, str) else list(names)
    names = [x for n in names for x in re.split(r"\s*(?:,|\band\b|&)\s*", str(n)) if x.strip()][:20]
    if not names:
        return {"title": title, "target": "Outlook Calendar", "summary": [], "blocked": "Tell me who to invite."}
    me = _me_email(ctx)
    pinned = [a for a in p.get("resolved") or [] if isinstance(a, dict) and _EMAIL.match(str(a.get("email") or ""))]
    if pinned:
        people, unresolved = pinned, []
    else:
        people, unresolved = resolve(perms, names, me)
    if unresolved:
        lines = []
        for u in unresolved:
            c = ", ".join(f"{x['name']} <{x['email']}>" for x in u["candidates"])
            lines.append(f"“{u['name']}” matches " + (c if c else "nobody I can see")
                         + (" (searching the company directory needs User.ReadBasic.All)" if not perms.has("people_search") else ""))
        return {"title": title, "target": "Outlook Calendar", "summary": [],
                "blocked": "I need one clear person for each name: " + "; ".join(lines) + ". Ask again with their email address."}
    p["resolved"] = [{"name": x["name"], "email": x["email"]} for x in people]           # pinned for the approval
    minutes = max(15, min(int(p.get("duration") or 30), 480))
    start = _ts(p.get("start"))
    note = ""
    if not start and int(p.get("in_minutes") or 0) > 0:    # "after 30 mins": from now, rounded up to the next 5 minutes
        n = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=int(p["in_minutes"]))
        start = (n + dt.timedelta(minutes=(5 - n.minute % 5) % 5)).replace(second=0, microsecond=0)
    if not start:
        day = parse_day(str(p.get("day") or ""), tz)
        at = parse_time(str(p.get("time") or ""))
        if day and at:
            start = dt.datetime.combine(day, at, tz)
        else:                                   # no time given: the first slot everyone has free
            win_args = {"day": p.get("day")} if day else {"days_ahead": 5}
            s0, e0 = _window(win_args, tz)
            scheds = [s for s in _parse_schedules(_schedule(perms, [me] + [x["email"] for x in people], s0, e0)) if not s["error"]]
            slots = free_slots(scheds, s0, e0, minutes, tz, limit=1) if scheds else []
            note = "No time was given, so this is the first slot everyone has free."
            if not slots and day:                # nothing left that day (e.g. after working hours): the next free slot
                n0 = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), tz)
                n1 = n0 + dt.timedelta(days=5)
                scheds = [s for s in _parse_schedules(_schedule(perms, [me] + [x["email"] for x in people], n0, n1)) if not s["error"]]
                slots = free_slots(scheds, n0, n1, minutes, tz, limit=1) if scheds else []
                if slots:
                    note = (f"Nothing is free for everyone {str(p.get('day') or 'that day')} within working hours, so this is "
                            "the next slot everyone has free. Change the time before approving if you prefer another.")
            if not slots:
                return {"title": title, "target": "Outlook Calendar", "summary": [],
                        "blocked": "I couldn't find a free slot for everyone in working hours over the next few days. Give me a day and time."}
            start = _utc_dt(slots[0]["start"])
    start = start.astimezone(dt.timezone.utc).replace(second=0, microsecond=0)
    end = start + dt.timedelta(minutes=minutes)
    if start < dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5):
        return {"title": title, "target": "Outlook Calendar", "summary": [], "blocked": "That time is in the past. Pick a future time."}
    p.update(start=_utc(start), duration=minutes, subject=subject)
    online = bool(p.get("online"))
    warnings = []
    scheds = _parse_schedules(_schedule(perms, [me] + [x["email"] for x in people], start, end))
    for s in scheds:
        clash = [b for b in s["busy"] if b["status"] in _BUSY and _utc_dt(b["start"]) < end and _utc_dt(b["end"]) > start]
        if clash:
            who = "You are" if s["email"] == me else next((f"{x['name']} is" for x in people if x["email"] == s["email"]), s["email"] + " is")
            warnings.append(f"{who} {clash[0]['status']} at that time.")
    if note:
        warnings.insert(0, note)
    note_text = ""
    if p.get("notify_chat"):
        if perms.has("send_chat") and perms.has("create_chat"):
            first = lambda n: n.split()[0] if n else ""  # noqa: E731
            note_text = str(p.get("notify_text") or "").strip() or (
                f"Hi {', '.join(first(x['name']) for x in people)}, I've sent you an invite for “{subject}” on {_fmt(start, tz)}"
                + (" (Teams meeting)" if online else "") + ". Let me know if the time doesn't work.")
        else:
            warnings.append("The Teams message can't be sent: it needs ChatMessage.Send and Chat.Create. Only the invite goes out.")
    warnings.append("Approving sends the invitation from your Outlook calendar to everyone listed"
                    + (", then the Teams message shown above." if note_text else "."))
    plan = {"subject": subject, "start_utc": _utc(start), "end_utc": _utc(end), "teams_meeting": online,
            "attendees": [x["email"] for x in people], "body": str(p.get("body") or "")[:2000], "teams_note": note_text[:2000]}
    summary = [["When", f"{_fmt(start, tz)}, {minutes} min"],
               ["Attendees", ", ".join(f"{x['name']} <{x['email']}>" for x in people)],
               ["Teams meeting", "yes" if online else "no"]]
    if note_text:
        summary.append(["Teams message", note_text])
    return {"title": title, "target": "Outlook Calendar",
            "summary": summary,
            "diff": json.dumps(plan, indent=2), "warnings": warnings, "blocked": None}


def book_commit(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    from backend.core import policy_gate

    policy_gate.enforce_human_approver(ctx.actor_id, "Outlook meeting booking", [])
    pv = book_preview(ctx, p)
    if pv.get("blocked"):
        raise PermissionError(f"Not booked: {pv['blocked']}")
    plan = json.loads(pv["diff"])
    body = {"subject": plan["subject"],
            "body": {"contentType": "text", "content": plan["body"] or "Booked with Cosmo after your review."},
            "start": {"dateTime": plan["start_utc"].rstrip("Z"), "timeZone": "UTC"},
            "end": {"dateTime": plan["end_utc"].rstrip("Z"), "timeZone": "UTC"},
            "attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in plan["attendees"]],
            # Graph de-duplicates a repeated POST with the same transactionId: a retry never books twice
            "transactionId": hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:36]}
    if plan["teams_meeting"]:
        body.update(isOnlineMeeting=True, onlineMeetingProvider="teamsForBusiness")
    ev = _ms().graph(ctx.actor_id, "POST", "/me/events", body=body, write=True) or {}
    from backend.core.store import append_audit

    append_audit(ctx.principal.audit_id, "calendar", "book_meeting", _ref(ev.get("id", "")), "ALLOW",
                 f"{len(plan['attendees'])} attendee(s); teams={plan['teams_meeting']}")
    sent = []
    if plan.get("teams_note"):
        import html as _html

        from backend.aios import teams_send

        try:
            sent = teams_send.send(ctx.actor_id, _me_email(ctx), plan["attendees"], "<p>" + _html.escape(plan["teams_note"]) + "</p>")
        except Exception as e:               # the meeting is booked either way; say the message didn't go
            sent = [{"to": a, "sent": False, "error": str(e)[:200]} for a in plan["attendees"]]
    return {"booked": True, "subject": ev.get("subject") or plan["subject"], "start": plan["start_utc"], "end": plan["end_utc"],
            "web_link": ev.get("webLink") or "", "join_url": ((ev.get("onlineMeeting") or {}).get("joinUrl")) or "",
            "attendees": plan["attendees"], "messages": sent}
