"""Layer 7: OpenTelemetry / OpenInference tracing. Local JSONL sink by default, OTLP when configured, no secrets in spans."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="cosmo-obs-"))
os.environ["COSMO_TRACE_DIR"] = str(TMP)
for k in ("COSMO_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT", "COSMO_TRACING"):
    os.environ.pop(k, None)

from backend.aios import observability as obs  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


check("tracing is on with the OpenTelemetry SDK installed", obs.enabled())
check("no collector configured -> local JSONL sink", obs.sink() == "jsonl")
mem = obs.memory()
mem.clear()
with obs.span("kernel.turn", obs.CHAIN):
    with obs.span("agent.git_engineering.act", obs.AGENT):
        with obs.span("tool.github.list_issues", obs.TOOL, **{"tool__name": "github.list_issues"},
                      note="contact ops@example.test with Bearer abcdefghijklmnopqrstuvwx"):
            pass
spans = {s.name: s for s in mem.spans}
t, a, k = spans["tool.github.list_issues"], spans["agent.git_engineering.act"], spans["kernel.turn"]
check("parent-child chain kernel -> agent -> tool", t.parent.span_id == a.context.span_id and a.parent.span_id == k.context.span_id)
check("one trace id across the chain", len({s.context.trace_id for s in (t, a, k)}) == 1)
check("OpenInference span kind recorded", t.attributes.get(obs.KIND_KEY) == "TOOL" and k.attributes.get(obs.KIND_KEY) == "CHAIN")
note = str(t.attributes.get("note"))
check("span attributes are scrubbed (no email, no bearer token)", "example.test" not in note and "abcdefghijkl" not in note)
d = obs.args_digest({"repo": "x/y", "token": "secret-value"})
check("tool arguments: keys and a hash only, never values", "secret-value" not in json.dumps(d) and d["tool.arg_keys"] == ["repo", "token"])

try:
    with obs.span("tool.fails", obs.TOOL):
        raise ValueError("boom")
except ValueError:
    pass
failed = [s for s in mem.spans if s.name == "tool.fails"][0]
check("a failing step is marked ERROR with its type only", failed.status.status_code.name == "ERROR"
      and failed.attributes.get("error.type") == "ValueError")

obs.flush()
lines = [json.loads(x) for f in TMP.glob("spans-*.jsonl") for x in f.read_text("utf-8").splitlines()]
check("JSONL sink wrote the spans with parent ids", any(r["name"] == "tool.github.list_issues" and r["parent_id"] for r in lines))

os.environ["COSMO_OTLP_ENDPOINT"] = "http://127.0.0.1:9"     # nothing listens: export fails quietly, never the request
obs.setup(force=True)
check("OTLP endpoint configured -> OTLP exporter (Phoenix / Langfuse / Opik)", obs.sink() == "otlp")
with obs.span("kernel.turn", obs.CHAIN):
    pass
check("an unreachable collector never breaks the request", True)
os.environ.pop("COSMO_OTLP_ENDPOINT")
os.environ["COSMO_TRACING"] = "off"
check("COSMO_TRACING=off records nothing", not obs.enabled() and obs.current_ids() == {})
os.environ.pop("COSMO_TRACING")
obs.setup(force=True)

print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} passed")
sys.exit(1 if FAIL else 0)
