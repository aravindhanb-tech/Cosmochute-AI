"""Live Microsoft 365 READ tools for the agent: meetings + attendees, Teams @mentions, messages, directory, scopes.

Every call runs under the signed-in user's delegated token, so Microsoft decides what this account can read.
Before each part runs, the live token's `scp` claim is checked. A part whose permission is missing is never
returned as an empty result: it is listed in `missing` with the exact Graph permission it needs, and every
other part still runs. Text read from Teams is untrusted and is scanned before it is shown.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

from backend.aios import ontology, untrusted
from backend.aios.workflows import Ctx, Skipped

MAX_DAYS = 365


def _ms():
    from backend.connectors import ms_oauth

    return ms_oauth


# ---------------------------------------------------------------- permissions on the live token

@dataclass
class Perms:
    actor_id: str
    scopes: list[str]
    source: str
    missing: list[dict[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, actor_id: str) -> "Perms":
        ms = _ms()
        if not ms.is_connected(actor_id):
            raise Skipped("Microsoft isn't connected in this session. Sign in with Microsoft to read Teams and Calendar.")
        t = ms.token_scopes(actor_id)
        return cls(actor_id, t["scopes"], t["source"])

    def has(self, cap: str) -> bool:
        return bool(_ms().capabilities(self.scopes).get(cap))

    def need(self, cap: str, part: str) -> bool:
        """True if the token can run `part`; otherwise records the exact permission that is missing."""
        if self.has(cap):
            return True
        ms = _ms()
        self.missing.append({"part": part, "permission": ms.CAPABILITY_ASK.get(cap, ms.CAPABILITIES[cap][0]),
                             "any_of": ", ".join(ms.CAPABILITIES[cap])})
        return False

    def graph(self, path: str, part: str) -> dict[str, Any] | None:
        ms = _ms()
        try:
            return ms.graph(self.actor_id, "GET", path)
        except ms.GraphError as e:
            if e.status in (401, 403):
                self.missing.append({"part": part, "permission": f"Microsoft refused ({e.status} {e.code or 'Forbidden'})",
                                     "any_of": "your account or tenant policy blocks this even though the scope is present"})
            else:
                self.errors.append(f"{part}: Microsoft returned {e.status} {e.code or ''}".strip())
        except PermissionError as e:
            self.errors.append(f"{part}: {e}")
        return None

    def pages(self, path: str, part: str, max_pages: int = 5) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        nxt: str | None = path
        for _ in range(max_pages):
            if not nxt:
                break
            res = self.graph(nxt, part)
            if not res:
                break
            out += res.get("value", [])
            nxt = res.get("@odata.nextLink")
        return out

    def report(self) -> dict[str, Any]:
        return {"granted_scopes": self.scopes, "scope_source": self.source, "missing": self.missing, "errors": self.errors}


# ---------------------------------------------------------------- time windows

def _utc(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_day(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    s = re.sub(r"(\.\d{6})\d+", r"\1", str(s).strip()).replace("Z", "+00:00")
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def window(args: dict[str, Any], default: str = "past", default_days: int = 30) -> tuple[dt.datetime, dt.datetime, str]:
    """Resolve start/end from explicit dates, days_back/days_ahead, or `when` (past | upcoming | both)."""
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    start, end = _parse_day(args.get("start")), _parse_day(args.get("end"))
    if start and not end:
        end = max(now, start + dt.timedelta(days=1))
    if end and not start:
        start = end - dt.timedelta(days=default_days)
    if start and end:
        if end <= start:
            end = start + dt.timedelta(days=1)
        if (end - start).days > MAX_DAYS:
            start = end - dt.timedelta(days=MAX_DAYS)
        return start, end, f"{start.date()} → {end.date()}"
    back = args.get("days_back")
    ahead = args.get("days_ahead")
    when = str(args.get("when") or default)
    if back is None and ahead is None:
        back, ahead = {"past": (default_days, 0), "upcoming": (0, 14), "both": (default_days, 14)}.get(when, (default_days, 0))
    back = max(0, min(int(back or 0), MAX_DAYS))
    ahead = max(0, min(int(ahead or 0), MAX_DAYS))
    if not back and not ahead:
        back = 1
    start, end = now - dt.timedelta(days=back), now + dt.timedelta(days=ahead)
    label = (f"last {back} day(s)" if back and not ahead else f"next {ahead} day(s)" if ahead and not back
             else f"last {back} and next {ahead} day(s)")
    return start, end, label


def _ts(s: str | None) -> dt.datetime | None:
    return _parse_day(s)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def _name_match(want: str, *names: str) -> bool:
    w = _norm(want)
    return bool(w) and any(w in _norm(n) or all(p in _norm(n) for p in w.split()) for n in names if n)


def _ref(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


# ---------------------------------------------------------------- READ: meetings with attendees

_RESP = {"accepted": "accepted", "tentativelyAccepted": "tentative", "declined": "declined", "organizer": "organizer",
         "notResponded": "no response", "none": "no response"}


def calendar_meetings(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Past and/or upcoming meetings from /me/calendarView with organizer, attendees and their responses."""
    perms = Perms.load(ctx.actor_id)
    start, end, label = window(args, default=str(args.get("when") or "past"))
    out: list[dict[str, Any]] = []
    if perms.need("calendar", "Meetings and attendees"):
        q = urllib.parse.urlencode({
            "startDateTime": _utc(start), "endDateTime": _utc(end), "$top": "100", "$orderby": "start/dateTime desc",
            "$select": "id,subject,start,end,organizer,isOrganizer,attendees,isOnlineMeeting,onlineMeetingProvider,"
                       "onlineMeeting,webLink,isCancelled,createdDateTime,responseStatus,location,type",
        })
        events = perms.pages(f"/me/calendarView?{q}", "Meetings and attendees", max_pages=int(args.get("max_pages", 5)))
        subject = str(args.get("query") or "").strip()
        person = str(args.get("person") or "").strip()
        for e in events:
            if e.get("isCancelled") and not args.get("include_cancelled"):
                continue
            org = (e.get("organizer") or {}).get("emailAddress") or {}
            if args.get("booked_by_others") and e.get("isOrganizer"):
                continue
            attendees = [{"name": (a.get("emailAddress") or {}).get("name") or (a.get("emailAddress") or {}).get("address") or "Unknown",
                          "email": (a.get("emailAddress") or {}).get("address") or "",
                          "type": a.get("type") or "", "response": _RESP.get((a.get("status") or {}).get("response") or "none", "no response")}
                         for a in e.get("attendees") or []]
            if subject and subject.lower() not in (e.get("subject") or "").lower():
                continue
            if person and not _name_match(person, org.get("name", ""), org.get("address", ""),
                                          *[a["name"] for a in attendees], *[a["email"] for a in attendees]):
                continue
            om = e.get("onlineMeeting") or {}
            teams = bool(e.get("isOnlineMeeting")) and (e.get("onlineMeetingProvider") or "").lower().startswith("teams")
            out.append({
                "ref": _ref(e.get("id", "")), "subject": e.get("subject") or "(no subject)",
                "start": (e.get("start") or {}).get("dateTime"), "end": (e.get("end") or {}).get("dateTime"),
                "tz": (e.get("start") or {}).get("timeZone") or "UTC",
                "teams_meeting": teams, "online": bool(e.get("isOnlineMeeting")), "provider": e.get("onlineMeetingProvider") or "",
                "organizer": {"name": org.get("name") or org.get("address") or "Unknown", "email": org.get("address") or ""},
                "you_organized": bool(e.get("isOrganizer")), "your_response": _RESP.get((e.get("responseStatus") or {}).get("response") or "none"),
                "attendees": attendees, "join_url": om.get("joinUrl") or "", "web_link": e.get("webLink") or "",
                "location": (e.get("location") or {}).get("displayName") or "", "booked_at": e.get("createdDateTime"),
                "cancelled": bool(e.get("isCancelled")),
            })
        out.sort(key=lambda m: m["start"] or "", reverse=(str(args.get("when") or "past") != "upcoming"))
    # Who actually joined lives in attendance reports (OnlineMeetingArtifact.Read.All), which this app does not read.
    attendance_note = ("Attendees are the people invited and how they responded. Actual join and leave times come from "
                       "Teams attendance reports, which need the OnlineMeetingArtifact.Read.All permission. That permission isn't on your token "
                       "and this app doesn't request it.") if out else ""
    return {"window": label, "start": _utc(start), "end": _utc(end), "meetings": out[: int(args.get("limit", 50))],
            "query": str(args.get("query") or ""), "person": str(args.get("person") or ""),
            "total": len(out), "attendance_note": attendance_note, **perms.report()}


