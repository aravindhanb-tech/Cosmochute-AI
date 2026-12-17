"""Cosmo native policy: the trained model picks the tools; arguments come from the question, the session state
and the tool schemas; answers are written from the real tool results. Serves as the built-in provider of the OS loop.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from backend.aios.cosmo_native import data
from backend.aios.cosmo_native.model import Model, features

log = logging.getLogger("cosmo.native")
_LOCK = threading.Lock()
_MODEL: dict[str, Any] = {}
THRESHOLD = 0.5
_STATE_KIND = {"meeting": "meeting", "pr": "pr", "mr": "pr", "issue": "issue", "run": "issue", "pipeline": "issue",
               "waypoint": "requirement", "requirement": "requirement", "document": "document"}


def model_path() -> Path:
    from backend.core import store

    return Path(store.STATE_DIR) / "models" / "cosmo-native" / "model.json.gz"


def train(seed: int = 11, epochs: int = 12) -> dict[str, Any]:
    import random

    rows = data.build(seed) + data.from_turns()
    rnd = random.Random(seed)
    rnd.shuffle(rows)
    cut = max(1, len(rows) // 10)
    held, train_rows = rows[:cut], rows[cut:]
    m = Model(data.LABELS)
    t0 = time.perf_counter()
    losses = m.train([(features(q, tags), set(ys)) for q, tags, ys in train_rows], epochs=epochs)
    exact = sum(1 for q, tags, ys in held if set(_pick(m.predict(features(q, tags)))) == set(ys)) / len(held)
    m.meta = {"version": dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S"), "examples": len(train_rows),
              "heldout_exact_match": round(exact, 3), "loss": losses[-1], "train_s": round(time.perf_counter() - t0, 1),
              "labels": len(data.LABELS)}
    m.save(model_path())
    with _LOCK:
        _MODEL["m"] = m
    log.info("cosmo native model trained: %s", m.meta)
    return m.meta


def available() -> bool:
    return "m" in _MODEL or model_path().exists()


def get() -> Model:
    with _LOCK:
        if "m" in _MODEL:
            return _MODEL["m"]
    p = model_path()
    m = Model.load(p) if p.exists() else None
    if m is None or list(getattr(m, "labels", [])) != list(data.LABELS):     # new tools since it was trained
        train()
        return _MODEL["m"]
    with _LOCK:
        _MODEL["m"] = m
    return m


def ensure_trained_async() -> None:
    stale = False
    if model_path().exists():
        try:
            stale = list(getattr(Model.load(model_path()), "labels", [])) != list(data.LABELS)
        except Exception:
            stale = True
    if stale or not model_path().exists():
        threading.Thread(target=lambda: _safe_train(), daemon=True, name="cosmo-native-train").start()


def _safe_train() -> None:
    try:
        train()
    except Exception:
        log.exception("cosmo native training failed")


def _pick(probs: dict[str, float]) -> list[str]:
    chosen = [l for l, p in probs.items() if p >= THRESHOLD]
    if not chosen:
        best = max(probs, key=probs.get)
        chosen = [best] if probs[best] >= 0.25 else ["none"]
    if len(chosen) > 1 and "none" in chosen:
        chosen.remove("none")
    return chosen


def state_tags(state: dict[str, Any] | None) -> list[str]:
    from backend.aios import session_state

    kinds = {_STATE_KIND.get(e.get("kind", "")) for e in session_state.focus(state or session_state.empty())}
    kinds.discard(None)
    return sorted(kinds) or ["none"]


# ---------------------------------------------------------------- arguments

def _number(q: str) -> int | None:
    m = re.search(r"(?:#|!|\b(?:pr|pull request|issue|mr|run)\s*#?)(\d{1,9})\b", q, re.I)
    return int(m.group(1)) if m else None


def _followup(tool: str, q: str, state: dict[str, Any] | None) -> list[dict[str, Any]]:
    from backend.aios import agent, session_state

    if not state:
        return []
    return [s.args for s in session_state.followup_steps(q, state, agent.Step) if s.tool == tool]


def args_for(tool: str, q: str, state: dict[str, Any] | None, scope: str = "all") -> list[dict[str, Any]]:
    """Argument sets for one tool (several when a follow-up names several items); [] when it can't be called."""
    from backend.aios import agent, chat

    teacher = [s.args for s in agent.plan(q, scope)[0] if s.tool == tool]
    if teacher:
        return teacher[:1]
    t = agent.time_args(q)
    person, place = agent.person_arg(q), agent.place_arg(q)
    terms = agent.topic_terms(q)
    if tool == "calendar.meetings":
        when = agent._when(q)
        a: dict[str, Any] = {"when": when, **t}
        if not t:
            a.update({"days_back": 30} if when == "past" else {"days_ahead": 7} if when == "upcoming" else {"days_back": 7, "days_ahead": 7})
        if person:
            a["person"] = person
        return [a]
    if tool == "calendar.bookings":
        return [{"days": 14}]
    if tool == "calendar.meeting_detail":
        fu = _followup(tool, q, state)
        if fu:
            return fu[:3]
        subj = agent.subject_arg(q) or " ".join(w for w in terms if w not in ("agenda", "attending", "attended", "brief", "prep"))
        return [{"query": subj}] if subj else []
    if tool == "teams.mentions":
        return [{"days": 14, **t, **({"person": person} if person else {}), **({"channel": place} if place else {})}]
    if tool == "teams.messages":
        a = {"days": 7, **t, **({"person": person} if person else {}), **({"channel": place} if place else {})}
        topic = [w for w in terms if w not in ("teams", "chat", "said", "say", "discussed", "messages")]
        if not person and not place and topic and re.search(r"\b(about|on|regarding|decide|decided|discuss)\b", q, re.I):
            a.update(days=30, topic=topic)
        return [a]
    if tool in ("index.answer",):
        return [{"question": q}]
    if tool == "sharepoint.brief":
        a = chat._doc_args(q)
        return [a] if a else ([{"query": " ".join(terms)}] if terms else [])
    if tool in ("github.pr_inspect", "github.diagnose", "waypoint.requirement"):
        n = _number(q)
        if tool == "waypoint.requirement":
            m = re.search(r"\b[A-Z]{2,6}(?:-[A-Z]{2,6})?-\d{2,}\b", q.upper())
            if m:
                return [{"req_id": m.group(0)}]
        elif n is not None:
            return [{"number": n, **({"kind": "issue"} if tool == "github.diagnose" and re.search(r"\bissue\b", q, re.I) else {})}]
        fu = _followup(tool, q, state)
        return fu[:3] if fu else ([{}] if tool == "github.diagnose" else [])
    if tool == "waypoint.search":
        proj = next((p for p in ("kestrel", "rover", "orchid", "payload", "ground support", "gse") if p in q.lower()), "")
        drop = {"requirements", "requirement", "waypoint", "search", "find", "show", "list", "mention", "cover", "about",
                "verified", "unverified", "yet", "not", "open", "pending", "status", "which", "project", "projects"}
        if proj:                       # the project is a filter, not a search word
            drop |= {"kestrel", "kr-1", "kr1", "rover", "lunar", "orchid", "science", "payload", "ground", "support",
                     "equipment", "gse"}
        unver = bool(re.search(r"\b(not|n't|un)\s*-?\s*verified|\bunverified\b|\bpending verification\b", q, re.I))
        return [{"query": " ".join(w for w in terms if w not in drop), **({"project": proj} if proj else {}),
                 **({"unverified": True} if unver else {})}]
    return [{}]


