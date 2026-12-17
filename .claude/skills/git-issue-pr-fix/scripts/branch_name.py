"""Deterministic isolated fix-branch name: cosmo-fix/<issue>-<slug> (never a protected branch).

CLI:     python branch_name.py --json 42 "Heater loop overshoots"
Runtime: run({"issue": 42, "title": "..."}) -> {"ok", "branch"}
"""
import json
import re
import sys

PREFIX = "cosmo-fix/"


def run(ctx):
    slug = re.sub(r"[^a-z0-9]+", "-", str(ctx.get("title") or "").lower()).strip("-")[:40].strip("-") or "fix"
    issue = str(ctx.get("issue") or "").strip("#! ")
    return {"ok": True, "branch": PREFIX + (f"{issue}-" if issue.isdigit() else "") + slug}


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if x != "--json"]
    print(json.dumps(run({"issue": a[0] if a else "", "title": " ".join(a[1:])})))
