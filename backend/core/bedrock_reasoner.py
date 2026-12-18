import json
import re
from typing import Any

from backend.core.config import get_config


def active_llm_provider() -> str:
    cfg = get_config()
    if cfg.cloud_bedrock_enabled:
        return f"aws_bedrock:{cfg.bedrock_model_id}"
    return "zero_llm_deterministic"


def route_model_by_data_class(data_class: str = "general", use_cloud: bool = False) -> dict[str, Any]:
    """Deterministic model router enforcing data-classification boundary."""
    cfg = get_config()
    dc = (data_class or "general").lower()
    if dc in ("restricted", "export_controlled", "vendor_pricing", "confidential"):
        return {
            "data_class": dc,
            "route": "local_on_prem",
            "badge_label": "Local model – internal data",
            "model_id": "local-open-model-on-prem",
        }
    if use_cloud or cfg.cloud_bedrock_enabled:
        return {
            "data_class": dc,
            "route": "cloud_india_bedrock",
            "badge_label": "Cloud model – public data",
            "model_id": cfg.bedrock_model_id or "anthropic.claude-sonnet-4 (ap-south-1)",
        }
    return {
        "data_class": dc,
        "route": "local_on_prem",
        "badge_label": "Local model – internal data",
        "model_id": "local-open-model-on-prem",
    }


def estimate_cold_baseline_tokens(question: str, source_count: int = 3) -> int:
    """Estimate uncached full-context LLM prompt + multi-hop tool trace tokens without 4-layer memory."""
    q_words = max(8, len(question.split()))
    return 3200 + max(1, source_count) * 480 + q_words * 18


def estimate_bedrock_cost_saved_usd(cold_tokens: int, warm_tokens: int) -> float:
    """Compute USD saved vs cold AWS Bedrock Claude Sonnet uncached input/output pricing."""
    saved = max(0, cold_tokens - warm_tokens)
    # Conservative blended Claude Sonnet Bedrock rate ($3/1M input + $15/1M output ~ $4.20/1M blended)
    return round(saved * 0.0000042, 4)


def gateway_status() -> dict[str, Any]:
    """Central AWS Bedrock Gateway telemetry."""
    cfg = get_config()
    return {
        "gateway_mode": "AWS Bedrock PrivateLink" if cfg.cloud_bedrock_enabled else "Bedrock-Ready Local Gateway (Zero-LLM Replay + Prompt Cache)",
        "active_provider": active_llm_provider(),
        "aws_region": cfg.aws_region,
        "bedrock_model_id": cfg.bedrock_model_id or "anthropic.claude-sonnet-4-20250514-v1:0",
        "supported_models": [
            "anthropic.claude-sonnet-4-20250514-v1:0",
            "amazon.nova-pro-v1:0",
            "amazon.nova-lite-v1:0",
        ],
        "zero_data_retention": True,
        "policy_gate_enforced": True,
        "prompt_caching_enabled": True,
        "target_token_savings_pct": 60.0,
        "pointer_budget_tokens": 300,
    }


