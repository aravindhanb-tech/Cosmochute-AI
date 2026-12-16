"""4-layer procedural memory (Memorable-style) for the Company AI OS.

  L1 traces.py   scrubbed traces of every agent run (calls joined to results, objects touched, checks, exit code)
  L2 synth.py    deterministic decisive-path synthesis with pre/postconditions and owner/version/expiry
  L3 graph.py    procedure graph: shared prefixes, sub-skills, chained plans with explicit gaps
  L4 recall.py   exact -> lexical -> semantic recall; Quartermaster per-turn injection (timeout + size cap)
  ops.py         Match -> Replay -> Record with live precondition checks, WRITE pause, savings ledger, audit
  store.py       SQLite locally, Aurora PostgreSQL + pgvector on AWS; consent switch (off | read_only | on)
"""

from backend.aios.procedural_memory.ops import begin, finish, plan_replay, savings_report  # noqa: F401
from backend.aios.procedural_memory.store import get_mode, set_mode  # noqa: F401