_LINK = re.compile(r"https://[^\s\"'<>)]+")


def calendar_meeting_detail(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """One meeting in full: times, organizer, every attendee and response, location / join link, the invite's
    agenda text, attached and linked files, and the meeting's Teams chat (when the token can read chats).
    Found by its reference from an earlier answer (ref), or by subject (query) around a date (start)."""
    perms = Perms.load(ctx.actor_id)
    ref, want = str(args.get("ref") or ""), str(args.get("query") or "").strip().lower()
    if not ref and not want:
        raise ValueError("Which meeting? Name it, or ask about one from your meetings list.")
    around = _ts(str(args.get("start") or "")) if args.get("start") else None
    if around and not around.tzinfo:
        around = around.replace(tzinfo=dt.timezone.utc)
    now = dt.datetime.now(dt.timezone.utc)
    start, end = ((around - dt.timedelta(days=1), around + dt.timedelta(days=1)) if around
                  else (now - dt.timedelta(days=30), now + dt.timedelta(days=14)))
    if not perms.need("calendar", "Meeting details"):
        return {"meeting": None, **perms.report()}
    q = urllib.parse.urlencode({"startDateTime": _utc(start), "endDateTime": _utc(end), "$top": "100",
                                "$select": "id,subject,start,end,organizer,isOrganizer,attendees,isOnlineMeeting,onlineMeetingProvider,"
                                           "onlineMeeting,webLink,isCancelled,responseStatus,location,body,hasAttachments"})
    events = perms.pages(f"/me/calendarView?{q}", "Meeting details", max_pages=3)
    hit = next((e for e in events if ref and _ref(e.get("id", "")) == ref), None)
    if hit is None and want:
        cands = [e for e in events if want in (e.get("subject") or "").lower()]
        cands.sort(key=lambda e: abs(((_ts((e.get("start") or {}).get("dateTime")) or now).replace(tzinfo=dt.timezone.utc) - now).total_seconds()))
        hit = cands[0] if cands else None
    if hit is None:
        return {"meeting": None, "query": want, **perms.report()}
    ms = _ms()
    org = (hit.get("organizer") or {}).get("emailAddress") or {}
    attendees = [{"name": (a.get("emailAddress") or {}).get("name") or (a.get("emailAddress") or {}).get("address") or "Unknown",
                  "email": (a.get("emailAddress") or {}).get("address") or "", "type": a.get("type") or "",
                  "response": _RESP.get((a.get("status") or {}).get("response") or "none", "no response")}
                 for a in hit.get("attendees") or []]
    raw = ms.html_to_text((hit.get("body") or {}).get("content", "")) if (hit.get("body") or {}).get("content") else ""
    raw = re.sub(r"_{6,}.*", "", raw, flags=re.S)                      # drop the Teams join boiler-plate block
    raw = re.sub(r"(?im)^.*(microsoft teams|join the meeting|meeting id|passcode|need help\?|dial in|for organi[sz]ers).*$", "", raw)
    agenda = untrusted.scan(re.sub(r"\n{3,}", "\n\n", raw).strip(), "calendar:invite")
    links = sorted({u.rstrip(".,") for u in _LINK.findall((hit.get("body") or {}).get("content", ""))
                    if re.search(r"sharepoint\.com|onedrive|1drv\.ms|github\.com|gitlab", u, re.I)})[:10]
    files: list[dict[str, Any]] = []
    if hit.get("hasAttachments"):
        eid = ms.graph_id(hit["id"], "event id")
        files = [{"name": a.get("name") or "attachment", "type": (a.get("contentType") or "").split("/")[-1], "size": a.get("size")}
                 for a in (perms.graph(f"/me/events/{eid}/attachments?$select=name,contentType,size", "Meeting attachments") or {}).get("value", [])]
    chat: list[dict[str, Any]] = []
    om = hit.get("onlineMeeting") or {}
    teams = bool(hit.get("isOnlineMeeting")) and (hit.get("onlineMeetingProvider") or "").lower().startswith("teams")
    if teams and perms.has("chats") and perms.has("chat_messages"):
        subj = (hit.get("subject") or "").strip().lower()
        since = ((_ts((hit.get("start") or {}).get("dateTime")) or now).replace(tzinfo=dt.timezone.utc) - dt.timedelta(days=2))
        for ch in _list_chats(perms, since, 40):
            if ch.get("chatType") == "meeting" and (ch.get("topic") or "").strip().lower() == subj:
                scanned: list[untrusted.Untrusted] = []
                chat = [_item(m, ch.get("topic") or "Meeting chat", "meeting", ch.get("webUrl") or "", scanned)
                        for m in _chat_messages(perms, ch["id"], since)][:15]
                break
    meeting = {"ref": _ref(hit.get("id", "")), "subject": hit.get("subject") or "(no subject)",
               "start": (hit.get("start") or {}).get("dateTime"), "end": (hit.get("end") or {}).get("dateTime"),
               "teams_meeting": teams, "online": bool(hit.get("isOnlineMeeting")),
               "organizer": {"name": org.get("name") or org.get("address") or "Unknown", "email": org.get("address") or ""},
               "you_organized": bool(hit.get("isOrganizer")),
               "your_response": _RESP.get((hit.get("responseStatus") or {}).get("response") or "none"),
               "attendees": attendees, "join_url": om.get("joinUrl") or "", "web_link": hit.get("webLink") or "",
               "location": (hit.get("location") or {}).get("displayName") or "", "cancelled": bool(hit.get("isCancelled"))}
    return {"meeting": meeting, "agenda": agenda.text[:2500], "agenda_flags": agenda.flags, "attachments": files, "links": links,
            "chat": chat, **perms.report()}


# ---------------------------------------------------------------- Teams: chats, channels, messages, mentions

def _chat_name(ch: dict[str, Any], me_id: str) -> str:
    if ch.get("topic"):
        return ch["topic"]
    others = [m.get("displayName") for m in ch.get("members") or [] if m.get("userId") != me_id and m.get("displayName")]
    kind = {"oneOnOne": "1:1 chat", "group": "Group chat", "meeting": "Meeting chat"}.get(ch.get("chatType") or "", "Chat")
    return f"{kind} with {', '.join(others[:4])}" + (f" +{len(others) - 4}" if len(others) > 4 else "") if others else kind


def _list_chats(perms: Perms, since: dt.datetime, max_chats: int) -> list[dict[str, Any]]:
    chats = perms.pages("/me/chats?$expand=members,lastMessagePreview&$top=50", "Your Teams chats", max_pages=4)
    if not chats and not perms.missing:
        chats = perms.pages("/me/chats?$expand=lastMessagePreview&$top=50", "Your Teams chats", max_pages=4)

    def last(ch: dict[str, Any]) -> str:
        return (ch.get("lastMessagePreview") or {}).get("createdDateTime") or ch.get("lastUpdatedDateTime") or ""

    recent = [c for c in chats if (_ts(last(c)) or since) >= since]
    return sorted(recent, key=last, reverse=True)[:max_chats]


def _chat_messages(perms: Perms, chat_id: str, since: dt.datetime) -> list[dict[str, Any]]:
    cid = _ms().graph_id(chat_id, "chat id")
    out: list[dict[str, Any]] = []
    nxt: str | None = f"/chats/{cid}/messages?$top=50"
    for _ in range(3):
        res = perms.graph(nxt, "Chat messages") if nxt else None
        if not res:
            break
        batch = res.get("value", [])
        out += batch
        oldest = min((_ts(m.get("createdDateTime")) for m in batch if m.get("createdDateTime")), default=None)
        nxt = res.get("@odata.nextLink") if oldest and oldest >= since else None
    return [m for m in out if (_ts(m.get("createdDateTime")) or since) >= since and m.get("messageType", "message") == "message"]


def _sender(m: dict[str, Any]) -> tuple[str, str]:
    frm = m.get("from") or {}
    u, app = frm.get("user") or {}, frm.get("application") or {}
    return (u.get("displayName") or app.get("displayName") or "Unknown sender"), (u.get("id") or "")


def _mentions_user(m: dict[str, Any], oid: str) -> bool:
    return any(((x.get("mentioned") or {}).get("user") or {}).get("id") == oid for x in m.get("mentions") or [])


def _item(m: dict[str, Any], where: str, kind: str, link: str, scanned: list[untrusted.Untrusted]) -> dict[str, Any]:
    who, who_id = _sender(m)
    text = _ms().html_to_text((m.get("body") or {}).get("content", ""))
    if not text.strip():
        atts = [a.get("name") or (a.get("contentType") or "").split("/")[-1].split(".")[-1] for a in m.get("attachments") or []]
        text = f"[{', '.join(x for x in atts if x) or 'attachment'}]" if atts else "[no text: image, reaction or card]"
    u = untrusted.scan(text, f"teams:{kind}")
    scanned.append(u)
    return {"ref": _ref(m.get("id", ""), where), "from": who, "from_id": who_id, "where": where, "kind": kind,
            "when": m.get("createdDateTime"), "snippet": u.text[:400], "flags": u.flags,
            "web_url": m.get("webUrl") or link, "importance": m.get("importance") or "normal"}


def _channels(perms: Perms, max_teams: int, max_channels: int, want: str = "") -> list[tuple[dict, dict]]:
    if not (perms.need("teams", "Your teams") and perms.need("channels", "Team channels")):
        return []
    teams = perms.pages("/me/joinedTeams?$select=id,displayName", "Your teams", max_pages=2)
    pairs = []
    for t in teams[:max_teams]:
        tid = _ms().graph_id(t["id"], "team id")
        for c in perms.pages(f"/teams/{tid}/channels?$select=id,displayName,webUrl", "Team channels", max_pages=1)[:max_channels]:
            if want and not _name_match(want, c.get("displayName", ""), t.get("displayName", ""),
                                        f"{t.get('displayName')} {c.get('displayName')}"):
                continue
            pairs.append((t, c))
    return pairs


def _channel_messages(perms: Perms, t: dict, c: dict, since: dt.datetime) -> list[dict[str, Any]]:
    tid, cid = _ms().graph_id(t["id"], "team id"), _ms().graph_id(c["id"], "channel id")
    res = perms.graph(f"/teams/{tid}/channels/{cid}/messages?$top=50&$expand=replies", "Channel messages") or {}
    out = []
    for m in res.get("value", []):
        for x in [m, *(m.get("replies") or [])]:
            if (_ts(x.get("lastModifiedDateTime") or x.get("createdDateTime")) or since) >= since:
                out.append(x)
    return out


def teams_mentions(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Messages whose `mentions` array names your Entra oid, across your chats (incl. meeting chats) and channels."""
    perms = Perms.load(ctx.actor_id)
    oid = ctx.principal.oid
    start, end, label = window({**args, "when": "past"}, default="past", default_days=int(args.get("days", 14) or 14))
    scanned: list[untrusted.Untrusted] = []
    mentions: list[dict[str, Any]] = []
    scanned_chats = scanned_channels = scanned_msgs = other_mentions = 0
    person = str(args.get("person") or "")
    if perms.need("chats", "Chat list") and perms.need("chat_messages", "@mentions in chats and meeting chats"):
        for ch in _list_chats(perms, start, int(args.get("max_chats", 30))):
            scanned_chats += 1
            name = _chat_name(ch, oid)
            for m in _chat_messages(perms, ch.get("id", ""), start):
                scanned_msgs += 1
                if _mentions_user(m, oid) and (not person or _name_match(person, _sender(m)[0])):
                    mentions.append(_item(m, name, "chat", ch.get("webUrl") or "", scanned))
                elif m.get("mentions"):
                    other_mentions += 1
    if perms.need("channel_messages", "@mentions in team channels"):
        for t, c in _channels(perms, int(args.get("max_teams", 10)), int(args.get("max_channels", 15)), str(args.get("channel") or "")):
            scanned_channels += 1
            for m in _channel_messages(perms, t, c, start):
                scanned_msgs += 1
                if _mentions_user(m, oid) and (not person or _name_match(person, _sender(m)[0])):
                    mentions.append(_item(m, f"{t.get('displayName')} › {c.get('displayName')}", "channel", c.get("webUrl") or "", scanned))
                elif m.get("mentions"):
                    other_mentions += 1
    else:
        _channels(perms, 10, 15)  # still lists what the token can see, and records any further missing scope
    mentions.sort(key=lambda m: m["when"] or "", reverse=True)
    for m in mentions[:25]:
        ontology.reconcile_teams_message(m["where"], {"id": m["ref"], "text": m["snippet"], "created": m["when"],
                                                      "web_url": m["web_url"]}, acl=[f"user:{oid}"])
    return {"window": label, "mentions": mentions[: int(args.get("limit", 40))], "total": len(mentions),
            "scanned": {"chats": scanned_chats, "channels": scanned_channels, "messages": scanned_msgs, "other_mentions": other_mentions},
            "quarantine_note": untrusted.quarantine_note(scanned), **perms.report()}


def _topic_hit(term: str, text: str) -> bool:
    """Whole-word match with a light plural/stem allowance ('budget' matches 'budgets')."""
    stem = re.escape(term.rstrip("s")) if len(term) > 4 else re.escape(term)
    return re.search(rf"\b{stem}\w{{0,3}}\b", text, re.I) is not None


def teams_messages(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Recent messages, optionally only from a person (by name) or only in a chat/channel (by name)."""
    perms = Perms.load(ctx.actor_id)
    oid = ctx.principal.oid
    start, end, label = window({**args, "when": "past"}, default="past", default_days=int(args.get("days", 7) or 7))
    person, place = str(args.get("person") or ""), str(args.get("channel") or args.get("chat") or "")
    scanned: list[untrusted.Untrusted] = []
    msgs: list[dict[str, Any]] = []
    if perms.need("chats", "Chat list") and perms.need("chat_messages", "Messages in your chats"):
        for ch in _list_chats(perms, start, int(args.get("max_chats", 30))):
            name = _chat_name(ch, oid)
            members = [m.get("displayName", "") for m in ch.get("members") or []]
            if place and not _name_match(place, name, ch.get("topic") or ""):
                continue
            if person and not place and members and not _name_match(person, *members):
                continue
            for m in _chat_messages(perms, ch.get("id", ""), start):
                who, who_id = _sender(m)
                if who_id == oid or (person and not _name_match(person, who)):
                    continue
                msgs.append(_item(m, name, "chat", ch.get("webUrl") or "", scanned))
    if perms.need("channel_messages", "Messages in team channels"):
        for t, c in _channels(perms, int(args.get("max_teams", 10)), int(args.get("max_channels", 15)), place):
            for m in _channel_messages(perms, t, c, start):
                who, who_id = _sender(m)
                if person and not _name_match(person, who):
                    continue
                msgs.append(_item(m, f"{t.get('displayName')} › {c.get('displayName')}", "channel", c.get("webUrl") or "", scanned))
    topic = [t.lower() for t in (args.get("topic") or []) if isinstance(t, str) and t.strip()][:8]
    if topic:   # a question about something: keep only messages that are about it
        need = 1 if len(topic) == 1 else 2
        msgs = [m for m in msgs if sum(_topic_hit(t, m["snippet"]) for t in topic) >= need]
    msgs.sort(key=lambda m: m["when"] or "", reverse=True)
    return {"window": label, "person": person, "place": place, "topic": topic, "messages": msgs[: int(args.get("limit", 40))],
            "total": len(msgs),
            "quarantine_note": untrusted.quarantine_note(scanned), **perms.report()}


def teams_directory(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    """Teams you joined and their channels (no message content)."""
    perms = Perms.load(ctx.actor_id)
    teams: dict[str, dict[str, Any]] = {}
    for t, c in _channels(perms, int(args.get("max_teams", 25)), int(args.get("max_channels", 30))):
        teams.setdefault(t["id"], {"team": t.get("displayName"), "channels": []})["channels"].append(
            {"name": c.get("displayName"), "web_url": c.get("webUrl") or ""})
    if perms.has("teams") and not teams:
        for t in perms.pages("/me/joinedTeams?$select=id,displayName", "Your teams", max_pages=2):
            teams.setdefault(t["id"], {"team": t.get("displayName"), "channels": []})
    return {"teams": list(teams.values()), **perms.report()}


# ---------------------------------------------------------------- READ: what my token can do

# Which capability each agent tool needs. GitHub / WayPoint / index tools are decided by those systems.
TOOL_CAPS: dict[str, list[tuple[str, str]]] = {
    "calendar.meetings": [("calendar", "Meetings and attendees")],
    "calendar.bookings": [("calendar", "Meetings booked with you")],
    "calendar.meeting_detail": [("calendar", "Meeting details")],
    "teams.mentions": [("chats", "Chat list"), ("chat_messages", "@mentions in chats"), ("channel_messages", "@mentions in channels")],
    "teams.messages": [("chats", "Chat list"), ("chat_messages", "Chat messages"), ("channel_messages", "Channel messages")],
    "teams.activity": [("chats", "Chat list"), ("chat_messages", "Chat messages"), ("channel_messages", "Channel messages")],
    "teams.directory": [("teams", "Your teams"), ("channels", "Team channels")],
    "teams.chats": [("chats", "Your Teams chats"), ("chat_messages", "Recent posts in your chats")],
    "teams.members": [("chat_members", "Chat members"), ("team_members", "Team members"), ("channel_members", "Channel members")],
    "people.find": [("people_search", "Company directory search"), ("chats", "People in your chats"), ("calendar", "People in your meetings")],
    "calendar.free_busy": [("free_busy", "Free/busy")],
    "calendar.book_meeting": [("book_meeting", "Book meetings")],
    "teams.post_channel_update": [("post_channel_message", "Post to a channel")],
    "sharepoint.brief": [("files", "SharePoint / OneDrive files")],
    "sharepoint.ask": [("files", "SharePoint / OneDrive files")],
    "sharepoint.publish_revision": [("write_files", "Publish a file revision")],
}


def tool_availability(scopes: list[str] | None, tool_name: str) -> dict[str, Any]:
    ms = _ms()
    needs = TOOL_CAPS.get(tool_name)
    if not needs:
        return {"state": "source_enforced", "missing": []}
    if scopes is None:
        return {"state": "not_signed_in", "missing": []}
    caps = ms.capabilities(scopes)
    missing = [{"part": part, "permission": ms.CAPABILITY_ASK.get(cap, ms.CAPABILITIES[cap][0])} for cap, part in needs if not caps.get(cap)]
    state = "ready" if not missing else ("partial" if len(missing) < len(needs) else "blocked")
    return {"state": state, "missing": missing}


def access_scopes(ctx: Ctx, args: dict[str, Any]) -> dict[str, Any]:
    perms = Perms.load(ctx.actor_id)
    tools = {name: tool_availability(perms.scopes, name) for name in TOOL_CAPS}
    return {"granted_scopes": perms.scopes, "scope_source": perms.source, "tools": tools}


HANDLERS: dict[str, Callable[[Ctx, dict[str, Any]], dict[str, Any]]] = {
    "calendar.meetings": calendar_meetings, "teams.mentions": teams_mentions, "teams.messages": teams_messages,
    "teams.directory": teams_directory, "access.scopes": access_scopes,
}
