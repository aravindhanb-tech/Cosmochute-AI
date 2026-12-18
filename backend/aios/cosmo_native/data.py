"""Training data for the Cosmo native model: our own synthetic request templates per tool (with paraphrases,
slot fillers, compositions and typo noise), state-conditioned follow-ups, plus real stored OS-loop turns when
memory/learning is on. Every name and value below is synthetic; nothing comes from a real tenant."""

from __future__ import annotations

import random
from typing import Any

LABELS = ["none", "calendar.meetings", "calendar.bookings", "calendar.meeting_detail", "teams.mentions", "teams.messages",
          "teams.directory", "index.answer", "sharepoint.brief", "github.list_prs", "github.list_issues", "github.diagnose", "github.list_repos",
          "github.pr_inspect", "git.changes", "gitlab.list_mrs", "gitlab.pipelines", "waypoint.projects", "waypoint.search",
          "waypoint.requirement", "access.scopes"]

SLOTS = {
    "when_past": ["yesterday", "last week", "this morning", "earlier today", "on monday", "in the last 3 days", "last month", "recently"],
    "when_next": ["today", "tomorrow", "this week", "next week", "this afternoon", "on friday", "later today", "coming up"],
    "person": ["Avery", "Riley Example", "Sam", "Jordan Lee", "Priya", "Morgan"],
    "channel": ["#avionics", "the thermal channel", "the GNC team", "#payload", "the rover chat"],
    "topic": ["thermal margins", "battery sizing", "the vibration test", "launch slot", "harness routing", "wheel motor"],
    "meeting": ["design review", "thermal sync", "standup", "CDR prep", "payload interface meeting", "team lunch"],
    "doc": ["the mechanical ICD", "KR-ICD-MECH-001", "the power budget note", "the payload spec", "the thermal plan"],
    "param": ["torque for the wheel motor mount", "battery capacity", "peak payload power", "fastener grade for F-25",
              "minimum state of charge", "installation sequence for fasteners", "thread locker", "hibernation power"],
    "req": ["KR-PWR-042", "KR-MECH-005", "KR-PLD-001", "GSE-TV-001", "KR-THM-015"],
    "num": ["12", "7", "128", "45", "3"],
    "cr": ["CR-302", "CRN-14", "CR-118", "CR-77"],
    "limit": ["operating temperature limits", "mass allocation", "data link rate", "peak power", "vibration levels",
              "installation torque", "fastener grade", "launch date", "duty cycle"],
    "project": ["Kestrel rover", "ORCHID payload", "ground support equipment"],
}

