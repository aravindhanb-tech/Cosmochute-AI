"""Semantic router: natural operational requests -> a deterministic workflow, with no generative model.

A few example phrasings per route are embedded (ml.embed) and a SetFit-style head is fitted on them: logistic
regression from scikit-learn (fixed solver and seed, so the same question always gets the same route), with a
nearest-centroid fallback when scikit-learn isn't installed. The rules in work_intents / agent.plan still go
first; this catches phrasings they miss, and stops calendar, approval and brief questions from ever reaching
document search. Low confidence -> no route: the question goes on exactly as before."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np

from backend.aios.ml import embed

ROUTES: dict[str, list[str]] = {
    "calendar": ["what meetings do I have today", "what's on my calendar tomorrow", "when is my next call",
                 "do I have anything scheduled this afternoon", "show my schedule for the week",
                 "any calls coming up", "what time is the standup", "list my upcoming meetings",
                 "am I booked on friday", "which meetings did I have yesterday", "show my agenda for tomorrow",
                 "what calls do I have later"],
    "approvals": ["what is waiting for my approval", "show my pending approvals", "anything I need to sign off",
                  "what needs my sign-off", "what needs my review before it goes out", "list the changes waiting on me",
                  "is there anything to approve", "which drafts are waiting for my ok"],
    "brief": ["give me my morning brief", "brief me on today", "what should I know before I start the day",
              "summarize my day", "daily rundown please", "catch me up on today's priorities",
              "what's on my plate today"],
    "notifications": ["what did I miss", "anything new for me", "what's new since this morning",
                      "show my notifications", "any updates for me", "what happened while I was away",
                      "catch me up on everything that changed", "any news for me", "what's happening for me today"],
    "teams_messages": ["who messaged me", "any new teams messages", "what did people say in chat",
                       "read my latest chats", "did anyone text me", "show unread chat messages",
                       "which chats are waiting for my reply", "who messaged me on teams", "show my messages from sam",
                       "what did riley send me", "messages from alex this week", "what did riley say about the wheels",
                       "what did sam tell me yesterday", "what did riley ask me", "is sam waiting on me for anything",
                       "what does alex want from me", "did riley ask me anything on teams", "any questions for me from sam", "is riley waiting on me", "is alex waiting for my reply"],
    "mentions": ["who mentioned me", "was I tagged anywhere", "any @mentions for me", "did someone ping me in a channel",
                 "where was I mentioned this week", "who pinged me on teams", "did anyone tag me"],
    "ci": ["why is the pipeline failing", "why did the build break", "which job failed", "what broke in ci",
           "the tests are red, why", "diagnose the failing pipeline", "is the build green",
           "tests are failing on main", "main is broken, what happened", "why are the tests red on the branch"],
    "gitlab_mrs": ["which merge requests are open", "list open merge requests", "what MRs need review",
                   "show merge requests waiting on me", "any merge requests blocked"],
    "documents": ["what does the spec say about thermal limits", "summarize the design document",
                  "explain the requirements in the ICD", "find the section on power budget in the pdf",
                  "what is the systems engineering process", "explain the verification plan",
                  "what does the concept of operations describe", "which documents mention the radiator",
                  "what does the test plan say about vacuum testing", "what does the handbook say about design reviews",
                  "what does the report say about the battery", "according to the spec what is the mass limit",
                  "what does the design document say about the wheels"],
    "smalltalk": ["hello", "thanks", "who are you", "what can you do", "good morning", "how are you"],
    # actions (each one is staged for the person's approval; nothing is sent from here)
    "send_message": ["send a message to sam saying the review is done", "message riley that I'll be late",
                     "tell alex on teams that the build is fixed", "ping jordan and ask if the report is ready",
                     "text priya: can we move the call", "drop a note to sam that the slides are uploaded",
                     "reply to riley saying thanks", "let avery know the test passed", "write to sam on teams",
                     "send him a message", "ask her on teams whether she reviewed it", "tell sam the meeting moved",
                     "inform riley that the demo is cancelled", "remind alex to send the numbers",
                     "ask sam if he reviewed the report", "check with riley whether the parts arrived"],
    "share_file": ["send the rover test plan to sam", "share the nasa handbook with riley",
                   "send this document to alex", "forward the thermal report to priya on teams",
                   "give jordan the design spec", "share that pdf with avery", "send sam the latest icd",
                   "attach the verification plan and send it to riley", "send the file to him",
                   "send the Mission Design for the Lunar Lander pdf to sam", "share the Thermal Analysis Report docx with riley",
                   "send the Wheel Test Procedure spreadsheet to alex", "share the System Architecture for a Planetary Rover pdf with priya"],
    "upload_file": ["upload this to sharepoint", "upload this file to onedrive and share it with sam",
                    "save the attached document in sharepoint", "put this pdf in my onedrive",
                    "upload the attachment and give riley access", "upload it and assign it to alex",
                    "store this spreadsheet in sharepoint for priya"],
    "schedule_meeting": ["book a meeting with sam tomorrow at 3pm", "schedule a call with riley about the rover design",
                         "set up a sync with alex next week", "find a free slot with priya and book it",
                         "check when jordan is free today and book a meeting", "arrange a catch up with avery on friday",
                         "send an invite to sam for the design review"],
}
ACTIONS = frozenset({"send_message", "share_file", "upload_file", "schedule_meeting"})
OPERATIONAL = frozenset({"calendar", "approvals", "brief", "notifications", "teams_messages", "mentions", "ci", "gitlab_mrs"})
MIN_PROB, MIN_MARGIN = 0.45, 0.15


@dataclass(frozen=True)
class Route:
    name: str
    score: float
    margin: float
    backend: str

    @property
    def confident(self) -> bool:
        return bool(self.name) and self.score >= MIN_PROB and self.margin >= MIN_MARGIN


_LOCK = threading.Lock()
_MODEL: dict[str, Any] = {}


def _fit() -> dict[str, Any]:
    with _LOCK:
        if _MODEL:
            return _MODEL
        labels = list(ROUTES)
        texts = [t for k in labels for t in ROUTES[k]]
        y = np.array([i for i, k in enumerate(labels) for _ in ROUTES[k]])
        X = embed.encode(texts)
        cents = np.stack([X[y == i].mean(0) for i in range(len(labels))])
        cents /= np.clip(np.linalg.norm(cents, axis=1, keepdims=True), 1e-9, None)
        head, kind = None, "nearest centroid"
        try:
            from sklearn.linear_model import LogisticRegression

            try:
                head = LogisticRegression(alpha=1 / 8.0, max_iter=4000, random_state=0).fit(X, y)   # scikit-learn >= 1.10
            except TypeError:
                head = LogisticRegression(C=8.0, max_iter=4000, random_state=0).fit(X, y)
            kind = "logistic regression head (SetFit-style)"
        except Exception:
            head = None
        _MODEL.update(labels=labels, cents=cents, head=head, backend=f"{kind} over {embed.embedder().name}")
        return _MODEL


def reset() -> None:
    with _LOCK:
        _MODEL.clear()


def route(q: str) -> Route:
    text = (q or "").strip()
    if not re.search(r"[A-Za-z]{2,}", text):
        return Route("", 0.0, 0.0, "")
    m = _fit()
    v = embed.encode([text])
    if m["head"] is not None:
        p = m["head"].predict_proba(v)[0]
    else:
        sims = (m["cents"] @ v[0]) * 8.0
        p = np.exp(sims - sims.max())
        p /= p.sum()
    order = np.argsort(-p)
    best, second = int(order[0]), float(p[order[1]]) if len(order) > 1 else 0.0
    return Route(m["labels"][best], round(float(p[best]), 3), round(float(p[best]) - second, 3), m["backend"])


def follow_route(q: str, prior: str) -> Route:
    """A short follow-up ("and tomorrow?", "any from Avery?") with no clear route of its own stays on the route
    the conversation is on."""
    r = route(q)
    if r.confident or not prior or prior not in ROUTES:
        return r
    if len(re.findall(r"[\w']+", q or "")) <= 6 and re.match(r"(?i)\s*(?:and|what about|how about|also|any|only|just)\b", q or ""):
        return Route(prior, r.score, r.margin, r.backend + " + conversation")
    return r


def operational(q: str) -> Route | None:
    """The route when it is a confident operational one (never a document search), else None."""
    r = route(q)
    return r if r.confident and r.name in OPERATIONAL else None


def _who(q: str) -> dict:
    """The person a Teams question is about ("what did janhavi ask me"), matched later against real senders."""
    try:
        from backend.aios import agent

        p = agent.person_arg(q)
    except Exception:
        p = ""
    return {"person": p} if p else {}


def steps_for(r: Route, q: str, step_cls: Any) -> list[Any]:
    """The deterministic steps for a route. Documents and small talk return none: they keep their own paths."""
    S, why = step_cls, f"understood as a {r.name.replace('_', ' ')} question"
    if r.name == "calendar":
        from backend.aios import agent

        when = agent._when(q)
        return [S("calendar.meetings", {"when": when, **agent.time_args(q)}, why)]
    return {"approvals": [S("approvals.pending", {}, why)], "brief": [S("brief.daily_ops", {}, why)],
            "notifications": [S("notifications.check", {}, why)], "teams_messages": [S("teams.messages", {"days": 7, **_who(q)}, why)],
            "mentions": [S("teams.mentions", {"days": 14}, why)], "ci": [S("ops.ci_triage", {}, why)],
            "gitlab_mrs": [S("gitlab.list_mrs", {}, why)]}.get(r.name, [])
