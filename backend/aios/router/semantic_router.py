"""Which model serves a payload.

  * Restricted: only our own self-hosted Apache 2.0 model (IBM Granite 4.2, or Ministral 3; see model.md), served on
    an OpenAI-compatible endpoint inside our network (COSMO_MODEL_ENDPOINT or LOCAL_MODEL_ENDPOINT). The endpoint must
    resolve to this machine or a private network; otherwise the built-in on-box model answers, or built-in lookups
    only. Never a cloud call.
  * everything else: AWS Bedrock, picking a tier by task complexity, latency budget and cost cap:
      light    BEDROCK_MODEL_ID_LIGHT     quick routing, short answers, tight latency budgets
      standard BEDROCK_MODEL_ID           everyday questions and tool use
      heavy    BEDROCK_MODEL_ID_HEAVY     multi-document synthesis and long reasoning
    A tier with no model id falls back to the nearest configured one. COSMO_BEDROCK_MAX_TIER caps cost.
    With Bedrock off or unusable, the local model serves general data too.
No model ids, hosts or keys are written here: all come from the environment.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Iterable

from backend.aios.router import policy_classifier

TIERS = ("light", "standard", "heavy")
_TIER_ENV = {"light": "BEDROCK_MODEL_ID_LIGHT", "standard": "BEDROCK_MODEL_ID", "heavy": "BEDROCK_MODEL_ID_HEAVY"}
_HEAVY = re.compile(r"\b(?:compare|contrast|synthes\w+|trade[-\s]?offs?|root\s+cause|analy[sz]e|why\b|design|plan|across|"
                    r"impact|reconcile|step[-\s]by[-\s]step|evaluate|assess|recommend)\b", re.I)
_LIGHT = re.compile(r"^\s*(?:hi|hello|thanks?|ok(?:ay)?|yes|no|list|show|who|when|what\s+time|briefly|summari[sz]e)\b", re.I)


@dataclass(frozen=True)
class RouteDecision:
    level: str
    data_class: str
    provider: str                 # local | bedrock | deterministic
    tier: str                     # local | light | standard | heavy | ""
    model_id: str
    endpoint: str
    reason: str
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def cloud(self) -> bool:
        return self.provider == "bedrock"


def _env(k: str) -> str:
    from backend.core.config import load_env

    load_env()
    return (os.environ.get(k) or "").strip()


def is_local_endpoint(url: str) -> bool:
    """True only for this machine or a private network: loopback, RFC 1918 / unique-local, link-local, the Docker host
    alias, *.local / *.internal names, or a host listed in COSMO_LOCAL_MODEL_HOSTS."""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    allow = {h.strip().lower() for h in _env("COSMO_LOCAL_MODEL_HOSTS").split(",") if h.strip()}
    if host in allow or host in ("localhost", "host.docker.internal") or host.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.gethostbyname(host))
        except (OSError, ValueError):
            return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def local_target() -> tuple[str, str]:
    """(endpoint, model) of the self-hosted model, or ("", "") when none is configured."""
    from backend.aios.slm import runtime

    c = runtime.config()
    endpoint = c.get("endpoint") or _env("LOCAL_MODEL_ENDPOINT")
    model = runtime.active_model() or _env("LOCAL_MODEL_ID")
    return (endpoint.rstrip("/"), model) if endpoint else ("", "")


def complexity(text: str, task: str = "chat", documents: int = 0, tools: int = 0) -> float:
    """0 (trivial) .. 1 (hard): length, reasoning words, how many documents and tools the turn spans."""
    words = len(re.findall(r"\w+", text or ""))
    score = 0.2 + min(words / 150, 0.3)
    score += 0.3 if _HEAVY.search(text or "") else 0.0
    score += min(documents, 4) * 0.08 + min(tools, 4) * 0.04
    if task in ("synthesis", "reasoning"):
        score += 0.3
    if _LIGHT.match(text or "") and words <= 8:
        score -= 0.3
    return max(0.0, min(1.0, score))


def _bedrock_ready() -> bool:
    from backend.core.config import get_config

    if _env("COSMO_DISABLE_BEDROCK").lower() in ("1", "true", "yes"):
        return False
    from backend.aios import llm_loop

    if llm_loop.llm_off():
        return False
    if _env("CLOUD_BEDROCK_ENABLED").lower() in ("0", "false", "no", "off"):
        return False
    return bool(get_config().cloud_bedrock_enabled and any(_env(v) for v in _TIER_ENV.values()))


def pick_tier(score: float, latency_budget_ms: int | None = None) -> str:
    tier = "light" if score < 0.15 else ("heavy" if score >= 0.6 else "standard")
    if latency_budget_ms is not None and latency_budget_ms < 2000 and tier != "light":
        tier = "light" if latency_budget_ms < 1200 else "standard"
    cap = _env("COSMO_BEDROCK_MAX_TIER").lower()
    if cap in TIERS and TIERS.index(tier) > TIERS.index(cap):
        tier = cap
    return tier


def _tier_model(tier: str) -> tuple[str, str]:
    order = {"light": ("light", "standard", "heavy"), "standard": ("standard", "light", "heavy"),
             "heavy": ("heavy", "standard", "light")}[tier]
    cap = _env("COSMO_BEDROCK_MAX_TIER").lower()
    for t in order:
        if cap in TIERS and TIERS.index(t) > TIERS.index(cap):
            continue
        if _env(_TIER_ENV[t]):
            return t, _env(_TIER_ENV[t])
    return "", ""


def _local(cls: policy_classifier.Classification, why: str) -> RouteDecision:
    endpoint, model = local_target()
    if endpoint and model and is_local_endpoint(endpoint):
        return RouteDecision(cls.level, cls.data_class, "local", "local", model, endpoint, why, cls.reasons)
    from backend.aios import llm_loop

    nat = llm_loop._native()
    if nat.ready:     # runs in this process: nothing leaves the machine
        note = " (the configured model endpoint is not on our network, so it is not used)" if endpoint and not is_local_endpoint(endpoint) else ""
        return RouteDecision(cls.level, cls.data_class, "local", "local", nat.model, "built-in", why + note, cls.reasons)
    return RouteDecision(cls.level, cls.data_class, "deterministic", "", "", "", why + "; no local model is available",
                         cls.reasons)


def route(text: str = "", *, task: str = "chat", documents: Iterable[dict[str, Any]] = (), data_classes: Iterable[str] = (),
          latency_budget_ms: int | None = None, tools: int = 0) -> RouteDecision:
    docs = list(documents or ())
    cls = policy_classifier.classify(text, docs, data_classes)
    if cls.restricted:
        return _local(cls, "restricted data stays on our own model")
    if _bedrock_ready():
        tier = pick_tier(complexity(text, task, len(docs), tools), latency_budget_ms)
        t, model = _tier_model(tier)
        if model:
            from backend.core.config import get_config

            return RouteDecision(cls.level, cls.data_class, "bedrock", t, model, f"bedrock:{get_config().aws_region}",
                                 f"{cls.level.lower()} data, {t} task", cls.reasons)
    from backend.aios import llm_loop

    p = llm_loop.provider_for("general")     # general data without Bedrock: the self-hosted model, else the built-in one
    if p.ready and p.kind != "bedrock":
        return RouteDecision(cls.level, cls.data_class, "local", "local", p.model, p.endpoint or "built-in",
                             f"{cls.level.lower()} data; no cloud model is enabled", cls.reasons)
    return RouteDecision(cls.level, cls.data_class, "deterministic", "", "", "", "; ".join(p.problems) or "no model is available",
                         cls.reasons)


def provider(decision: RouteDecision) -> Any:
    """The llm_loop provider that carries out a decision."""
    from backend.aios import llm_loop

    if decision.provider == "bedrock":
        b = llm_loop._bedrock()
        return llm_loop.Provider("bedrock", decision.model_id, b.endpoint, list(b.problems))
    if decision.provider == "local":
        if decision.endpoint in ("built-in", "") or decision.model_id.startswith("cosmo-native"):
            return llm_loop._native()
        return llm_loop.Provider("openai", decision.model_id, decision.endpoint, [])
    return llm_loop.Provider("none", problems=[decision.reason])