T: dict[str, list[str]] = {
    "none": ["hi", "hello", "hey there", "good morning", "thanks", "thank you so much", "ok great", "who are you",
             "what can you do", "how are you", "cool", "bye", "nice work", "help", "what is your name", "tell me a joke",
             "lol", "hmm", "sounds good", "appreciate it", "anything?", "anything", "something", "what's up", "any news",
             "ok", "sure", "yes", "no", "and?", "hmm ok"],
    "calendar.meetings": ["what meetings did I have {when_past}", "what's on my calendar {when_next}", "show my meetings {when_next}",
                          "list my teams meetings {when_past}", "do I have any meetings {when_next}", "what were my previous meetings",
                          "my schedule {when_next}", "when is my next meeting", "meetings with {person} {when_past}",
                          "am I free {when_next}", "what calls do I have {when_next}", "previous teams meetings"],
    "calendar.bookings": ["who booked time with me {when_next}", "which meetings did others set up with me",
                          "who invited me to meetings {when_next}", "who scheduled calls with me"],
    "calendar.meeting_detail": ["give me the agenda of the {meeting}", "who is attending the {meeting}", "brief me on the {meeting}",
                                "details of the {meeting} meeting", "prep me for the {meeting}", "who attended the {meeting}"],
    "teams.mentions": ["who mentioned me {when_past}", "any @mentions for me", "did anyone tag me in teams",
                       "show my mentions", "was I pinged {when_past}", "did {person} mention me"],
    "teams.messages": ["what did {person} say {when_past}", "latest messages in {channel}", "what's happening in {channel}",
                       "any messages from {person}", "what was discussed about {topic} in teams", "summarize recent teams chats",
                       "what did the team say about {topic}", "show my teams messages {when_past}"],
    "teams.directory": ["which teams am I in", "list my channels", "what teams do I belong to", "show my teams and channels"],
    "index.answer": ["what is the {param}", "according to the spec what is the {param}", "what does {doc} say about {topic}",
                     "what is the required {param}", "find the {param} in the released documents", "what torque is specified for {topic}",
                     "what's the {param} per the ICD", "in the released docs what is the {param}", "what changed in the latest revision of {doc}",
                     "which requirement governs {topic}", "what is the scope of {doc}", "what does {cr} change",
                     "what is in {cr}", "what are the {limit} and {limit}", "what are the {limit} for the {topic}",
                     "what is the {limit} of the rover", "what {limit} does {doc} give", "how is {topic} specified",
                     "what is the {limit} in {doc}", "does the spec define the {limit}"],
    "sharepoint.brief": ["brief me on {doc}", "summarize {doc}", "give me a summary of the document {doc}",
                         "open {doc} and summarize it", "key points of {doc}"],
    "github.list_prs": ["show open pull requests", "any PRs waiting for my review", "list open PRs", "what pull requests are open",
                        "PRs assigned to me", "which PRs need review"],
    "github.list_repos": ["how many repos are there", "how many repositories do we have", "list my github repos",
                          "which repositories can I access", "show all repositories", "list our repos", "what repos exist",
                          "count the github repositories", "which repos are private", "find the repo named {topic}"],
    "github.list_issues": ["show open issues", "list github issues", "what bugs are open", "any open issues on the repo",
                           "issues assigned to me"],
    "github.diagnose": ["why is issue #{num} failing", "diagnose the failing CI run", "why did the build fail", "what broke in CI",
                        "debug issue #{num}", "root cause of the failing workflow", "why are the checks red"],
    "github.pr_inspect": ["show me PR #{num}", "what changed in pull request {num}", "review PR #{num}", "inspect pull request #{num}",
                          "diff of PR {num}"],
    "git.changes": ["open PRs and MRs", "what changes are open across github and gitlab", "all open pull and merge requests"],
    "gitlab.list_mrs": ["show open merge requests", "list gitlab MRs", "any merge requests for me"],
    "gitlab.pipelines": ["gitlab pipelines status", "did the gitlab pipeline pass", "show recent gitlab CI pipelines"],
    "waypoint.projects": ["which waypoint projects am I in", "list my waypoint projects", "show my projects in waypoint",
                          "what projects do I have access to", "how many requirements are in my projects"],
    "waypoint.search": ["find requirements about {topic}", "search waypoint for {topic}", "which requirements mention {topic}",
                        "show unverified requirements in the {project}", "list requirements for the {project}",
                        "waypoint requirements on {topic}", "what requirements cover {topic}"],
    "waypoint.requirement": ["show {req}", "what is {req}", "open requirement {req}", "status of {req}", "explain {req}",
                             "what does {req} require", "impact of changing {req}"],
    "access.scopes": ["what can you access", "which permissions do you have", "what microsoft data can you read",
                      "what am I connected to"],
}

COMBOS = [  # one question that needs several sources
    (["what should I focus on this week", "catch me up", "what's on my plate today", "anything I should know about my week",
      "give me my daily brief", "what needs my attention today"], {"calendar.meetings", "teams.mentions", "github.list_prs"}),
    (["meetings and mentions {when_past}", "my calendar and who pinged me {when_next}"], {"calendar.meetings", "teams.mentions"}),
    (["PRs and issues", "open pull requests and issues"], {"github.list_prs", "github.list_issues"}),
]

FOLLOW = {  # follow-ups resolved against what the conversation is focused on
    "meeting": (["explain in more detail", "explain inmo detail", "who attended", "the second one", "tell me more about the first",
                 "what was the agenda", "who was there", "more about that one", "details please", "the thermal one",
                 "expand on it", "and the other one"], {"calendar.meeting_detail"}),
    "pr": (["why is it failing", "show the diff", "what changed in it", "the second one", "more details", "is CI green on that"],
           {"github.pr_inspect"}),
    "issue": (["why is it failing", "diagnose it", "what's the root cause", "tell me more"], {"github.diagnose"}),
    "requirement": (["what's its status", "more detail", "the first one", "what about the second", "explain it"], {"waypoint.requirement"}),
    "document": (["what about the torque table", "summarize it", "more detail on that", "what else does it say"], {"index.answer"}),
}


def _fill(t: str, rnd: random.Random) -> str:
    out = t
    for k, vals in SLOTS.items():
        while "{" + k + "}" in out:
            out = out.replace("{" + k + "}", rnd.choice(vals), 1)
    return out


