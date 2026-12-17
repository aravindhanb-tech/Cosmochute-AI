"""Temporal adapter for durable review waits (temporalio; the [langgraph] extra is installed for graph-level workflows).

One ApprovalWait workflow per staged change (workflow id = review:<approval_id>):
  wait for the "decided" signal or the review deadline (a durable timer, survives worker restarts and redeploys);
  on deadline -> activity expire_review (cancels the staged change; needs no user credential).
The commit never runs here: it runs in the person's own signed-in request, which then signals "decided".

Worker:  python -m backend.aios.kernel.durable.temporal_worker   (TEMPORAL_ADDRESS, TEMPORAL_NAMESPACE, COSMO_TEMPORAL_QUEUE)
"""
from __future__ import annotations

import asyncio
import os
from datetime import timedelta

from temporalio import activity, workflow

QUEUE = os.getenv("COSMO_TEMPORAL_QUEUE", "cosmo-durable")


@activity.defn(name="expire_review")
def expire_review(approval_id: str) -> bool:
    from backend.aios.kernel import durable

    return durable.expire(approval_id)


@workflow.defn(name="ApprovalWait")
class ApprovalWait:
    def __init__(self) -> None:
        self.decision = ""

    @workflow.signal(name="decided")
    def decided(self, decision: str) -> None:
        self.decision = decision or "done"

    @workflow.query(name="state")
    def state(self) -> str:
        return self.decision or "waiting"

    @workflow.run
    async def run(self, approval_id: str, wait_seconds: float) -> str:
        try:
            await workflow.wait_condition(lambda: bool(self.decision), timeout=timedelta(seconds=max(1.0, wait_seconds)))
            return self.decision
        except asyncio.TimeoutError:
            await workflow.execute_activity(expire_review, approval_id, start_to_close_timeout=timedelta(minutes=2))
            return "expired"


def _address() -> str:
    addr = os.getenv("TEMPORAL_ADDRESS", "").strip()
    if not addr:
        raise RuntimeError("TEMPORAL_ADDRESS is not set")
    return addr


async def _client():
    from temporalio.client import Client

    return await Client.connect(_address(), namespace=os.getenv("TEMPORAL_NAMESPACE", "default"))


def start_wait(approval_id: str, wait_seconds: float) -> str:
    async def go() -> str:
        c = await _client()
        h = await c.start_workflow(ApprovalWait.run, args=[approval_id, wait_seconds], id=f"review:{approval_id}", task_queue=QUEUE)
        return h.id

    return asyncio.run(go())


def signal_decided(workflow_id: str, decision: str) -> None:
    async def go() -> None:
        c = await _client()
        wid = workflow_id if workflow_id.startswith("review:") else f"review:{workflow_id}"
        await c.get_workflow_handle(wid).signal(ApprovalWait.decided, decision)

    asyncio.run(go())


async def run_worker(client=None) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from temporalio.worker import Worker

    c = client or await _client()
    with ThreadPoolExecutor(max_workers=4) as pool:
        await Worker(c, task_queue=QUEUE, workflows=[ApprovalWait], activities=[expire_review], activity_executor=pool).run()


if __name__ == "__main__":
    asyncio.run(run_worker())
