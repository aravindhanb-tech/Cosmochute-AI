"""GitLab connector: protected main, CODEOWNERS, CI checks, and downstream config issues."""
import fnmatch
import re
from typing import Any

from backend.core.store import append_audit, emit, load, now, save, user

CODEOWNERS = [
    ("config/*", "role_3d_cad"),
    ("flight/*", "role_systems_ai"),
    ("platform/*", "role_systems_ai"),
    (".gitlab-ci.yml", "role_ceo"),
]

SECRET_RE = re.compile(r"(api[_-]?key|password|secret)\s*[:=]\s*\S+|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY", re.I)
REQ_LINK_RE = re.compile(r"(?:KR-[A-Z]+-\d{3}|REQ-\d{3})")


def init_repo() -> None:
    save(
        "repo",
        {
            "config/torque_table.yaml": "# assembly check limits (Nm), from KR-ICD-MECH-001\nF-15: 5.5\nF-22: 10.0\nF-24: 3.5\nF-25: 6.0\n",
            "config/housing_limits.yaml": "# governed by WayPoint REQ-089\nbaseline_mass_g: 1800.0\nmax_mass_g: 1825.0\nmin_thermal_margin_c: 5.0\n",
            "flight/nav_limits.yaml": "max_speed_cm_s: 8\nobstacle_height_cm: 20\n",
            "platform/assistant_config.yaml": "released_only: true\nzero_llm_replay: true\nbedrock_private_link: true\n",
            ".gitlab-ci.yml": "stages: [test, secret-scan, requirement-link]\n",
        },
    )
    save("mrs", [])
    save("issues", [])


def repo() -> dict[str, str]:
    return load("repo", {})


def owners_for(paths: list[str] | dict[str, str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        for pattern, owner in CODEOWNERS:
            if fnmatch.fnmatch(p, pattern) and owner not in out:
                out.append(owner)
    return out


def ci(changes: dict[str, str], description: str) -> list[dict[str, Any]]:
    checks = []
    leaked = [p for p, c in changes.items() if SECRET_RE.search(c)]
    checks.append({"name": "secret-scan", "ok": not leaked, "detail": f"secret found in {', '.join(leaked)}" if leaked else "no secrets"})
    bad = []
    for p, c in changes.items():
        if p.endswith(".yaml") and p.startswith("config/"):
            for line in c.splitlines():
                if line.strip() and not line.startswith("#") and not re.fullmatch(r"[\w-]+:\s*-?\d+(\.\d+)?", line.strip()):
                    bad.append(f"{p}: '{line.strip()}'")
    checks.append({"name": "config-format", "ok": not bad, "detail": "; ".join(bad) or "all values numeric"})
    linked = REQ_LINK_RE.findall(description)
    checks.append(
        {
            "name": "requirement-link",
            "ok": bool(linked),
            "detail": f"links {', '.join(sorted(set(linked)))}" if linked else "add requirement ID (e.g. KR-MECH-005 or REQ-089)",
        }
    )
    return checks


def push_main(user_id: str) -> dict[str, Any]:
    actor = user(user_id)
    append_audit(user_id, actor.get("team_space", "default"), "git_push_main", "gitlab:main", "DENY", "Protected branch main rejected direct push")
    emit("gitlab", f"REJECTED: {actor['name']} tried to push directly to protected branch main. Open a merge request instead.")
    return {"ok": False, "message": "main is protected: nobody can push to it directly. Open a merge request."}


def create_mr(author: str, branch: str, title: str, description: str, changes: dict[str, str]) -> dict[str, Any]:
    if not changes:
        raise ValueError("Change at least one file")
    unknown = [p for p in changes if p not in repo()]
    if unknown:
        raise ValueError(f"Unknown file(s): {', '.join(unknown)}")
    mrs = load("mrs", [])
    approvers = [o for o in owners_for(list(changes.keys())) if o != author] or [
        "role_systems_ai" if author != "role_systems_ai" else "role_ceo"
    ]
    mr = {
        "id": f"!{len(mrs) + 1}",
        "author": author,
        "branch": branch or "feature",
        "title": title,
        "description": description,
        "changes": changes,
        "created": now(),
        "checks": ci(changes, description),
        "approvals": {a: None for a in approvers},
        "status": "Open",
    }
    mrs.append(mr)
    save("mrs", mrs)
    ok = all(c["ok"] for c in mr["checks"])
    emit(
        "gitlab",
        f"MR {mr['id']} opened by {user(author)['name']}: {title}. CI {'passed' if ok else 'FAILED'}. "
        f"Needs approval from {', '.join(user(a)['name'] for a in approvers)} (CODEOWNERS)",
    )
    return mr


def approve_mr(user_id: str, mr_id: str) -> dict[str, Any]:
    mrs = load("mrs", [])
    mr = next(m for m in mrs if m["id"] == mr_id)
    if user_id == mr["author"]:
        raise PermissionError("You cannot approve your own merge request")
    if user_id not in mr["approvals"]:
        raise PermissionError("You are not a code owner for these files")
    mr["approvals"][user_id] = now()
    save("mrs", mrs)
    emit("gitlab", f"MR {mr_id} approved by {user(user_id)['name']}")
    return mr


def merge(user_id: str, mr_id: str) -> dict[str, Any]:
    mrs = load("mrs", [])
    mr = next(m for m in mrs if m["id"] == mr_id)
    if mr["status"] != "Open":
        raise ValueError("Already merged")
    if not all(c["ok"] for c in mr["checks"]):
        raise ValueError("CI checks must pass before merging")
    missing = [user(a)["name"] for a, t in mr["approvals"].items() if not t]
    if missing:
        raise ValueError(f"Waiting for approval from {', '.join(missing)}")
    r = repo()
    r.update(mr["changes"])
    save("repo", r)
    mr["status"] = "Merged"
    save("mrs", mrs)
    emit("gitlab", f"MR {mr_id} merged into main by {user(user_id)['name']}")
    return mr


def find_in_main(items: list[str]) -> list[tuple[str, str]]:
    hits = []
    for path, content in repo().items():
        for item in items:
            if re.search(rf"^{re.escape(item)}\s*:", content, re.M):
                hits.append((item, path))
    return hits


def open_issue(title: str, body: str) -> dict[str, Any]:
    issues = load("issues", [])
    issue = {"id": f"#{len(issues) + 1}", "title": title, "body": body, "created": now()}
    issues.append(issue)
    save("issues", issues)
    emit("gitlab", f"Issue {issue['id']} opened automatically: {title}")
    return issue
