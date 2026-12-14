"""Comprehensive end-to-end verification of the unified Company AI Agentic OS."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.connectors import gitflow, gitlab_client, mcp_server, sharepoint_client, teams_client, waypoint, waypoint_client, workflow  # noqa: E402
from backend.core import auth, auth_policy, automations, bedrock_reasoner, benchmarks, briefing, chats, document_inspector, dual_memory, memorable_engine, planner_harness, store, tools  # noqa: E402
from backend.core.config import SAMPLES_DIR, STATE_DIR  # noqa: E402
from backend.qa.readers import read_document  # noqa: E402


def main() -> None:
    store.reset()

    # 0b. Verify persistent chat history CRUD (create, rename, pin, delete)
    c1 = chats.create_session("role_systems_ai", "Test thread", [{"who": "me", "text": "hello"}])
    c1 = chats.update_session("role_systems_ai", c1["session_id"], title="Renamed thread", pinned=True)
    listed = chats.list_sessions("role_systems_ai")
    assert any(x["session_id"] == c1["session_id"] and x["title"] == "Renamed thread" and x["pinned"] for x in listed)
    chats.delete_session("role_systems_ai", c1["session_id"])
    assert not any(x["session_id"] == c1["session_id"] for x in chats.list_sessions("role_systems_ai"))

    # 0. Verify all 7 role accounts in DB & fail-closed credential checks
    roles_dir = auth.public_role_directory()
    assert len(roles_dir) == 7
    assert all("passcode" not in r for r in roles_dir), "Public role directory must not expose passcodes"
    demo_creds = [
        ("ai@cosmochute.com", "ai123", "role_systems_ai"),
        ("system1@cosmochute.com", "system123", "role_3d_cad"),
        ("system2@cosmochute.com", "system123", "role_system2"),
        ("system3@cosmochute.com", "system123", "role_system3"),
        ("ceo@cosmochute.com", "ceo123", "role_ceo"),
        ("cto@cosmochute.com", "cto123", "role_cto"),
        ("coo@cosmochute.com", "coo123", "role_coo"),
    ]
    for email, code, uid in demo_creds:
        res = auth.login(email, code)
        assert res["ok"] and auth.verify_token(res["token"])["sub"] == uid
    try:
        auth.login("system3@cosmochute.com", "WRONG-PASS")
        raise AssertionError("Expected wrong passcode to fail closed")
    except PermissionError:
        pass

    # 1. Memorable Graph, Tracked Parameters & Bedrock Gateway verification
    graph = memorable_engine.graph_snapshot(["general", "cad", "engineering", "systems"])
    assert graph["stats"]["active_procedures"] >= 5
    assert graph["stats"]["pruned_hub_artifacts"] >= 1, "Expected >15% hub artifact to be pruned"
    assert graph["stats"]["pruned_edges"] >= 1
    gw = bedrock_reasoner.gateway_status()
    assert gw["zero_data_retention"] is True and gw["policy_gate_enforced"] is True
    params = store.list_tracked_parameters(["general"])
    assert any(p["param_id"] == "PRM-HSG-MASS" and p["current_value"] == 1800.0 for p in params)

    # 2. Engineering Intern scoped lookup + Claude Code trace + Document Inspector RBAC
    intern_ok = planner_harness.run_ask_mode("role_intern", "What torque for wheel hub bolts?", use_llm=False)
    assert "3.5" in intern_ok["answer"] and intern_ok["zero_llm_replay"] is True
    assert intern_ok["recall_ms"] < 60.0
    assert len(intern_ok.get("tool_steps", [])) >= 3

    doc_allowed = document_inspector.inspect_source("role_intern", "KR-ICD-MECH-001 Rev C s5 Fastener torque table, F-24")
    assert doc_allowed["allowed"] is True and doc_allowed["preview"]["mode"] == "pdf_native"

    doc_denied = document_inspector.inspect_source("role_intern", "KR-PLD-SPEC-007 Rev A")
    assert doc_denied["allowed"] is False and "CEO / Leadership" in doc_denied["fallback_owner"]

    intern_vendor = planner_harness.run_ask_mode("role_intern", "What is the vendor pricing for housing CNC machining?", use_llm=False)
    assert intern_vendor["type"] == "blocked_fallback"
    assert "CEO / Leadership" in intern_vendor["answer"]
    assert "14,800" not in intern_vendor["answer"]

    intern_orchid = planner_harness.run_ask_mode("role_intern", "What is the ORCHID payload mass allocation?", use_llm=False)
    assert "3.2" not in intern_orchid["answer"] and "I don't know" in intern_orchid["answer"]

    # 3. 3D CAD Engineer uploads Housing_v4.step -> EventBridge detects drift -> CR-302 Pre-Staged
    critic = planner_harness.run_continuous_critic("role_3d_cad", "cad_upload", "Housing_v4.step")
    assert critic["drift_detected"] is True
    assert critic["mass_drift_g"] == 45.0
    assert critic["thermal_gap_c"] == -2.5
    assert critic["staged_cr"]["cr_id"] == "CR-302"

    # 4. Two-step human governance on CR-302 (cannot approve without inspecting diff!)
    try:
        waypoint.decide_change_request("role_systems_ai", "CR-302", "approve")
        raise AssertionError("Should have blocked approval before diff inspection")
    except ValueError:
        pass

    waypoint.inspect_change_request("role_systems_ai", "CR-302")
    committed = waypoint.decide_change_request("role_systems_ai", "CR-302", "approve", "Thermal pad added")
    assert committed["status"] == "Committed"

    # 5. CEO Executive Brief
    ceo_brief = planner_harness.run_ask_mode("role_ceo", "Summarize active milestones and design freeze blockers", use_llm=False)
    assert "Executive Milestone & Drift Brief" in ceo_brief["answer"]
    assert ceo_brief["zero_llm_replay"] is True

    # 6. SharePoint 3-stage document release (Rev D) + GitLab MR/CI checks
    rev_d_bytes = (SAMPLES_DIR / "KR-ICD-MECH-001_RevD.docx").read_bytes()
    apr = workflow.submit("role_3d_cad", "KR-ICD-MECH-001_RevD.docx", rev_d_bytes, "KR-ICD-MECH-001", "D", "general")
    workflow.decide("role_3d_cad", apr["id"], "approve")
    workflow.decide("role_systems_ai", apr["id"], "approve")
    released = workflow.decide("role_ceo", apr["id"], "approve")
    assert released["status"] == "Released"

    assert gitflow.push_main("role_3d_cad")["ok"] is False
    bad_mr = gitflow.create_mr(
        "role_3d_cad",
        "bad-secret",
        "Bad MR",
        "No req link",
        {"config/torque_table.yaml": "api_key = secret123\n"},
    )
    assert any(not c["ok"] for c in bad_mr["checks"])

    # 7. MCP JSON-RPC tool invocation
    mcp_init = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert mcp_init["result"]["serverInfo"]["name"] == "cosmochute-agentic-os-mcp"
    mcp_recall = mcp_server.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "recall_procedure_graph", "arguments": {"actor_id": "role_systems_ai", "query": "Housing_v4.step REQ-089"}},
        }
    )
    assert mcp_recall["result"]["structuredContent"]["recall_ms"] < 60.0

    # 8. Dual-Horizon Memory quarantine & 4 Cloud Benchmarks
    dual = dual_memory.dual_memory_snapshot(["general"])
    assert len(dual["durable_facts"]["quarantined_injections"]) >= 1

    bm = benchmarks.run_all_benchmarks()
    assert bm["token_savings_pct"] >= 90.0
    assert bm["tool_savings_pct"] >= 40.0
    assert bm["zero_llm_replay_pct"] == 100.0
    assert bm["plan_accuracy_pct"] == 100.0
    assert bm["rbac_exposure_count"] == 0
    assert bm["audit_chain_verified"] is True

    # 9. Phase 1 Live Connector Clients, Strict Bearer Mode, Webhooks, Idempotency & XLSX Parser
    import os
    import zipfile
    os.environ["DEV_MOCK_AUTH"] = "false"
    try:
        auth_policy.resolve_actor_from_request({}, explicit_actor="role_ceo")
        raise AssertionError("Expected DEV_MOCK_AUTH=false to reject bare ?user override without Bearer token")
    except PermissionError:
        pass
    ai_login = auth.login("ai@cosmochute.com", "ai123")
    assert auth_policy.resolve_actor_from_request({"Authorization": f"Bearer {ai_login['token']}"}, explicit_actor="role_ceo") == "role_systems_ai"
    os.environ["DEV_MOCK_AUTH"] = "true"

    # Graph validationToken handshake + duplicate webhook deduplication
    vcode, vtype, vbody = sharepoint_client.handle_graph_webhook({"validationToken": "verify-me-2026"}, b"")
    assert vcode == 200 and vtype == "text/plain" and vbody == "verify-me-2026"
    note_raw = json.dumps({"value": [{"subscriptionId": "sub-1", "changeType": "updated", "resource": "drives/d1/items/Housing_v4.step"}]}).encode("utf-8")
    _, _, g1 = sharepoint_client.handle_graph_webhook({}, note_raw)
    _, _, g2 = sharepoint_client.handle_graph_webhook({}, note_raw)
    assert g1["results"][0]["deduplicated"] is False and g2["results"][0]["deduplicated"] is True

    # GitLab idempotent issue creation & webhook deduplication
    gi1 = gitlab_client.create_sync_issue("CR-IDEMP-99", "Sync IDEMP", "Test idempotency")
    gi2 = gitlab_client.create_sync_issue("CR-IDEMP-99", "Sync IDEMP", "Test idempotency")
    assert gi1["deduplicated"] is False and gi2["deduplicated"] is True
    gl_raw = json.dumps({"object_kind": "merge_request", "object_attributes": {"iid": 42, "state": "opened", "updated_at": "2026-12-11T12:00:00Z", "title": "Update limits"}}).encode("utf-8")
    assert gitlab_client.handle_webhook({}, gl_raw)["deduplicated"] is False
    assert gitlab_client.handle_webhook({}, gl_raw)["deduplicated"] is True

    # Teams DM isolation check
    try:
        teams_client.handle_action_callback({"Authorization": f"Bearer {ai_login['token']}"}, {"chatType": "oneOnOne", "verb": "approve", "id": "CR-302"})
        raise AssertionError("Private 1:1 DM callbacks must be rejected")
    except PermissionError:
        pass

    # WayPoint webhook ingestion + deduplication
    wp_raw = json.dumps({"event_id": "wp-ev-100", "req_id": "REQ-089", "event_type": "requirement_updated"}).encode("utf-8")
    assert waypoint_client.handle_webhook({}, wp_raw)["deduplicated"] is False
    assert waypoint_client.handle_webhook({}, wp_raw)["deduplicated"] is True

    # Stdlib XLSX parser check
    xlsx_path = STATE_DIR / "test_spec.xlsx"
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr("xl/worksheets/sheet1.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Param</t></is></c><c r="B1" t="inlineStr"><is><t>Limit</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>HousingMass</t></is></c><c r="B2" t="inlineStr"><is><t>1825g</t></is></c></row>'
            '</sheetData></worksheet>'
        ))
    xls_passages, _ = read_document(xlsx_path)
    assert any("HousingMass" in p["text"] and "1825g" in p["text"] for p in xls_passages)

    # Custom tool add & workflow execution
    added = tools.add_custom_tool("role_systems_ai", "Confluence Specs", "Engineering Docs")
    assert any(t["name"] == "Confluence Specs" and t["connected"] for t in added)
    assert all(len(t.get("options", [])) >= 3 for t in added if t.get("builtin"))
    wfs = automations.list_workflows("role_systems_ai")
    assert len(wfs) >= 3 and automations.run_workflow("role_systems_ai", wfs[0]["workflow_id"])["ok"] is True

    # Proactive Morning Briefing & Calendar Meeting RBAC
    ai_brief = briefing.build_morning_brief("role_systems_ai")
    assert ai_brief["connected_count"] >= 4 and len(ai_brief["meetings"]) >= 1
    assert len(ai_brief["action_items"]) >= 1
    sys3_brief = briefing.build_morning_brief("role_system3")
    sys3_meetings_txt = json.dumps(sys3_brief["meetings"])
    assert "ORCHID" not in sys3_meetings_txt and "CNC Machining" not in sys3_meetings_txt
    ceo_brief = briefing.build_morning_brief("role_ceo")
    ceo_meetings_txt = json.dumps(ceo_brief["meetings"])
    assert "ORCHID" in ceo_meetings_txt and "Vendor" in ceo_meetings_txt

    # 4-Layer Memorable Architecture + >=60% AWS Bedrock Token Savings + 24/7 Call Booking
    layers = memorable_engine.four_layer_snapshot(["general", "cad", "engineering", "systems"])
    assert layers["layer1_traces"]["session_count"] >= 3
    assert layers["layer2_synthesis"]["dead_ends_removed_total"] >= 1
    assert len(layers["layer3_graph"]["composed_skills"]) >= 2
    assert layers["layer4_retrieval"]["token_savings_pct"] >= 60.0
    assert layers["layer4_retrieval"]["target_met"] is True
    assert layers["gstack_hooks"]["pointer_compression_pct"] >= 95.0
    assert layers["quartermaster_harness"]["tool_call_reduction_pct"] >= 35.0
    assert layers["quartermaster_harness"]["multiplayer_cross_role_shares"] >= 1

    # gstack Pre-Prompt Hook (/v1/recall) + SessionEnd Hook (/v1/extract) + Multiplayer Cross-Role Share
    hook_recall = memorable_engine.pre_prompt_hook_recall(
        "What torque for wheel hub bolts F-24?",
        "role_system2",
        ("general", "cad", "engineering"),
        max_pointer_tokens=293,
    )
    assert hook_recall["pointer_tokens"] <= 293
    assert hook_recall["compression_pct"] >= 95.0
    assert hook_recall["shared_from_role"] != ""

    extracted = memorable_engine.session_end_hook_extract(
        prompt="Verify custom telemetry margin procedure",
        raw_calls=[
            {"tool": "ms_graph.search", "command": "SCAN wrong folder", "result": "Dead end", "status": "dead_end", "duration_ms": 12.0},
            {"tool": "waypoint.fetch_requirement", "command": "GET REQ-089", "result": "Mass=1800g", "status": "ok", "duration_ms": 4.2},
        ],
        actor_id="role_3d_cad",
        role_space="space_3d_cad",
        recovered_from_miss=True,
    )
    assert extracted["ok"] is True and extracted["dead_ends_removed"] == 1 and extracted["promoted_proc_id"].startswith("PROC-")

    # Quartermaster Initial-Miss Continuity Recovery (paraphrased parameter query)
    qm_res = planner_harness.run_ask_mode("role_systems_ai", "Check housing_mass_budget prm-hsg-mass status right now", use_llm=False)
    assert qm_res["recovered_from_miss"] is True and "PRM-HSG-MASS" in qm_res["answer"]

    booked = briefing.book_calendar_call("role_systems_ai", "24/7 Thermal Contingency Sync", "10:30 PM", "All-Day / Night")
    assert booked["ok"] is True and booked["meeting"]["auto_prepared"] is True
    updated_brief = briefing.build_always_on_brief("role_systems_ai")
    assert any(m["title"] == "24/7 Thermal Contingency Sync" for m in updated_brief["meetings"])
    assert updated_brief["memory_stats"]["token_savings_pct"] >= 60.0

    # 7-User @Directory + Released-By Attribution + Direct In-App Word Editor (.docx) & Fail-Closed RBAC
    handles = {u["handle"] for u in roles_dir}
    assert handles == {"@ai", "@system1", "@system2", "@system3", "@ceo", "@cto", "@coo"}
    reg_docs = workflow.register()
    assert all(d.get("released_by_handle", "").startswith("@") for d in reg_docs)
    word_pwr = workflow.read_word_content("role_systems_ai", "KR-TN-PWR-003", "A")
    assert "Power Budget Technical Note" in word_pwr["title"] and word_pwr["released_by_handle"] == "@system2"
    try:
        workflow.read_word_content("role_system3", "KR-PLD-SPEC-007", "A")
        raise AssertionError("Restricted document must not open in Word Editor for role_system3")
    except PermissionError:
        pass
    saved_word = workflow.save_word_document(
        "role_3d_cad",
        "KR-ICD-MECH-002",
        "A",
        "Bracket Torque Note",
        "Verified hub bracket bolts tightened to 4.2 Nm.",
        data_class="general",
        route_approval=False,
        mentioned_handles=["@ai", "@ceo"],
    )
    assert saved_word["ok"] is True and "@system1" in saved_word["released_by"]
    read_back = workflow.read_word_content("role_systems_ai", "KR-ICD-MECH-002", "A")
    assert "4.2 Nm" in read_back["body_text"] and read_back["released_by_handle"] == "@system1"

    # Phase 1 Model Router, 3 Special States (dont_know / access_restricted / draft_action), & Feedback Log
    assert bedrock_reasoner.route_model_by_data_class("restricted")["badge_label"].startswith("Local model")
    assert bedrock_reasoner.route_model_by_data_class("general", use_cloud=True)["badge_label"].startswith("Cloud model")
    dk = planner_harness.run_ask_mode("role_3d_cad", "What is the launch fairing radiation clearance?", use_llm=False)
    assert dk["special_state"] == "dont_know" and "I don't know" in dk["answer"] and dk.get("topic_owner")
    ar = planner_harness.run_ask_mode("role_system3", "What is KR-PLD-SPEC-007?", use_llm=False)
    assert ar["special_state"] == "access_restricted" and "You don't have access" in ar["answer"]
    dr = planner_harness.run_ask_mode("role_3d_cad", "Draft a change request for REQ-089", use_llm=False)
    assert dr["type"] == "draft_action" and dr["draft"]["status"] == "Draft"
    sent_pa = planner_harness.send_draft_for_approval("role_3d_cad", dr["draft"]["draft_id"], dr["draft"]["title"], dr["draft"]["target"], dr["draft"]["summary"])
    assert sent_pa["ok"] is True and "Power Automate" in sent_pa["status"]
    fb = store.record_feedback("role_3d_cad", "What torque for wheel hub bolts?", "3.5 Nm dry", "up", ["KR-ICD-MECH-001 Rev C"])
    assert fb["ok"] is True and store.feedback_summary()["thumbs_up"] >= 1
    assert len(store.feedback_summary()["unanswered_questions"]) >= 2

    # Reset back to clean baseline so user opens a fresh demo state
    store.reset()
    print(json.dumps({"e2e": "ALL_PASSED", "benchmark_summary": {k: bm[k] for k in ("token_savings_pct", "tool_savings_pct", "zero_llm_replay_pct", "plan_accuracy_pct", "rbac_exposure_count", "audit_chain_verified")}}, indent=2))


if __name__ == "__main__":
    main()
