"""What may be spoken aloud. Answers go to the screen in full; speakers get a short, safe line.

Never spoken: anything from restricted / export-controlled sources, sensitive numbers (money, long digit
runs, account- or phone-like numbers), diffs and code, and long technical text. In those cases the
assistant speaks a brief summary and says the details are on screen. A change waiting for approval is
announced as waiting: voice never says something was done that still needs an on-screen approval.
"""

from __future__ import annotations

import re
from typing import Any

MAX_SPOKEN = 220
_MONEY = re.compile(r"(?:[$€£₹]\s?\d|\b\d[\d,.]*\s?(?:usd|eur|gbp|inr|dollars|euros|rupees|k|m)\b)", re.I)
_LONGNUM = re.compile(r"\b\d[\d\s-]{5,}\d\b")
_DIFF = re.compile(r"(?:^|\n)(?:@@ |diff --git|```|<<<<<<<|>>>>>>>)")
_PLUS, _MINUS = re.compile(r"^\+(?!\+)", re.M), re.compile(r"^-(?!-)", re.M)
_MD = [(re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"), (re.compile(r"[*_`#>]+"), ""), (re.compile(r"^\s*[-•]\s+", re.M), ""), (re.compile(r"https?://\S+"), "a link"),
       (re.compile(r"\s+"), " ")]
_LOCAL_ONLY = {"restricted", "export_controlled", "itar", "ear", "vendor_pricing", "confidential"}


def _plain(text: str) -> str:
    t = text or ""
    for rx, rep in _MD:
        t = rx.sub(rep, t)
    return t.strip()


def speakable(res: dict[str, Any]) -> dict[str, Any]:
    answer = str(res.get("answer") or "")
    reasons: list[str] = []
    classes = {str(c).lower() for c in res.get("data_classes") or []}
    if classes & _LOCAL_ONLY or res.get("restricted"):
        reasons.append("restricted")
    if _MONEY.search(answer) or _LONGNUM.search(answer):
        reasons.append("sensitive_numbers")
    if _DIFF.search(answer) or (len(_PLUS.findall(answer)) >= 2 and len(_MINUS.findall(answer)) >= 1):
        reasons.append("diff_or_code")
    action = res.get("os_action") or {}
    if action.get("status") == "approval_required":
        return {"say": "I've prepared that change. Please review and approve it on your screen.", "screen_only": True,
                "reasons": reasons + ["needs_screen_approval"]}
    first = next((ln for ln in answer.splitlines() if _plain(ln)), "")
    lines = [ln for ln in answer.splitlines() if ln.strip()]
    if "restricted" in reasons:
        say = "I found an answer from a restricted source. It's on your screen only."
    elif reasons:
        say = _plain(_LONGNUM.sub("a number", _MONEY.sub("an amount", first)))[:160].rstrip(" ,;:") + ". The details are on your screen."
    elif len(_plain(answer)) > MAX_SPOKEN or len(lines) > 3:
        reasons.append("long")
        say = _plain(first)[:160].rstrip(" ,;:") + ". The rest is on your screen."
    else:
        say = _plain(answer)
    return {"say": say, "screen_only": bool(reasons), "reasons": reasons}