# ---------------------------------------------------------------- decision

_FAMILY = {"calendar.meeting_detail": "meeting", "waypoint.requirement": "requirement",
           **{t: "code" for t in ("github.pr_inspect", "github.diagnose", "gitlab.mr_inspect", "gitlab.pipelines",
                                  "gitlab.list_issues", "github.list_issues")}}

_SCOPE = {"teams": ("teams.", "calendar."), "calendar": ("calendar.",), "github": ("github.", "git."), "gitlab": ("gitlab.", "git."),
          "waypoint": ("waypoint.",), "sharepoint": ("sharepoint.", "index."), "m365": ("teams.", "calendar.", "sharepoint.", "index."),
          "documents": ("index.", "sharepoint.")}


def decide(q: str, state: dict[str, Any] | None, usable: list[str], scope: str = "all") -> dict[str, Any]:
    from backend.aios import agent

    from backend.aios import session_state as _ss

    cond = agent.context_steps(q, state, scope) if state and _ss.is_condense(q) else []
    ns = cond or agent.github_steps(q, scope, state) or agent.notify_steps(q, scope) or agent.context_steps(q, state, scope) or (
        [] if agent.file_steps(q, state) else agent.sharepoint_steps(q, scope))
    if ns:
        return {"calls": [(st.tool, st.args) for st in ns if st.tool in usable], "chosen": [st.tool for st in ns],
                "unavailable": [st.tool for st in ns if st.tool not in usable], "probs": {}, "planner_assist": True}
    if scope in ("all", "documents", "sharepoint", "m365", "waypoint"):
        fs = agent.file_steps(q, state)
        if fs:
            return {"calls": [(st.tool, st.args) for st in fs if st.tool in usable], "chosen": [st.tool for st in fs],
                    "unavailable": [st.tool for st in fs if st.tool not in usable], "probs": {}, "planner_assist": True}
    if scope in ("all", "teams", "m365", "calendar"):
        ps = agent.with_focus_people(agent._people_steps(q), state)
        if ps:
            ok = [st for st in ps if st.tool in usable]
            return {"calls": [(st.tool, st.args) for st in ok], "chosen": [st.tool for st in ps],
                    "unavailable": [st.tool for st in ps if st.tool not in usable], "probs": {}, "planner_assist": True}
    m = get()
    probs = m.predict(features(q, state_tags(state), scope))
    chosen = _pick(probs)
    words = re.findall(r"[A-Za-z0-9#!-]+", q or "")
    if len(words) <= 2 and not agent.topic_terms(q) and not state_tags(state) != ["none"]:
        chosen = ["none"]                      # "anything?" names nothing to look up: ask instead of dumping data
    fam = _SCOPE.get(scope)
    if fam:                                    # the user picked one app: stay inside it
        chosen = [c for c in chosen if c.startswith(fam)] or ["none"]
    if chosen == ["none"]:                     # the model saw nothing to fetch; a precise keyword match still counts
        steps = [st for st in agent.plan(q, scope)[0] if st.tool in usable]
        if steps:
            return {"calls": [(st.tool, st.args) for st in steps][:6], "chosen": [st.tool for st in steps], "unavailable": [],
                    "probs": {k: round(v, 3) for k, v in sorted(probs.items(), key=lambda kv: -kv[1])[:4]}, "planner_assist": True}
    if chosen != ["none"]:
        # same app, different tool (e.g. "who messaged me" -> mentions instead of messages): the exact planner wins
        planned = [st for st in agent.plan(q, scope)[0] if st.tool in usable]
        fam_of = lambda t: t.split(".")[0]  # noqa: E731
        if planned and {fam_of(c) for c in chosen} == {fam_of(st.tool) for st in planned} and set(chosen) != {st.tool for st in planned}:
            return {"calls": [(st.tool, st.args) for st in planned][:6], "chosen": [st.tool for st in planned], "unavailable": [],
                    "probs": {k: round(v, 3) for k, v in sorted(probs.items(), key=lambda kv: -kv[1])[:4]}, "planner_assist": True}
    calls, unavailable = [], []
    follow_tools = {"calendar.meeting_detail", "github.pr_inspect", "github.diagnose", "waypoint.requirement", "gitlab.mr_inspect"}
    names_item = bool(re.search(r"\b[A-Z]{2,6}(?:-[A-Z]{2,6})?-\d{2,}\b", q.upper()) or _number(q) is not None)
    if state and set(chosen) & follow_tools and not names_item:   # a follow-up: open the item(s) in focus
        from backend.aios import session_state

        wanted = {_FAMILY.get(t, t) for t in set(chosen) & follow_tools}
        fs = [st for st in session_state.followup_steps(q, state, agent.Step)
              if st.tool in usable and _FAMILY.get(st.tool, st.tool) in wanted]
        if fs and not agent.plan(q, scope)[0]:
            calls = [(st.tool, st.args) for st in fs[:3]]
            chosen = [c for c in chosen if c not in follow_tools]
    for tool in chosen:
        if tool == "none":
            continue
        if tool not in usable:
            unavailable.append(tool)
            continue
        for a in args_for(tool, q, state, scope):
            calls.append((tool, a))
    return {"calls": calls[:6], "chosen": chosen, "unavailable": unavailable,
            "probs": {k: round(v, 3) for k, v in sorted(probs.items(), key=lambda kv: -kv[1])[:4]}}
