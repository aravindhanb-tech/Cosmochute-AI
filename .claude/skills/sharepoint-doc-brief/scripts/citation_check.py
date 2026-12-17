"""Check that every [n] in an answer refers to a provided citation (deterministic).

CLI:     python citation_check.py --json "answer text [1]" 1 2
Runtime: run({"answer": "...", "allowed": [1, 2]}) -> {"ok", "used", "invalid"}
"""
import json
import re
import sys


def run(ctx):
    used = sorted({int(n) for n in re.findall(r"\[(\d+)\]", str(ctx.get("answer") or ""))})
    allowed = {int(a) for a in ctx.get("allowed") or []}
    invalid = [n for n in used if n not in allowed]
    refusal = bool(re.search(r"NOT IN SOURCES|I don'?t know", str(ctx.get("answer") or ""), re.I))
    return {"ok": (bool(used) and not invalid) or (refusal and not used), "used": used, "invalid": invalid, "refusal": refusal}


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if x != "--json"]
    print(json.dumps(run({"answer": a[0] if a else "", "allowed": a[1:]})))
