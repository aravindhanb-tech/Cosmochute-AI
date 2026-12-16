"""Data-class model router.

Restricted / export-controlled / vendor-pricing data may only reach a local or on-prem model
(LOCAL_MODEL_ENDPOINT). If none is configured, such data gets deterministic answers only: it never
falls back to a cloud model. General data may use Bedrock when configured.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from backend.core.config import get_config, load_env

LOCAL_ONLY_CLASSES = frozenset({"restricted", "export_controlled", "itar", "ear", "vendor_pricing", "confidential"})
_RANK = {"general": 0, "engineering": 1, "cad": 1, "systems": 1, "confidential": 2, "vendor_pricing": 2,
         "exec_strategy": 2, "restricted": 3, "export_controlled": 4, "itar": 4, "ear": 4}


@dataclass(frozen=True)
class Route:
    data_class: str
    provider: str          # "bedrock" | "local" | "deterministic"
    model_id: str
    endpoint: str
    badge: str

    @property
    def llm_allowed(self) -> bool:
        return self.provider != "deterministic"


def strictest(classes: list[str]) -> str:
    cs = [c.lower() for c in classes if c] or ["general"]
    return max(cs, key=lambda c: _RANK.get(c, 3))  # unknown classes are treated as restricted


def route(data_class: str) -> Route:
    load_env()
    dc = (data_class or "general").lower()
    local = os.environ.get("LOCAL_MODEL_ENDPOINT", "").strip()
    if dc in LOCAL_ONLY_CLASSES or _RANK.get(dc, 3) >= 3:
        if local:
            return Route(dc, "local", os.environ.get("LOCAL_MODEL_ID", "local"), local, "Local model – restricted data")
        return Route(dc, "deterministic", "", "", "Deterministic only – restricted data, no local model configured")
    cfg = get_config()
    if cfg.cloud_bedrock_enabled:
        return Route(dc, "bedrock", cfg.bedrock_model_id, f"bedrock:{cfg.aws_region}", "Cloud model (Bedrock) – internal data")
    if local:
        return Route(dc, "local", os.environ.get("LOCAL_MODEL_ID", "local"), local, "Local model – internal data")
    return Route(dc, "deterministic", "", "", "Deterministic – no model configured")
