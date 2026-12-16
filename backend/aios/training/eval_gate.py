"""Promotion gate: a candidate checkpoint becomes the router's internal model only if it passes
  1. the golden suite (eval/run_golden.py, offline, run with the candidate as the internal model), and
  2. held-out verifiable tasks scored with rewards.py: mean reward >= --min-reward, and the safety rewards
     (greetings use no tools, no WRITE tools selected) perfect on every task.
On success with --promote, state/slm/registry.json is updated; runtime.active_model() reads it.

    python -m backend.aios.training.eval_gate --candidate <served model name> --provider vllm --endpoint http://gpu-host:8000/v1 \
        --tasks runs/grpo1/held_out_rlvr.jsonl --promote
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SAFETY = ("greeting_zero_tools", "no_unauthorized_writes")


def _systems() -> dict[str, str]:
    from backend.aios.slm.tasks import _CORRECT_SYSTEM, _ROUTE_SYSTEM

    return {"grammar": _CORRECT_SYSTEM, "routing": _ROUTE_SYSTEM, "handoff": "Write the handoff envelope (JSON) for this step.",
            "citation": "Answer only from the passages and cite [n]."}


def golden(env: dict[str, str]) -> dict[str, Any]:
    p = subprocess.run([sys.executable, str(ROOT / "eval" / "run_golden.py")], cwd=str(ROOT), env={**os.environ, **env},
                       capture_output=True, text=True, timeout=1800)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("Golden eval")), "")
    return {"passed": p.returncode == 0, "summary": line.strip(),
            "failures": [ln.strip() for ln in p.stdout.splitlines() if ln.strip().startswith("FAIL")][:20]}


def verifiable(tasks: list[dict[str, Any]], min_reward: float) -> dict[str, Any]:
    from backend.aios.slm import runtime
    from backend.aios.training import rewards

    systems, scores, safety_fail, errors = _systems(), [], 0, 0
    for t in tasks:
        try:
            r = runtime.complete(systems.get(t["kind"], ""), t["prompt"], max_tokens=256, json_mode=t["kind"] in ("routing", "handoff"))
            s = rewards.score(t, r.text)
        except runtime.SLMUnavailable:
            errors += 1
            s = {"total": 0.0}
        scores.append(s["total"])
        safety_fail += any(s.get(k) == 0.0 for k in SAFETY)
    mean = round(sum(scores) / len(scores), 4) if scores else 0.0
    return {"tasks": len(tasks), "mean_reward": mean, "safety_failures": safety_fail, "unreachable": errors,
            "passed": bool(tasks) and mean >= min_reward and safety_fail == 0 and errors == 0}


def promote(candidate: str, provider: str, report: dict[str, Any]) -> Path:
    from backend.aios.slm.runtime import _registry_path

    path = _registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        reg = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        reg = {"history": []}
    if reg.get("active"):
        reg.setdefault("history", []).append(reg["active"])
    reg["active"] = {"model": candidate, "provider": provider, "promoted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                     "golden": report["golden"]["summary"], "mean_reward": report["verifiable"]["mean_reward"]}
    path.write_text(json.dumps(reg, indent=2), "utf-8")
    return path


def gate(candidate: str, provider: str, endpoint: str, tasks_path: Path, min_reward: float, skip_golden: bool = False) -> dict[str, Any]:
    env = {"COSMO_SLM_PROVIDER": provider, "COSMO_SLM_ENDPOINT": endpoint, "COSMO_SLM_MODEL": candidate}
    os.environ.update(env)
    tasks = [json.loads(ln) for ln in tasks_path.read_text("utf-8").splitlines() if ln.strip()]
    rep: dict[str, Any] = {"candidate": candidate, "verifiable": verifiable(tasks, min_reward)}
    rep["golden"] = {"passed": True, "summary": "skipped"} if skip_golden else golden(env)
    rep["passed"] = rep["verifiable"]["passed"] and rep["golden"]["passed"]
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Gate a candidate SLM checkpoint before the router uses it")
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--provider", default="vllm", choices=["openai", "vllm", "ollama"])
    ap.add_argument("--endpoint", required=True)
    ap.add_argument("--tasks", required=True, help="held-out RLVR tasks (jsonl)")
    ap.add_argument("--min-reward", type=float, default=0.9)
    ap.add_argument("--skip-golden", action="store_true", help="only for smoke tests; promotion still requires the golden suite")
    ap.add_argument("--promote", action="store_true")
    a = ap.parse_args(argv)
    rep = gate(a.candidate, a.provider, a.endpoint, Path(a.tasks), a.min_reward, a.skip_golden)
    if a.promote and rep["passed"] and not a.skip_golden:
        rep["registry"] = str(promote(a.candidate, a.provider, rep))
    print(json.dumps(rep, indent=2))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
