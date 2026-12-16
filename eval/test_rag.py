"""Hybrid RAG: section/table-aware chunking, pre-retrieval ACL + release filtering, BM25 + dense with RRF,
two-stage rerank, exact-ID lookups, multi-document answers and honest refusals.
Synthetic test documents in a throw-away SQLite database; no network.
Run: python eval/test_rag.py"""

import os
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="rag-test-"))
os.environ.update({"DEV_MOCK_AUTH": "true", "SESSION_SECRET": "rag-test", "LOCAL_MODEL_ENDPOINT": "", "COSMO_RERANK_MODEL": ""})

from backend.core import store  # noqa: E402

store.STATE_DIR = TMP
store.AGENTIC_DB_PATH = TMP / "rag_test.db"

from backend.aios import index  # noqa: E402
from backend.aios.rag import answer as rag_answer, chunker, retrieve  # noqa: E402

PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name)


ME, OTHER = f"user:{uuid.uuid4()}", f"user:{uuid.uuid4()}"


class P:  # minimal principal
    ids = [ME]
    audit_id = "entra:test"


# ---------------------------------------------------------------- chunker
filler = "The assembly is inspected after each test campaign and findings are logged in the record. " * 60
passages = [{"section": "s1 Scope", "label": "", "text": filler},
            {"section": "s2 Interface limits", "label": "", "text": "Interface loads are defined in the table below."},
            *[{"section": "s2 Interface limits", "label": f"IF-{i:02d}", "text": f"IF-{i:02d}: Parameter: bolt preload {i}; Limit: {10 + i} kN; Units: kN"}
              for i in range(1, 9)]]
chunks = chunker.chunk_passages(passages, title="Test Interface Spec", source_ref="m365:d:1", revision="B")
text_chunks = [c for c in chunks if c.kind == "text" and c.section == "s1 Scope"]
check("chunker: long section split into several chunks", len(text_chunks) >= 2)
check("chunker: chunks within ~250-500 words", all(c.words <= chunker.MAX_WORDS + chunker.OVERLAP_WORDS for c in chunks))
check("chunker: consecutive chunks overlap", text_chunks[0].text.split()[-5:] == text_chunks[1].text.split()[:5]
      or text_chunks[0].text[-80:] in text_chunks[1].text)
tables = [c for c in chunks if c.kind == "table"]
check("chunker: table rows kept whole, together, in one table chunk", len(tables) == 1 and "IF-03: Parameter: bolt preload 3; Limit: 13 kN" in tables[0].text)
check("chunker: section path carries document title and heading", chunks[0].section_path == ["Test Interface Spec", "1 Scope"])
again = chunker.chunk_passages(passages, title="Test Interface Spec", source_ref="m365:d:1", revision="B")
check("chunker: chunk ids stable across re-sync of the same revision", [c.chunk_id for c in chunks] == [c.chunk_id for c in again])
rev_c = chunker.chunk_passages(passages, title="Test Interface Spec", source_ref="m365:d:1", revision="C")
check("chunker: chunk ids change with the revision", chunks[0].chunk_id != rev_c[0].chunk_id)

# ---------------------------------------------------------------- index
def doc(ref, title, rev, status, acl, sections, data_class="general"):
    return index.upsert_document(source="sharepoint", source_ref=ref, doc_id=title, title=title, revision=rev,
                                 release_status=status, data_class=data_class,
                                 passages=[{"section": s, "label": "", "text": t} for s, t in sections], acl=acl,
                                 acl_source="graph_permissions", url=f"https://files.example.test/{title}")


doc("m365:d:icd", "ICD-MECH-001 Mechanical Interface Control", "C", "released", [ME], [
    ("s1 Purpose", "This document ICD-MECH-001 controls the mechanical interface between the avionics tray and the primary structure."),
    ("s3 Mounting", "The avionics tray shall be mounted with eight M6 fasteners torqued to 9.5 Nm. Fastener preload is verified by torque audit."),
])
doc("m365:d:thermal", "Thermal Control Plan", "A", "released", [ME], [
    ("s2 Limits", "The avionics tray operating temperature shall remain between -20 C and +50 C during all mission phases."),
])
doc("m365:d:draft", "Avionics Tray Draft Redesign", "0.3", "draft", [ME], [
    ("s1 Proposal", "The avionics tray fasteners shall be torqued to 12 Nm in the redesign."),
])
doc("m365:d:secret", "Restricted Propulsion Note", "A", "released", [OTHER], [
    ("s1 Valves", "The avionics tray valve driver fasteners are torqued to 7 Nm."),
], data_class="restricted")
stats = index.stats()
check("index: chunk metadata columns populated", all(b["docs"] >= 1 for b in stats["buckets"]))

# ---------------------------------------------------------------- retrieval
hits = retrieve.hybrid("ICD-MECH-001 fastener torque", P.ids, k=5)
check("retrieval: exact ID lookup ranks the ICD first", hits and hits[0].chunk["source_ref"] == "m365:d:icd" and hits[0].features["id"] == 1.0)
check("retrieval: both BM25 and dense lists contributed (RRF)", any(h.bm_rank for h in hits) and any(h.vec_rank for h in hits))
allrefs = {h.chunk["source_ref"] for h in retrieve.hybrid("avionics tray fasteners torque", P.ids, k=10)}
check("retrieval: drafts filtered before ranking", "m365:d:draft" not in allrefs)
check("retrieval: other people's documents filtered before ranking (ACL)", "m365:d:secret" not in allrefs)
check("retrieval: unknown caller sees nothing (fail-closed)", retrieve.hybrid("avionics tray", [f"user:{uuid.uuid4()}"]) == [])
check("retrieval: a failed live re-check drops the hit", retrieve.hybrid("ICD-MECH-001", P.ids, verify=lambda ch: False) == [])

# ---------------------------------------------------------------- answers
a = rag_answer.answer("me", P, "What torque for the ICD-MECH-001 fasteners?", verify=None)
check("answer: exact-ID answer cites the released ICD with revision and section",
      a["ok"] and a["citations"][0].cite == "m365:d:icd" and a["citations"][0].revision == "C" and "9.5 Nm" in a["answer"])
check("answer: Sources cards carry file, revision, section and link",
      a["cards"] and a["cards"][0]["revision"] == "C" and a["cards"][0]["section"] and a["cards"][0]["url"].startswith("https://"))
m = rag_answer.answer("me", P, "avionics tray mounting fasteners and operating temperature limits", verify=None)
check("answer: multi-document synthesis cites both released documents", m["ok"] and len({c.cite for c in m["citations"]}) == 2)
r = rag_answer.answer("me", P, "What is the launch date of the lunar rover programme?", verify=None)
check("answer: no released document -> clear refusal, no citations", not r["ok"] and not r["cards"] and "won't guess" in r["answer"])
u = rag_answer.answer("me", P, "valve driver torque in the restricted propulsion note", verify=None)
check("answer: unauthorised document never cited", "m365:d:secret" not in {c.cite for c in u["citations"]})
d = rag_answer.answer("me", P, "redesign torque 12 Nm", verify=None)
check("answer: draft-only content is refused, not cited", "12 Nm" not in d["answer"])

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
