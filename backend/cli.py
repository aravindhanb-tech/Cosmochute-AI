import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.connectors import waypoint  
from backend.core import benchmarks, planner_harness, store  


def _print_result(res: dict) -> None:
    print(f"\n[{res.get('mode', 'ok')}] recall={res.get('recall_ms', 0)}ms tier={res.get('tier_hit', '-')} tokens={res.get('tokens_used', 0)}")
    if res.get("chained_plan"):
        print("Chained Plan: " + " -> ".join(p["proc_id"] for p in res["chained_plan"]))
    print("\n" + res.get("answer", ""))
    if res.get("sources"):
        print("\nSources:")
        for idx, src in enumerate(res["sources"], 1):
            print(f"  [{idx}] {src}")


def main() -> None:
    store.ensure_initialized()
    p = argparse.ArgumentParser(description="Company AI Agentic OS CLI")
    p.add_argument("--role", default=None, help="Principal id (default: the signed-in principal in data/users.json)")
    p.add_argument("--ask", help="Run one Ask Mode query and exit")
    p.add_argument("--json", action="store_true", help="Print JSON output")
    args = p.parse_args()
    args.role = args.role or store.primary_role_id()

    if args.ask:
        res = planner_harness.run_ask_mode(args.role, args.ask)
        print(json.dumps(res, indent=2) if args.json else "")
        if not args.json:
            _print_result(res)
        return

    status = planner_harness.cli_prompt_status(args.role)
    print(f"Agentic OS CLI | Role: {status['actor']['name']} | Provider: {status['llm_provider']}")
    print("Commands: <question> | critic <file.step> | diff <CR-ID> | approve <CR-ID> | benchmarks | exit")
    while True:
        try:
            line = input("\nos> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line or line.lower() in ("exit", "quit", "q"):
            return
        if line.startswith("critic "):
            path = Path(line.split(None, 1)[1].strip())
            print(json.dumps(planner_harness.run_continuous_critic(args.role, "cad_upload", path.name, path.read_text("utf-8")), indent=2))
        elif line.startswith("diff "):
            cr_id = line.split(None, 1)[1].strip()
            print(json.dumps(waypoint.inspect_change_request(args.role, cr_id), indent=2))
        elif line.startswith("approve "):
            cr_id = line.split(None, 1)[1].strip()
            print(json.dumps(waypoint.decide_change_request(args.role, cr_id, "approve", "Approved from CLI"), indent=2))
        elif line == "benchmarks":
            print(json.dumps(benchmarks.run_all_benchmarks(), indent=2))
        else:
            _print_result(planner_harness.run_ask_mode(args.role, line))


if __name__ == "__main__":
    main()