def _typo(s: str, rnd: random.Random) -> str:
    chars = list(s)
    for _ in range(rnd.randint(1, 2)):
        i = rnd.randrange(len(chars)) if chars else 0
        if len(chars) > 4 and chars[i].isalpha():
            op = rnd.random()
            if op < 0.4:
                chars.pop(i)
            elif op < 0.8 and i + 1 < len(chars):
                chars[i], chars[i + 1] = chars[i + 1], chars[i]
            else:
                chars.insert(i, chars[i])
    return "".join(chars)


def _style(s: str, rnd: random.Random) -> str:
    r = rnd.random()
    if r < 0.15:
        s = s.capitalize() + "?"
    elif r < 0.25:
        s = "can you " + s
    elif r < 0.32:
        s = "please " + s
    return _typo(s, rnd) if rnd.random() < 0.25 else s


def build(seed: int = 11, per_template: int = 6) -> list[tuple[str, list[str], set[str]]]:
    """(question, state tags, labels)."""
    rnd = random.Random(seed)
    out: list[tuple[str, list[str], set[str]]] = []
    for label, temps in T.items():
        for t in temps:
            for _ in range(per_template):
                out.append((_style(_fill(t, rnd), rnd), ["none"], {label}))
                if label != "none" and rnd.random() < 0.3:      # a new question while something else is in focus
                    out.append((_style(_fill(t, rnd), rnd), [rnd.choice(list(FOLLOW))], {label}))
    for temps, labels in COMBOS:
        for t in temps:
            for _ in range(per_template * 2):
                out.append((_style(_fill(t, rnd), rnd), ["none"], set(labels)))
    singles = [l for l in T if l not in ("none",)]
    for _ in range(len(out) // 6):                                # compositions: "X and Y"
        a, b = rnd.sample(singles, 2)
        if {a, b} & {"calendar.meeting_detail", "waypoint.requirement", "github.pr_inspect", "github.diagnose"}:
            continue
        q = _fill(rnd.choice(T[a]), rnd) + " and " + _fill(rnd.choice(T[b]), rnd)
        out.append((_style(q, rnd), ["none"], {a, b}))
    for kind, (temps, labels) in FOLLOW.items():
        for t in temps:
            for _ in range(per_template * 2):
                out.append((_style(t, rnd), [kind], set(labels)))
                out.append((_style(t, rnd), ["none"], {"none"}))  # no focus: nothing to follow up on -> ask
    return out


def from_turns(limit: int = 5000) -> list[tuple[str, list[str], set[str]]]:
    """Real stored turns (only when learning is on): the intent template and the tools that answered it."""
    try:
        from backend.aios import session_state

        rows = session_state.turns(limit)
    except Exception:
        return []
    out = []
    for i, r in enumerate(rows):
        dec = r.get("decision") if isinstance(r.get("decision"), dict) else {}
        if not dec and r.get("decision_json"):              # rows come from SQLite: the decision is stored as JSON
            try:
                import json

                dec = json.loads(r["decision_json"]) or {}
            except (TypeError, ValueError):
                dec = {}
        tools = {c.get("tool") for c in dec.get("calls", []) if isinstance(c, dict)} & set(LABELS)
        if not (r.get("intent") and tools and int(r.get("exit_code", 1)) == 0 and int(r.get("citations_ok", 1) or 0)):
            continue
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        if nxt and nxt.get("state_key") == r.get("state_key") and _rephrased(str(r["intent"]), str(nxt.get("intent") or "")):
            continue                   # asked again in other words right after: this answer probably missed
        if not _consistent(str(r["intent"]), tools):
            continue                   # the tools that ran don't fit what was asked: never learn a misroute
        out.append((str(r["intent"]), ["none"], tools))
    return out


# What each confidently understood request should be answered from (ml.intent route -> tool prefixes).
_ROUTE_TOOLS = {"calendar": ("calendar.",), "teams_messages": ("teams.",), "mentions": ("teams.",),
                "documents": ("sharepoint.", "index.", "documents."), "ci": ("ops.", "gitlab.", "git."),
                "gitlab_mrs": ("gitlab.", "git."), "approvals": ("approvals.",), "brief": ("brief.",),
                "notifications": ("notifications.",)}


def _consistent(text: str, tools: set[str]) -> bool:
    """A stored turn is kept for training only if its tools agree with what the request means."""
    try:
        from backend.aios.ml import intent

        r = intent.route(text)
    except Exception:
        return True
    want = _ROUTE_TOOLS.get(r.name) if r.confident else None
    return want is None or any(t.startswith(want) for t in tools)


def _rephrased(a: str, b: str) -> bool:
    try:
        from rapidfuzz import fuzz
    except Exception:
        return False
    return a.strip().lower() != b.strip().lower() and fuzz.token_set_ratio(a.lower(), b.lower()) >= 75
