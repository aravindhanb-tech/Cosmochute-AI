"""Skill loader for the OS runtime, reading the same Agent Skills files Claude Code uses
(.claude/skills/<name>/SKILL.md), with three-stage progressive disclosure:

  1. index     only `name: description` of model-invocable skills goes into the system prompt
  2. load      a skill's full SKILL.md body is loaded when the user types /skill-name, when the request clearly
               matches its description, or when the model calls skill__load
  3. scripts   deterministic helpers in <skill>/scripts/ run as Python; only their structured JSON output goes
               back into context

Policy (enforced here, not by the model):
  disable-model-invocation: true   never listed, never auto-matched, never loadable by the model: only /name
  allowed-tools                    entries that name OS tools (e.g. `calendar.*`, `github.list_prs`) restrict the
                                   tools offered while the skill is active; Claude Code entries (Read, Bash(...)) are
                                   ignored by the runtime
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
_STOP = {"the", "and", "for", "with", "from", "that", "this", "your", "you", "are", "into", "only", "use", "when", "what",
         "show", "about", "their", "they", "than", "then", "them", "any", "all", "can", "not", "never", "read", "live"}


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    model_invocable: bool
    allowed_tools: list[str]       # OS tool patterns only

    @property
    def scripts(self) -> list[str]:
        d = self.path.parent / "scripts"
        return sorted(p.name for p in d.glob("*.py")) if d.is_dir() else []


def skills_dir() -> Path:
    return Path(os.environ.get("COSMO_SKILLS_DIR") or ROOT / ".claude" / "skills")


def _frontmatter(text: str) -> tuple[dict[str, Any], str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if not m:
        return {}, text
    meta: dict[str, Any] = {}
    key = None
    for ln in m.group(1).splitlines():
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        if re.match(r"^\s+-\s+", ln) and key:          # block list item
            meta.setdefault(key, [])
            if isinstance(meta[key], list):
                meta[key].append(ln.split("-", 1)[1].strip().strip("'\""))
            continue
        km = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", ln)
        if not km:
            continue
        key, val = km.group(1), km.group(2).strip()
        if val == "":
            meta[key] = []
        elif val.startswith("[") and val.endswith("]"):
            meta[key] = [v.strip().strip("'\"") for v in val[1:-1].split(",") if v.strip()]
        elif val.lower() in ("true", "false"):
            meta[key] = val.lower() == "true"
        else:
            meta[key] = val.strip("'\"")
    return meta, m.group(2)


def _tools_list(v: Any) -> list[str]:
    items = v if isinstance(v, list) else re.split(r"[,\s]+(?![^()]*\))", str(v or ""))
    return [t.strip() for t in items if t.strip() and "." in t and "(" not in t]


_CACHE: dict[str, tuple[float, list[Skill]]] = {}


def all_skills() -> list[Skill]:
    d = skills_dir()
    files = sorted(d.glob("*/SKILL.md")) if d.is_dir() else []
    stamp = max((f.stat().st_mtime for f in files), default=0.0)
    hit = _CACHE.get(str(d))
    if hit and hit[0] == stamp:
        return hit[1]
    out = []
    for f in files:
        meta, body = _frontmatter(f.read_text("utf-8"))
        name = str(meta.get("name") or f.parent.name)
        if not re.match(r"^[a-z0-9-]{1,64}$", name):
            continue
        out.append(Skill(name, str(meta.get("description") or "")[:1024], body.strip(), f,
                         not bool(meta.get("disable-model-invocation")), _tools_list(meta.get("allowed-tools"))))
    _CACHE[str(d)] = (stamp, out)
    return out


def get(name: str) -> Skill | None:
    return next((s for s in all_skills() if s.name == name), None)


# ---------------------------------------------------------------- stage 1: index

def index_prompt() -> str:
    skills = [s for s in all_skills() if s.model_invocable]
    if not skills:
        return ""
    lines = ["SKILLS (call skill__load with a name to read its full instructions when the request matches):"]
    lines += [f"- {s.name}: {s.description[:240]}" for s in skills]
    return "\n".join(lines)


def tool_specs() -> list[dict[str, Any]]:
    names = [s.name for s in all_skills() if s.model_invocable]
    if not names:
        return []
    return [{"name": "skill__load", "description": "Load the full instructions of one listed skill.",
             "schema": {"type": "object", "properties": {"name": {"type": "string", "enum": names}}, "required": ["name"]}}]


def handle_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name != "skill.load":
        return {"error": f"Unknown skill operation {name}."}
    s = get(str(args.get("name") or ""))
    if not s:
        return {"error": "No such skill."}
    if not s.model_invocable:
        return {"error": f"The {s.name} skill can only be started by the user typing /{s.name}."}
    return {"skill": s.name, "instructions": s.body[:6000]}


# ---------------------------------------------------------------- stage 2: select

def invoked(q: str) -> tuple[Skill | None, str]:
    """`/skill-name rest of request` -> (skill, rest). Works for every skill, including user-only ones."""
    m = re.match(r"^\s*/([a-z0-9-]{1,64})\b\s*(.*)$", q or "", re.S)
    if not m:
        return None, q
    s = get(m.group(1))
    return (s, m.group(2).strip()) if s else (None, q)


def match(q: str) -> Skill | None:
    """The model-invocable skill whose description clearly matches the request (>= 2 shared keywords)."""
    words = {w for w in re.findall(r"[a-z]{3,}", (q or "").lower())} - _STOP
    best, score = None, 1
    for s in all_skills():
        if not s.model_invocable:
            continue
        desc = {w for w in re.findall(r"[a-z]{3,}", (s.name.replace("-", " ") + " " + s.description).lower())} - _STOP
        sc = len(words & desc)
        if sc > score:
            best, score = s, sc
    return best


# ---------------------------------------------------------------- stage 3: scripts

def run_script(skill: Skill, script: str, ctx: dict[str, Any] | None = None, in_process: bool = False,
               timeout: int = 120) -> dict[str, Any]:
    """Run <skill>/scripts/<script>. In-process mode calls its `run(ctx) -> dict` (needed when the script must use
    the signed-in request's delegated session); otherwise it runs isolated as `python -I script --json`."""
    if script not in skill.scripts:
        return {"ok": False, "error": f"{skill.name} has no script {script}"}
    path = skill.path.parent / "scripts" / script
    if in_process:
        spec = importlib.util.spec_from_file_location(f"cosmo_skill_{skill.name.replace('-', '_')}_{path.stem}", path)
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader
        spec.loader.exec_module(mod)
        if not hasattr(mod, "run"):
            return {"ok": False, "error": f"{script} has no run(ctx)"}
        out = mod.run(ctx or {})
        return out if isinstance(out, dict) else {"ok": False, "error": "script returned no JSON object"}
    p = subprocess.run([sys.executable, "-I", str(path), "--json"], cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
                       env={k: v for k, v in os.environ.items() if not k.endswith(("_TOKEN", "_SECRET", "_PASSWORD", "_KEY"))})
    try:
        return json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {"ok": False, "error": p.stderr[-300:]}
    except ValueError:
        return {"ok": False, "error": "script output was not JSON"}
