"""AWS Step Functions adapter for durable review waits (serverless production, ap-south-1).

State machine: infra/aws/approval_wait.asl.json
  WaitForDecision  Lambda invoke with .waitForTaskToken: stores the task token for this approval, then the execution
                   waits (no compute running) until the person decides or TimeoutSecondsPath (the review deadline) passes.
  ExpireReview     on States.Timeout: Lambda that cancels the staged change (no user credential needed).
The commit runs in the person's own signed-in request; that request calls send_decision(), which completes the wait.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
ASL = ROOT / "infra" / "aws" / "approval_wait.asl.json"


def definition() -> dict[str, Any]:
    return json.loads(ASL.read_text("utf-8"))


def validate(defn: dict[str, Any] | None = None) -> list[str]:
    """Structural checks we rely on (the AWS-side validator runs at deploy time)."""
    d = defn or definition()
    states = d.get("States") or {}
    problems = []
    if d.get("StartAt") not in states:
        problems.append("StartAt does not name a state")
    for name, st in states.items():
        for k in ("Next", "Default"):
            if k in st and st[k] not in states:
                problems.append(f"{name}.{k} -> unknown state {st[k]}")
        for c in st.get("Catch", []) + st.get("Choices", []):
            if c.get("Next") not in states:
                problems.append(f"{name} catch/choice -> unknown state {c.get('Next')}")
        if st.get("Type") not in ("Task", "Choice", "Succeed", "Fail", "Pass", "Wait", "Parallel", "Map"):
            problems.append(f"{name}: unknown type")
    wait = states.get("WaitForDecision") or {}
    if not str(wait.get("Resource", "")).endswith(".waitForTaskToken"):
        problems.append("WaitForDecision must use .waitForTaskToken")
    if "TimeoutSecondsPath" not in wait:
        problems.append("WaitForDecision needs the review deadline (TimeoutSecondsPath)")
    if not any("States.Timeout" in c.get("ErrorEquals", []) for c in wait.get("Catch", [])):
        problems.append("a deadline must route to ExpireReview")
    return problems


def _client():
    import boto3

    return boto3.client("stepfunctions", region_name=os.getenv("AWS_REGION", "ap-south-1"))


def _arn() -> str:
    arn = os.getenv("COSMO_APPROVAL_STATE_MACHINE_ARN", "").strip()
    if not arn:
        raise RuntimeError("COSMO_APPROVAL_STATE_MACHINE_ARN is not set")
    return arn


def start_wait(approval_id: str, wait_seconds: int) -> str:
    res = _client().start_execution(stateMachineArn=_arn(), name=f"review-{approval_id}",
                                    input=json.dumps({"approval_id": approval_id, "wait_seconds": max(60, int(wait_seconds))}))
    return res["executionArn"]


def _token(approval_id: str) -> str:
    """The task token the WaitForDecision Lambda stored for this approval (DynamoDB table in production)."""
    import boto3

    table = os.getenv("COSMO_APPROVAL_TOKEN_TABLE", "").strip()
    if not table:
        raise RuntimeError("COSMO_APPROVAL_TOKEN_TABLE is not set")
    item = boto3.resource("dynamodb", region_name=os.getenv("AWS_REGION", "ap-south-1")).Table(table).get_item(
        Key={"approval_id": approval_id}).get("Item") or {}
    if not item.get("task_token"):
        raise RuntimeError("no waiting execution for this approval")
    return str(item["task_token"])


def send_decision(approval_id: str, decision: str) -> None:
    _client().send_task_success(taskToken=_token(approval_id), output=json.dumps({"decision": decision}))
