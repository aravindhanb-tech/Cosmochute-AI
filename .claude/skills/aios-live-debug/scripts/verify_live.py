"""Verify the live AI path end to end.

In the app (/aios-live-debug): the backend calls run(ctx) inside the signed-in request, so the delegated
Microsoft session, GitHub and GitLab credentials are the real ones.
From a terminal: calls the running API with your session token from COSMO_EVAL_TOKEN (never printed):
    python .claude/skills/aios-live-debug/scripts/verify_live.py --base http://localhost:8010
Exit code 0 when every check passes.
"""
import json
import os
import sys
import urllib.error
import urllib.request


def run(ctx):
    from backend.aios.agent_skills import diagnostics

    return diagnostics.verify(ctx["actor_id"], ctx["principal"], roundtrip=ctx.get("roundtrip", True), client=ctx.get("client"))


def main(argv):
    base = "http://localhost:8010"
    if "--base" in argv:
        base = argv[argv.index("--base") + 1]
    tok = os.environ.get("COSMO_EVAL_TOKEN", "")
    if not tok:
        print(json.dumps({"ok": False, "error": "Set COSMO_EVAL_TOKEN to your signed-in session token, or run /aios-live-debug in the chat."}))
        return 1
    req = urllib.request.Request(base.rstrip("/") + "/api/aios/diagnostics/live", headers={"authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            rep = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(json.dumps({"ok": False, "error": f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}"}))
        return 1
    except urllib.error.URLError as e:
        print(json.dumps({"ok": False, "error": f"API not reachable at {base}: {e.reason}"}))
        return 1
    if "--json" in argv:
        print(json.dumps(rep))
    else:
        for c in rep.get("checks", []):
            print(f"{'PASS' if c['ok'] else 'FAIL'}  {c['check']:<18} {c['detail']}")
            if c.get("answer_preview"):
                print(f"      answer: {c['answer_preview']}")
        print("ALL CHECKS PASSED" if rep.get("ok") else "SOME CHECKS FAILED")
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
