"""Load the pack into an in-memory SQLite database.

It is rebuilt on every run (about 50 ms for this pack), so it can never be out of
date with data/ and docs/. `python build_db.py` prints what got loaded.
"""
import csv
import sqlite3
from pathlib import Path

from backend.qa.readers import read_document

HERE = Path(__file__).resolve().parents[2]

SCHEMA = """
create table requirements (
    req_id text, title text, text text, subsystem text, parent_id text,
    verification_method text, status text, revision text, access_group text
);
create table documents (
    doc_id text, title text, revision text, status text,
    release_date text, access_group text, file text
);
create table passages (
    doc_id text, revision text, section text, label text, text text
);
create table quarantine (doc_id text, revision text, section text, text text);
create table synonyms (word text, means text);

-- one searchable row per requirement and per document passage.
-- status and access_group are copied from the CSVs, never from the documents.
create virtual table search using fts5(
    body, display unindexed, cite unindexed, source_id unindexed,
    kind unindexed, status unindexed, access_group unindexed,
    tokenize = 'porter unicode61'
);
"""


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def add(db, body, display, cite, source_id, kind, status, group):
    db.execute("insert into search values (?,?,?,?,?,?,?)",
               (body, display, cite, source_id, kind, status, group))


def build(factory=sqlite3.Connection):
    db = sqlite3.connect(":memory:", factory=factory)
    db.executescript(SCHEMA)

    reqs = read_csv(HERE / "data/requirements.csv")
    db.executemany("insert into requirements values (:req_id, :title, :text, :subsystem, :parent_id,"
                   " :verification_method, :status, :revision, :access_group)", reqs)
    for r in reqs:
        add(db,
            body=f"{r['req_id']} {r['title']} {r['text']} verification {r['verification_method']}",
            display=f"{r['req_id']} ({r['title']}): {r['text']} Verified by {r['verification_method']}.",
            cite=f"{r['req_id']} Rev {r['revision']}",
            source_id=r["req_id"], kind="requirement", status=r["status"], group=r["access_group"])

    docs = read_csv(HERE / "data/document_register.csv")
    db.executemany("insert into documents values (:doc_id, :title, :revision, :status,"
                   " :release_date, :access_group, :file)", docs)
    for d in docs:
        # only the released revision is ever opened, so old text can't end up in an answer
        if d["status"] != "Released":
            continue
        cite = f"{d['doc_id']} Rev {d['revision']}"
        line = (f"{d['doc_id']} ({d['title']}): current released revision is Rev {d['revision']}, "
                f"released {d['release_date']}.")
        add(db, line + " document revision version", line, cite + ", document register",
            d["doc_id"], "register", "Released", d["access_group"])

        passages, dropped = read_document(HERE / d["file"])
        for p in passages:
            db.execute("insert into passages values (?,?,?,?,?)",
                       (d["doc_id"], d["revision"], p["section"], p["label"], p["text"]))
            where = p["section"] + (f", {p['label']}" if p["label"] else "")
            add(db,
                body=f"{d['doc_id']} {d['title']} {p['section']} {p['text']}",
                display=f"{p['section']}, {p['text']}" if p["label"] else p["text"],
                cite=f"{cite} {where}",
                source_id=d["doc_id"], kind="document", status="Released", group=d["access_group"])
        for q in dropped:
            db.execute("insert into quarantine values (?,?,?,?)",
                       (d["doc_id"], d["revision"], q["section"], q["text"]))

    db.executemany("insert into synonyms values (:word, :means)", read_csv(HERE / "synonyms.csv"))
    db.commit()
    return db


if __name__ == "__main__":
    db = build()
    for table in ("requirements", "documents", "passages", "quarantine", "search"):
        print(f"{table:13} {db.execute(f'select count(*) from {table}').fetchone()[0]} rows")
    for doc, rev, sec, text in db.execute("select * from quarantine"):
        print(f"quarantined: {doc} Rev {rev} {sec}: {text[:60]}...")
