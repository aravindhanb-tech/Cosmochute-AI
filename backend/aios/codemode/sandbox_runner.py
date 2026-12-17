"""Runs a Code Mode script in an isolated V8 runtime.

The script runs in its own Node process (one V8 isolate) started with:
  * --permission and no --allow-* flags: no file system, no child processes, no workers, no native add-ons and no
    network sockets (Node 25+ blocks network egress under --permission);
  * an empty environment: no user tokens, API keys or host secrets exist in the process;
  * a capped V8 heap, a wall-clock timeout, a cap on tool calls and on output size, and on Linux a CPU-time limit and
    no file writes (setrlimit);
  * an empty, throw-away working directory.
The script's only way out is the `tools` SDK, whose calls go over stdin/stdout to the host-side credential proxy.
The same runner works on a laptop without Docker, in the backend container, and in AWS Lambda (Node binary in a layer).
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from backend.aios.codemode.mcp_credential_proxy import Halt

MIN_NODE_MAJOR = 25      # network egress is denied under --permission from Node 25

# runs before the script; keeps the only handles it needs, then hides everything else from the script
_BOOT = r"""
import { stripTypeScriptTypes } from "node:module";
import vm from "node:vm";
const out = process.stdout, inp = process.stdin;
const send = (m) => out.write(JSON.stringify(m) + "\n");
let buf = "", waiting = new Map(), nextId = 1, started = false, calls = 0, maxCalls = 0;
// the bridge to the host: strings only, so no object from this realm reaches the script
function bridge(tool, argsJson) {
  if (++calls > maxCalls) return Promise.reject(new Error("too many tool calls in one script"));
  const id = nextId++;
  return new Promise((resolve, reject) => { waiting.set(id, { resolve, reject }); send({ type: "call", id, tool, args: JSON.parse(argsJson || "{}") }); });
}
const PRELUDE = `
const condense = (v, items = 5, depth = 0) => {
  if (depth > 4) return "…";
  if (typeof v === "string") return v.length > 240 ? v.slice(0, 237) + "…" : v;
  if (Array.isArray(v)) { const a = v.slice(0, items).map((x) => condense(x, items, depth + 1)); if (v.length > items) a.push("…and " + (v.length - items) + " more"); return a; }
  if (v && typeof v === "object") { const o = {}; for (const [k, x] of Object.entries(v).slice(0, 20)) o[k] = condense(x, items, depth + 1); return o; }
  return v;
};`;
async function start(msg) {
  maxCalls = msg.max_calls;
  // a fresh global with no process, require, fetch or timers, where eval / new Function are switched off
  const ctx = vm.createContext({}, { codeGeneration: { strings: false, wasm: false }, microtaskMode: undefined });
  const factory = vm.runInContext(`(b) => { const __call = async (t, a) => JSON.parse(await b(t, JSON.stringify(a ?? {})));
                                           return ${msg.runtime}; }`, ctx);
  const tools = factory((t, a) => bridge(t, a).then((v) => JSON.stringify(v ?? null)));
  const names = Object.keys(tools);
  try {
    const typed = `(async (${names.join(", ")}) => { "use strict"; ${PRELUDE}\n${msg.script}\n})`;
    const src = stripTypeScriptTypes(typed, { mode: "strip" });
    const fn = new vm.Script(src, { filename: "script.ts" }).runInContext(ctx, { timeout: msg.cpu_ms });
    const value = await fn(...names.map((n) => tools[n]));
    send({ type: "done", value: value === undefined ? null : JSON.parse(JSON.stringify(value)) });
  } catch (e) {
    send({ type: "error", message: String((e && e.message) || e).slice(0, 500) });
  }
}
inp.setEncoding("utf8");
inp.on("data", (chunk) => {
  buf += chunk;
  let i;
  while ((i = buf.indexOf("\n")) >= 0) {
    const line = buf.slice(0, i); buf = buf.slice(i + 1);
    if (!line.trim()) continue;
    const m = JSON.parse(line);
    if (m.type === "start" && !started) { started = true; start(m); }
    else if (m.type === "result") { const w = waiting.get(m.id); waiting.delete(m.id); if (w) m.ok ? w.resolve(m.value) : w.reject(new Error(m.error)); }
  }
});
"""

_FORBIDDEN = re.compile(r"\bimport\s*\(|^\s*import\s|\brequire\s*\(|\bprocess\s*\.|\bglobalThis\b|\b__cosmo_call\b|\bconstructor\b", re.M)


@dataclass
class Limits:
    timeout_s: float = 15.0
    memory_mb: int = 64
    max_calls: int = 12
    max_output_bytes: int = 64_000


@dataclass
class SandboxResult:
    status: str                    # ok | halted | error | timeout | unavailable
    value: Any = None
    error: str = ""
    logs: list[str] = field(default_factory=list)
    calls: int = 0
    ms: float = 0.0


def node_path() -> str:
    return (os.environ.get("COSMO_NODE_PATH") or "").strip() or shutil.which("node") or ""


_VERSION: dict[str, int] = {}


def node_major(path: str) -> int:
    if path not in _VERSION:
        try:
            v = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10, env=_env()).stdout.strip()
            _VERSION[path] = int(v.lstrip("v").split(".")[0])
        except (OSError, ValueError, subprocess.SubprocessError):
            _VERSION[path] = 0
    return _VERSION[path]


def available() -> bool:
    p = node_path()
    return bool(p) and node_major(p) >= MIN_NODE_MAJOR


def _env() -> dict[str, str]:
    """Nothing from the host environment. Windows needs only its system folder to start a process."""
    if sys.platform == "win32":
        return {"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows")}
    return {}


def _limit_resources(cpu_s: int):
    def apply() -> None:            # Linux / Lambda: CPU seconds and no file writes
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    return apply


def check_script(script: str) -> str:
    """Scripts only call the SDK: no imports, process handles or ways back to the global scope."""
    m = _FORBIDDEN.search(script or "")
    return f"the script uses something that isn't allowed here ({m.group(0).strip()})" if m else ""


def run(script: str, runtime: str, handle: Any, limits: Limits | None = None) -> SandboxResult:
    """Run `script` with the SDK `runtime`; `handle(tool, args)` is the host-side proxy for every call."""
    lim = limits or Limits()
    t0 = time.perf_counter()
    path = node_path()
    if not path or node_major(path) < MIN_NODE_MAJOR:
        return SandboxResult("unavailable", error=f"Code Mode needs Node {MIN_NODE_MAJOR} or newer")
    bad = check_script(script)
    if bad:
        return SandboxResult("error", error=bad)
    work = tempfile.mkdtemp(prefix="cosmo-codemode-")
    cmd = [path, "--permission", f"--max-old-space-size={lim.memory_mb}", "--stack-size=984",
           "--disable-warning=ExperimentalWarning", "--input-type=module", "-e", _BOOT]
    kw: dict[str, Any] = {}
    if sys.platform != "win32":
        kw["preexec_fn"] = _limit_resources(int(lim.timeout_s) + 1)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=work, env=_env(),
                            text=True, encoding="utf-8", bufsize=1, **kw)
    lines: "queue.Queue[str | None]" = queue.Queue()

    def pump() -> None:
        total = 0
        for line in proc.stdout:                 # type: ignore[union-attr]
            total += len(line)
            if total > lim.max_output_bytes * 4:
                lines.put('{"type":"error","message":"the script produced too much output"}')
                break
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    res = SandboxResult("error", error="the script ended without returning")
    try:
        proc.stdin.write(json.dumps({"type": "start", "script": script, "runtime": runtime, "max_calls": lim.max_calls,
                                     "cpu_ms": int(lim.timeout_s * 1000)}) + "\n")
        proc.stdin.flush()
        deadline = t0 + lim.timeout_s
        while True:
            left = deadline - time.perf_counter()
            if left <= 0:
                res = SandboxResult("timeout", error=f"the script ran longer than {lim.timeout_s:g} s")
                break
            try:
                line = lines.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                err = [ln for ln in (proc.stderr.read() or "").strip().splitlines() if ln.strip()] if proc.poll() is not None else []
                if any("heap out of memory" in ln.lower() or "allocation failed" in ln.lower() for ln in err):
                    err = ["the script ran out of memory"]
                res = SandboxResult("error", error=(err[-1] if err else "the script stopped unexpectedly")[:300])
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            kind = msg.get("type")
            if kind == "log":
                res.logs.append(str(msg.get("text", "")))
            elif kind == "call":
                res.calls += 1
                try:
                    value = handle(str(msg.get("tool", "")), msg.get("args") or {})
                    reply = {"type": "result", "id": msg["id"], "ok": True, "value": value}
                except Halt:
                    res = SandboxResult("halted", error="", logs=res.logs, calls=res.calls)   # stop now; nothing else runs
                    break
                except ValueError as e:
                    reply = {"type": "result", "id": msg["id"], "ok": False, "error": str(e)[:300]}
                data = json.dumps(reply, default=str)
                proc.stdin.write(data + "\n")
                proc.stdin.flush()
            elif kind == "done":
                value = msg.get("value")
                if len(json.dumps(value, default=str)) > lim.max_output_bytes:
                    res = SandboxResult("error", error="the script returned too much data; condense() it first", logs=res.logs,
                                        calls=res.calls)
                else:
                    res = SandboxResult("ok", value=value, logs=res.logs, calls=res.calls)
                break
            elif kind == "error":
                res = SandboxResult("error", error=str(msg.get("message", ""))[:500], logs=res.logs, calls=res.calls)
                break
    finally:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        shutil.rmtree(work, ignore_errors=True)
    res.ms = round((time.perf_counter() - t0) * 1000, 1)
    return res
