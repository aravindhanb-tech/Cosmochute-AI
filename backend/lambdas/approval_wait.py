"""Lambdas for the durable review wait state machine (infra/aws/approval_wait.asl.json).

store_token  WaitForDecision: keeps the Step Functions task token for this approval (DynamoDB), so the person's own
             signed-in decision can complete the wait. No user credential is stored or needed.
expire       ExpireReview: the deadline passed; cancel the staged change.
"""
from __future__ import annotations

import os
import time
from typing import Any


def store_token(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    import boto3

    aid = str(event.get("approval_id") or "")
    token = str(event.get("task_token") or "")
    if not aid or not token:
        raise ValueError("approval_id and task_token are required")
    table = boto3.resource("dynamodb").Table(os.environ["COSMO_APPROVAL_TOKEN_TABLE"])
    table.put_item(Item={"approval_id": aid, "task_token": token, "stored_at": int(time.time()),
                         "ttl": int(time.time()) + 31 * 24 * 3600})
    return {"approval_id": aid, "waiting": True}


def expire(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    from backend.aios.kernel import durable

    aid = str(event.get("approval_id") or "")
    return {"approval_id": aid, "expired": durable.expire(aid)}