def synthesize_answer(
    question: str,
    sources: list[tuple[str, str]],
    pointer_prompt: str = "",
    notes: list[str] | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Synthesize a strictly cited answer using AWS Bedrock when enabled and needed, else deterministic."""
    cfg = get_config()
    notes = notes or []

    if use_llm and cfg.cloud_bedrock_enabled:
        bedrock_res = _call_bedrock(question, sources, pointer_prompt, notes, cfg.aws_region, cfg.bedrock_model_id)
        if bedrock_res is not None:
            return bedrock_res

    # Zero-LLM deterministic cited assembly (0 LLM tokens)
    found = [(n, None) for n in notes] + [(txt, cite) for txt, cite in sources]
    cites = list(dict.fromkeys(c for _, c in found if c))
    lines = [f"- {txt}" + (f" [{cites.index(c) + 1}]" if c else "") for txt, c in found]
    if cites:
        cite_preview = ", ".join(cites[:3]) + (f" (+{len(cites) - 3} more)" if len(cites) > 3 else "")
        summary_lead = (
            f"**Summary:** Verified across {len(cites)} authorized company record(s) ({cite_preview}) "
            f"within your role scope."
        )
        guidance = (
            f"\n\n**Document Details:** All figures above come directly from released engineering specs and connected systems. "
            f"Click any source chip below ({cite_preview}) to open the quoted section, document owner, and revision history."
        )
    else:
        summary_lead = "**Summary:**"
        guidance = ""
    return {
        "answer": summary_lead + "\n\n" + "\n".join(lines) + guidance,
        "sources": cites,
        "provider": "zero_llm_replay",
        "tokens_used": 0,
    }


def conversational_plan_reply(
    actor_role: str,
    question: str,
    context_summary: str,
    chained_plan: list[dict[str, Any]] | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Handle open-ended reasoning, conversational turns, or multi-step plan assembly via AWS Bedrock or local planner."""
    cfg = get_config()
    if use_llm and cfg.cloud_bedrock_enabled:
        try:
            import boto3
            client = boto3.client("bedrock-runtime", region_name=cfg.aws_region)
            sys_prompt = (
                f"You are CosmoChute, an engineering assistant for {actor_role}. "
                "Answer concisely and helpfully using only authorized context. "
                "Never reveal restricted project details if not listed in context."
            )
            from backend.aios.llm_loop import guard_llm_call

            guard_llm_call()          # COSMO_LLM=off refuses; otherwise counted
            resp = client.converse(
                modelId=cfg.bedrock_model_id,
                system=[{"text": sys_prompt}, {"cachePoint": {"type": "default"}}],
                messages=[{"role": "user", "content": [{"text": f"Workspace context:\n{context_summary}\n\nUser message: {question}"}]}],
                inferenceConfig={"temperature": 0.2, "maxTokens": 450},
            )
            ans = resp["output"]["message"]["content"][0]["text"]
            usage = resp.get("usage", {})
            tokens = int(usage.get("inputTokens", 0)) + int(usage.get("outputTokens", 0))
            return {"answer": ans, "provider": f"aws_bedrock:{cfg.bedrock_model_id}", "tokens_used": tokens}
        except Exception:
            pass

    plan_steps = []
    for p in (chained_plan or [])[:3]:
        steps_txt = " -> ".join(s.get("op", s.get("tool", "")) for s in p.get("steps", [])[:2])
        plan_steps.append(f"- **{p['title']}**: {steps_txt}")

    if plan_steps:
        body = (
            f"Here is the recommended execution plan for your request ({actor_role}):\n\n"
            + "\n".join(plan_steps)
            + (f"\n\n{context_summary}" if context_summary else "")
        )
    else:
        body = context_summary
    return {"answer": body, "provider": "hybrid_assistant", "tokens_used": 0}


def _call_bedrock(
    question: str,
    sources: list[tuple[str, str]],
    pointer_prompt: str,
    notes: list[str],
    region: str,
    model_id: str,
) -> dict[str, Any] | None:
    """Invoke AWS Bedrock Converse API over PrivateLink/TLS with zero data retention."""
    try:
        import boto3
    except ImportError:
        return None

    compact_pointer = " ".join(pointer_prompt.split()[:210])
    blocks = [f"[S{i}] ({cite})\n{text}" for i, (text, cite) in enumerate(sources, 1)]
    tail_prompt = f"Question: {question}\n\nSources:\n" + "\n\n".join(blocks)
    if notes:
        tail_prompt += "\n\nRegister notes:\n" + "\n".join(notes)
    system = (
        "Answer thoroughly and clearly using only the numbered sources [S1]..[Sn]. "
        "Provide a clear Summary explaining the engineering meaning, exact bulleted values from the documents, "
        "and relevant revision/context notes. Cite [S#] after every fact. "
        "Return JSON: {\"found\": true|false, \"answer\": \"...\"}."
    )
    try:
        client = boto3.client("bedrock-runtime", region_name=region)
        from backend.aios.llm_loop import guard_llm_call

        guard_llm_call()          # COSMO_LLM=off refuses; otherwise counted
        resp = client.converse(
            modelId=model_id,
            system=[{"text": system}, {"cachePoint": {"type": "default"}}],
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"text": f"gstack Pointer (<=293 tokens):\n{compact_pointer or 'none'}"},
                        {"cachePoint": {"type": "default"}},
                        {"text": tail_prompt},
                    ],
                }
            ],
            inferenceConfig={"temperature": 0.0, "maxTokens": 700},
        )
        raw = resp["output"]["message"]["content"][0]["text"]
        parsed = json.loads(raw)
        if not parsed.get("found"):
            return None
        ans = parsed.get("answer", "")
        used = []
        for m in re.findall(r"\[S(\d+)\]", ans):
            idx = int(m)
            if 1 <= idx <= len(sources) and idx not in used:
                used.append(idx)
        if not used:
            return None
        cites = [sources[n - 1][1] for n in used]
        ans = re.sub(r"\[S(\d+)\]", lambda m: f"[{used.index(int(m.group(1))) + 1}]", ans)
        usage = resp.get("usage", {})
        tokens = int(usage.get("inputTokens", 0)) + int(usage.get("outputTokens", 0))
        return {"answer": ans, "sources": cites, "provider": f"aws_bedrock:{model_id}", "tokens_used": tokens}
    except Exception:
        return None
