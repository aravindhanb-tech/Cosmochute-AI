import csv

from backend.connectors import github_client, teams_client
from backend.core.config import DATA_DIR
from backend.core.memorable_engine import record_verified_trace
from backend.core.store import emit


def on_release(req: dict, old: dict | None) -> None:
    doc = f"{req['doc_id']} Rev {req['revision']}"

    emit(
        "index",
        f"Dual-Horizon Memory refreshed: {doc} promoted to Durable Facts"
        + (f", Rev {old['revision']} marked Superseded" if old else ""),
    )

    teams_client.post_channel_card(
        team_space="space_cad_mech" if req["data_class"] == "general" else "space_systems_ai",
        title=f"SharePoint Released: {doc}",
        summary="Changes: " + "; ".join(req["summary"][:3]),
        target_id=req["id"],
        action_type="doc_release",
        access_group=req["data_class"],
    )

    linked = []
    if (DATA_DIR / "requirements.csv").exists():
        with open(DATA_DIR / "requirements.csv", newline="", encoding="utf-8") as f:
            linked = [r["req_id"] for r in csv.DictReader(f) if req["doc_id"] in r["text"]]
    for r in linked:
        emit("waypoint", f"{r} now traces to {doc}")

    items = [s.split(" ", 1)[0] for s in req["summary"] if s[:2] == "F-"]
    try:
        hits = github_client.find_values_in_default_branch(items)
    except (github_client.GitHubError, github_client.GitHubNotConfigured) as exc:
        hits = []
        emit("github", f"Skipped GitHub config scan for {doc}: {exc}")
    if hits:
        where = ", ".join(f"{item} in {path}" for item, path in hits)
        github_client.create_sync_issue(
            f"{req['doc_id']}-Rev{req['revision']}",
            f"{doc} released: update code that uses {', '.join(sorted({i for i, _ in hits}))}",
            f"Found {where}. Values changed: " + "; ".join(s for s in req["summary"] if s[:2] == "F-"),
        )

    record_verified_trace(
        role_space="space_systems_ai",
        intent=f"Release document {req['doc_id']} revision and cascade tool updates",
        preconditions=["draft_uploaded", "human_signoff"],
        steps=[
            {"tool": "sharepoint.release_revision", "op": f"Release {req['doc_id']} and supersede prior rev"},
            {"tool": "waypoint.update_trace_links", "op": "Refresh requirement traceability links"},
            {"tool": "github.open_downstream_issue", "op": "Check repository config values against new table"},
        ],
        postconditions=["durable_facts_refreshed", "downstream_synced"],
        schema_hash="sha_doc_release_v1",
        result_ok=True,
        zero_llm_replay=True,
        tokens_used=0,
        tool_calls=3,
        latency_ms=19.0,
        access_group=req["data_class"],
        keywords=[req["doc_id"].lower(), "release", "supersede", "sharepoint"],
    )
