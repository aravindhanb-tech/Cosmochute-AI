"""Layer 7: OpenTelemetry + OpenInference tracing for every agent node, Code Mode run, authorization check, document parse
and MCP tool call.

Where spans go
  OTEL_EXPORTER_OTLP_ENDPOINT (or COSMO_OTLP_ENDPOINT) set  -> OTLP/HTTP (Arize Phoenix, Langfuse, Opik all accept it)
  otherwise                                                  -> local JSONL under state/traces/ (zero services needed)
  COSMO_TRACING=off                                          -> nothing is recorded

Span attributes never carry raw arguments, document text or credentials: argument keys and a short hash only, and every
string attribute goes through the same deterministic scrubber the training exporter uses.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger("cosmo.trace")

ROOT = Path(__file__).resolve().parents[3]
SERVICE = "cosmo-os"
# OpenInference span kinds (openinference.span.kind)
CHAIN, AGENT, TOOL, GUARDRAIL, RETRIEVER, LLM = "CHAIN", "AGENT", "TOOL", "GUARDRAIL", "RETRIEVER", "LLM"

_LOCK = threading.Lock()
_STATE: dict[str, Any] = {"provider": None, "tracer": None, "sink": "", "memory": None}

try:                                                      # tracing is optional: the OS runs the same without it
    from opentelemetry import context as _otel_context
    from opentelemetry import trace as _trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
    from opentelemetry.sdk.trace.export import (BatchSpanProcessor, SimpleSpanProcessor, SpanExporter,
                                                SpanExportResult)
    from opentelemetry.trace import Status, StatusCode

    HAVE_OTEL = True
except ImportError:                                       # pragma: no cover - exercised only without the package
    HAVE_OTEL = False

try:
    from openinference.semconv.trace import SpanAttributes as _OI

    KIND_KEY = _OI.OPENINFERENCE_SPAN_KIND
except Exception:                                          # pragma: no cover
    KIND_KEY = "openinference.span.kind"


def enabled() -> bool:
    return HAVE_OTEL and os.getenv("COSMO_TRACING", "on").strip().lower() not in ("off", "0", "false", "no")


def endpoint() -> str:
    return (os.getenv("COSMO_OTLP_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip()


def trace_dir() -> Path:
    return Path(os.getenv("COSMO_TRACE_DIR") or (ROOT / "state" / "traces"))


if HAVE_OTEL:
    class JsonlExporter(SpanExporter):
        """Local default sink: one JSON line per finished span, in a daily file."""

        def __init__(self, folder: Path):
            self.folder = folder
            self._lock = threading.Lock()

        def export(self, spans: "list[ReadableSpan]") -> "SpanExportResult":
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                path = self.folder / f"spans-{time.strftime('%Y%m%d')}.jsonl"
                with self._lock, path.open("a", encoding="utf-8") as f:
                    for s in spans:
                        f.write(json.dumps(to_dict(s), default=str) + "\n")
                return SpanExportResult.SUCCESS
            except OSError as e:
                log.warning("trace sink unavailable: %s", e)
                return SpanExportResult.FAILURE

        def shutdown(self) -> None:
            return None

    class MemoryExporter(SpanExporter):
        """Keeps finished spans in memory (tests and the live-debug view)."""

        def __init__(self):
            self.spans: list[Any] = []
            self._lock = threading.Lock()

        def export(self, spans):
            with self._lock:
                self.spans.extend(spans)
            return SpanExportResult.SUCCESS

        def clear(self) -> None:
            with self._lock:
                self.spans.clear()

        def shutdown(self) -> None:
            return None


def to_dict(s: Any) -> dict[str, Any]:
    ctx = s.get_span_context()
    return {"name": s.name, "trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x"),
            "parent_id": format(s.parent.span_id, "016x") if s.parent else None,
            "start": s.start_time, "end": s.end_time, "status": s.status.status_code.name,
            "attributes": dict(s.attributes or {})}


def setup(force: bool = False) -> Any:
    """Configure the tracer once per process. Returns the tracer (or None when tracing is off)."""
    if not enabled():
        return None
    with _LOCK:
        if _STATE["tracer"] is not None and not force:
            return _STATE["tracer"]
        provider = TracerProvider(resource=Resource.create({"service.name": SERVICE,
                                                            "deployment.environment": os.getenv("COSMO_ENV", "local")}))
        url = endpoint()
        if url:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            full = url if url.rstrip("/").endswith("/v1/traces") else url.rstrip("/") + "/v1/traces"
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=full)))
            _STATE["sink"] = "otlp"
        else:
            provider.add_span_processor(BatchSpanProcessor(JsonlExporter(trace_dir())))
            _STATE["sink"] = "jsonl"
        mem = MemoryExporter()
        provider.add_span_processor(SimpleSpanProcessor(mem))
        _STATE.update(provider=provider, tracer=provider.get_tracer("cosmo.aios", "1"), memory=mem)
        return _STATE["tracer"]


def sink() -> str:
    setup()
    return _STATE["sink"] or "off"


def memory() -> Any:
    setup()
    return _STATE["memory"]


def flush() -> None:
    p = _STATE.get("provider")
    if p is not None:
        p.force_flush()


def _clean(v: Any) -> Any:
    if isinstance(v, bool) or isinstance(v, (int, float)):
        return v
    if isinstance(v, (list, tuple)):
        return [str(_clean(x)) for x in v][:20]
    from backend.aios.improvement import scrub

    return scrub.scrub_text(str(v))[:300]


def args_digest(args: Any) -> dict[str, Any]:
    """What a span may say about tool arguments: their names and a short hash, never the values."""
    a = args if isinstance(args, dict) else {}
    raw = json.dumps(a, sort_keys=True, default=str).encode()
    return {"tool.arg_keys": sorted(str(k) for k in a)[:20], "tool.args_sha": hashlib.sha256(raw).hexdigest()[:16]}


class _NoSpan:
    def set_attribute(self, *_a: Any) -> None:
        return None

    def set_attributes(self, *_a: Any) -> None:
        return None

    def add_event(self, *_a: Any, **_k: Any) -> None:
        return None

    def record_exception(self, *_a: Any, **_k: Any) -> None:
        return None


@contextlib.contextmanager
def span(name: str, kind: str = CHAIN, **attrs: Any) -> Iterator[Any]:
    """A child of whatever span is current (LangGraph node -> Code Mode -> authorization -> MCP tool)."""
    tracer = setup()
    if tracer is None:
        yield _NoSpan()
        return
    with tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False) as sp:
        sp.set_attribute(KIND_KEY, kind)
        for k, v in attrs.items():
            if v is not None:
                sp.set_attribute(k.replace("__", "."), _clean(v))
        try:
            yield sp
        except BaseException as e:
            sp.set_status(Status(StatusCode.ERROR, type(e).__name__))
            sp.set_attribute("error.type", type(e).__name__)
            raise


def traced(name: str, kind: str = CHAIN, **attrs: Any):
    """Decorator form, used for LangGraph node functions."""

    def wrap(fn):
        import functools

        @functools.wraps(fn)
        def inner(*a: Any, **k: Any):
            with span(name, kind, **attrs):
                return fn(*a, **k)

        return inner

    return wrap


def current_ids() -> dict[str, str]:
    if not enabled():
        return {}
    ctx = _trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return {}
    return {"trace_id": format(ctx.trace_id, "032x"), "span_id": format(ctx.span_id, "016x")}


def attach_context():
    """For work handed to another thread: copy the current trace context (pair with detach_context)."""
    return _otel_context.get_current() if enabled() else None


def status() -> dict[str, Any]:
    return {"enabled": enabled(), "sink": sink() if enabled() else "off",
            "endpoint_configured": bool(endpoint()), "folder": str(trace_dir()) if enabled() and not endpoint() else ""}
