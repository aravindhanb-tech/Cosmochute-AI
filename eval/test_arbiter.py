"""Arbiter: a question that names a specific object goes to the app that owns it; equal claims keep the planner.
Synthetic wording only; no network, no model."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("COSMO_LLM", "off")

from backend.aios import arbiter  # noqa: E402
from backend.aios.agent import Step  # noqa: E402

passed = failed = 0


def check(name: str, ok: bool) -> None:
    global passed, failed
    print(("PASS " if ok else "FAIL ") + name)
    passed, failed = passed + bool(ok), failed + (not ok)


def lv(q: str, app: str) -> int:
    return arbiter.claims(q).get(app, (0, ""))[0]


# claims
check("claim: a named document", lv("What does the Working on the Boundaries document say about requirements?", "documents") == 3)
check("claim: a file name", lv("summarise rover-thesis.pdf", "documents") == 3)
check("claim: 'the latest file' is not a name", lv("open the latest file", "documents") == 0)
check("claim: a merge request number", lv("what changed in MR !7", "gitlab") == 3)
check("claim: a change request id", lv("status of CR-12", "waypoint") == 3)
check("claim: a requirement id", lv("what does KR-MECH-015 say", "waypoint") == 3)
check("claim: a named app", lv("open requirements in WayPoint", "waypoint") == 2)
check("claim: Teams named, not 'Teams meeting'", lv("who messaged me on Teams", "teams") == 2 and lv("join the Teams meeting", "teams") == 0)
check("claim: topic words alone claim nothing", arbiter.claims("what are the open requirements and messages") == {})

docs = lambda: [Step("sharepoint.ask", {"question": "q"}, "doc")]  # noqa: E731
wp = [Step("waypoint.search", {"q": "x"}, "wp")]

# overrides
out, d = arbiter.choose("What does the Working on the Boundaries document say about design requirements?", wp, {"documents": docs})
check("choose: a named document beats a WayPoint topic word", out[0].tool == "sharepoint.ask" and d and d.overridden)
out, d = arbiter.choose("Show the boundaries document requirements in WayPoint", wp, {"documents": docs})
check("choose: equal-or-weaker claims keep the planner when its app is named too",
      out[0].tool == "sharepoint.ask")  # document (3) still beats WayPoint (2)
out, d = arbiter.choose("open requirements in WayPoint", wp, {"documents": docs})
check("choose: the planner's app is the named app -> kept", out == wp and d and not d.overridden)
out, d = arbiter.choose("what are the open requirements", wp, {"documents": docs})
check("choose: nothing named -> no decision", out == wp and d is None)


def boom() -> list[Step]:
    raise RuntimeError("router failed")


out, d = arbiter.choose("summarise rover-thesis.pdf", wp, {"documents": boom})
check("choose: a failing router is skipped, the turn keeps its plan", out == wp and d and d.proposals.get("documents") == 0)
out, d = arbiter.choose("summarise rover-thesis.pdf", wp, {"documents": lambda: [Step("waypoint.search", {}, "")]})
check("choose: a router may only propose its own app's tools", out == wp)
out, d = arbiter.choose("What did the travel policy say?", [], {"documents": docs})
check("choose: fills an empty plan", out and out[0].tool == "sharepoint.ask")
check("trace: explains the choice", "documents" in (d.trace()["claims"] if d else {}) and d.trace()["why"])

# end to end through the deterministic planner's routers
from backend.aios import agent  # noqa: E402

q = "What does the Working on the Boundaries document say about design requirements?"
check("planner: the named-document question reads SharePoint", [s.tool for s in agent.sharepoint_steps(q)] == ["sharepoint.ask"])

check("name: the named document's words", arbiter.document_name("What does the Rover design thesis say about the lander?") == "rover design")
check("name: matches its own file", arbiter.same_document("working boundaries", "WorkingOnTheBoundaries_PhilosophiesAndPractices.pdf"))
check("name: a different file is not the same", not arbiter.same_document("rover design", "WorkingOnTheBoundaries_PhilosophiesAndPractices.pdf"))

check("name: one shared word is not the same file", not arbiter.same_document("rover design", "WorkingOnTheBoundaries_PhilosophiesAndPracticesOfTheDesignProcess.pdf"))
import time  # noqa: E402
from backend.aios import session_state as _ss  # noqa: E402
_st = _ss.empty(); _st["doc_lock"] = {"ref": "m365:x", "name": "WorkingOnTheBoundaries_PhilosophiesAndPracticesOfTheDesignProcess.pdf", "at": time.time()}
check("lock: naming another document starts a fresh search",
      agent.file_steps("What does the Rover design thesis say about the lander?", _st) == [])
check("lock: a plain follow-up keeps the open document",
      [s.args.get("cite") for s in agent.file_steps("What does it say about criteria?", _st)] == ["m365:x"])

print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
