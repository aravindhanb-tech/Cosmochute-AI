"""Answer a question about the Kestrel KR-1 from the data a user is allowed to see.

    python ask.py --user u_anika "What is the verification method for KR-PWR-042?"
    python ask.py --user u_anika          (chat mode: keep asking until 'exit')
"""
import argparse
import difflib
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path

from backend.qa import gemini
from backend.qa.build_db import build

REQ_ID = re.compile(r"\bKR-[A-Z]{2,4}-\d{3}\b", re.I)
DOC_ID = re.compile(r"\bKR-[A-Z]{2,4}-[A-Z]{2,5}-\d{3}\b", re.I)
ITEM_ID = re.compile(r"\bF-\d{2}\b", re.I)

STOP = set("""a an the is are was be of for to in on at by with and or what which who whom
whose how much many does do did can could should would shall will it its this that these
there their me my i we our you your please tell give show list about any all value values
kestrel kr rover requirement requirements say says said allowed allow need needs
needed required must get gets got use used using want know like kind type sort be been
being have has had am if so than then also""".split())

DONT_KNOW = "I don't know. Nothing in the released information you have access to answers this."


def load_user(user_id):
    users = json.loads((Path(__file__).parent / "data/users.json").read_text("utf-8"))["users"]
    for u in users:
        if u["user_id"] == user_id:
            return u
    sys.exit(f"Unknown user: {user_id}")


def open_views(db, groups):
    # Everything after this reads only from these three views, never from the base tables.
    allowed = ",".join(quote(g) for g in groups)
    db.execute(f"""create temp view my_search as
        select rowid as id, body, display, cite, source_id, kind, rank from search
        where status = 'Released' and access_group in ({allowed})""")
    db.execute(f"create temp view my_requirements as"
               f" select * from requirements where access_group in ({allowed})")
    db.execute(f"create temp view my_documents as"
               f" select * from documents where access_group in ({allowed})")


def quote(s):
    return "'" + s.replace("'", "''") + "'"


# ---------------------------------------------------------------- exact IDs

def by_requirement_id(db, req_id, question):
    """Answer straight from the requirements table. Returns [(text, cite)]."""
    rows = db.execute("select req_id, title, text, parent_id, verification_method, status, revision"
                      " from my_requirements where req_id = ?", (req_id,)).fetchall()
    released = [r for r in rows if r[5] == "Released"]
    if not rows:
        return []  # unknown, or not yours to see: we say the same thing either way
    if not released:
        r = rows[0]
        return [(f"{req_id} exists only as a {r[5]} (Rev {r[6]}), not a released requirement, "
                 f"so there is no current value to give.", None)]

    _, title, text, parent, method, _, rev = released[0]
    cite = f"{req_id} Rev {rev}"
    q = question.lower()

    if "verif" in q:
        return [(f"{req_id} ({title}) is verified by {method}.", cite)]
    if re.search(r"child|derive|flow", q):
        kids = db.execute("select req_id, title, revision from my_requirements"
                          " where parent_id = ? and status = 'Released'", (req_id,)).fetchall()
        if not kids:
            return [(f"No released requirement you can see has {req_id} as its parent.", cite)]
        return [(f"{k} ({t}) has {req_id} as its parent.", f"{k} Rev {kr}") for k, t, kr in kids]
    if "parent" in q or "trace" in q:
        if not parent:
            return [(f"{req_id} has no parent; it is a top-level requirement.", cite)]
        return [(f"The parent of {req_id} is {parent}.", cite)]
    if "revision" in q or "version" in q:
        return [(f"The released revision of {req_id} is Rev {rev}.", cite)]
    return [(f"{req_id} ({title}): {text} Verified by {method}.", cite)]


def by_document_id(db, doc_id):
    row = db.execute("select title, revision, release_date from my_documents"
                     " where doc_id = ? and status = 'Released'", (doc_id,)).fetchone()
    if not row:
        return []
    title, rev, date = row
    return [(f"The current released revision of {doc_id} ({title}) is Rev {rev}, released {date}.",
             f"{doc_id} Rev {rev}, document register")]


# ---------------------------------------------------------------- free text

def words(text):
    # single letters ("c", "a") match units and revision letters everywhere, so they don't count
    return [w for w in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text.lower())
            if w not in STOP and (len(w) > 1 or w.isdigit())]


def search(db, question, extra=(), only_doc=None, item=None, debug=False):
    """Full-text search inside the user's view.

    Returns [(cover, bm25, display, cite)], best first. cover is how much of the
    question a passage matches: each question word (with its synonyms) is weighted
    by how rare it is in what this user can see.
    """
    plain = ID_ANY.sub(" ", question)
    synonyms = dict(db.execute("select word, means from synonyms"))
    total = db.execute("select count(*) from my_search").fetchone()[0]

    def matching(terms):
        expr = " OR ".join(f'"{t}"' for t in terms)
        return {r[0] for r in db.execute("select id from my_search where body match ?", (expr,))}

    groups = {}
    for w in words(plain):
        terms = [w] + synonyms.get(w, "").split()
        if not matching(terms):
            fixed = spell_fix(db, w)
            if fixed:
                terms = [fixed] + synonyms.get(fixed, "").split()
        groups[w] = terms
    for w in extra:  # words from Gemini: help find rows, but don't count against coverage
        if w not in groups and w not in STOP:
            groups.setdefault("+" + w, [w])
    if not groups and not item:
        return []

    hits_for, weight = {}, {}
    for key, terms in groups.items():
        hits_for[key] = matching(terms)
        weight[key] = 0 if key.startswith("+") else math.log((total + 1) / (len(hits_for[key]) + 0.5))

    expr = " OR ".join(f'"{t}"' for terms in groups.values() for t in terms) or '"x"'
    args = [f'"{item.replace("-", " ")}"' if item else expr]
    sql = "select id, display, cite, rank from my_search where body match ?"
    if only_doc:
        sql += " and source_id = ?"
        args.append(only_doc)
    rows = db.execute(sql + " order by rank limit 15", args).fetchall()

    full = sum(weight.values())
    scored = []
    for id_, display, cite, rank in rows:
        covered = sum(weight[k] for k in groups if id_ in hits_for[k])
        cover = covered / full if full else 1.0
        scored.append((cover, -rank, display, cite))
    scored.sort(reverse=True)

    if debug:
        print(f"  terms: {groups}", file=sys.stderr)
        for c, r, d, cite in scored:
            print(f"  cover={c:.2f} bm25={r:.4f}  {cite}", file=sys.stderr)
    return scored


def spell_fix(db, word):
    """'torqe' -> 'torque', using only words that appear in this user's view."""
    if len(word) < 4 or word.isdigit():
        return None
    vocab = getattr(db, "vocab", None)
    if vocab is None:
        vocab = set()
        for (body,) in db.execute("select body from my_search"):
            vocab.update(re.findall(r"[a-z]{4,}", body.lower()))
        vocab.update(w for (w,) in db.execute("select word from synonyms"))
        db.vocab = vocab
    # strict on purpose: fix typos, but never turn one real word into another ("link" -> "uplink")
    same_start = [v for v in vocab if v[0] == word[0]]
    close = difflib.get_close_matches(word, same_start, n=1, cutoff=0.85)
    return close[0] if close else None


def best_matches(scored, threshold=0.5):
    if not scored or scored[0][0] < threshold:
        return []
    best = scored[0][0]
    return [(d, cite) for c, r, d, cite in scored[:3] if c >= best - 0.05]


ID_ANY = re.compile(f"{DOC_ID.pattern}|{REQ_ID.pattern}|{ITEM_ID.pattern}", re.I)


# ---------------------------------------------------------------- glue

class DB(sqlite3.Connection):
    pass  # plain sqlite connection that lets us cache the spelling vocabulary on it


def ask(user_id, question, debug=False, use_llm=True):
    db = build(factory=DB)
    user = load_user(user_id)
    open_views(db, user["groups"])
    llm = use_llm and gemini.enabled()

    doc_ids = [d.upper() for d in DOC_ID.findall(question)]
    req_ids = [r.upper() for r in REQ_ID.findall(DOC_ID.sub(" ", question))]
    items = [i.upper() for i in ITEM_ID.findall(question)]

    exact = []
    for r in dict.fromkeys(req_ids):
        exact += by_requirement_id(db, r, question)
    if doc_ids and re.search(r"revision|version|current|latest", question, re.I):
        for d in dict.fromkeys(doc_ids):
            exact += by_document_id(db, d)

    extra = gemini.keywords(question) if llm else []
    scored = search(db, question, extra, only_doc=doc_ids[0] if doc_ids else None,
                    item=items[0] if items else None, debug=debug)
    notes = old_revision_notes(db, question) + [t for t, c in exact if not c]

    if llm and gemini.enabled():
        result = ask_gemini(db, question, req_ids, exact, scored, notes)
        if result:
            return result

    # offline: exact IDs win; otherwise the search has to clear the coverage bar
    found = [x for x in exact if x[1]] or ([] if req_ids else best_matches(scored))
    if not found and not [t for t, c in exact if not c]:
        return {"answer": DONT_KNOW, "sources": [], "mode": "offline"}
    return format_answer([(n, None) for n in notes] + found, "offline")


def ask_gemini(db, question, req_ids, exact, scored, notes):
    # full rows for any IDs asked about, then the best search hits; all from the user's view
    sources = []
    for r in req_ids:
        sources += db.execute("select display, cite from my_search where source_id = ? and kind = 'requirement'",
                              (r,)).fetchall()
    sources += [(t, c) for t, c in exact if c and c.endswith("register")]
    # no coverage bar here: Gemini judges relevance and may still say "not found"
    sources += [(d, c) for _, _, d, c in scored[:8]]
    sources = list(dict.fromkeys(sources))[:10]
    if not sources:
        return {"answer": DONT_KNOW, "sources": [], "mode": "gemini"}

    reply = gemini.answer(question, sources, notes)
    if reply is None:
        return None
    text, used = reply
    if text == "NOT_FOUND":
        return {"answer": DONT_KNOW, "sources": [], "mode": "gemini"}

    cites = [sources[n - 1][1] for n in used]
    text = re.sub(r"\[S(\d+)\]", lambda m: f"[{used.index(int(m.group(1))) + 1}]", text)
    if notes:
        text = "\n".join(notes) + "\n" + text
    return {"answer": text, "sources": cites, "mode": "gemini"}


def old_revision_notes(db, question):
    # someone asking about an old revision is told it is old before getting the current text
    notes = []
    for rev in re.findall(r"\brev(?:ision)?\s+([A-Z])\b", question, re.I):
        for doc_id, status, title in db.execute(
                "select doc_id, status, title from my_documents where revision = ? and status != 'Released'",
                (rev.upper(),)):
            notes.append(f"Note: Rev {rev.upper()} of {doc_id} ({title}) is {status}. "
                         f"Only the current released revision is used.")
    return notes


def format_answer(found, mode):
    sources = list(dict.fromkeys(c for _, c in found if c))
    lines = [f"- {text}" + (f" [{sources.index(cite) + 1}]" if cite else "") for text, cite in found]
    return {"answer": "\n".join(lines), "sources": sources, "mode": mode}


def show(result, as_json=False):
    if as_json:
        print(json.dumps(result, indent=2))
        return
    print(result["answer"])
    if result["sources"]:
        print("\nSources:")
        for n, s in enumerate(result["sources"], 1):
            print(f"  [{n}] {s}")


def chat(a):
    user = load_user(a.user)
    mode = "Gemini on" if gemini.enabled() and not a.offline else "offline"
    print(f"Signed in as {user['name']} ({', '.join(user['groups'])}), {mode}. Type 'exit' to stop.")
    while True:
        try:
            q = input("\nAsk: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if q.lower().lstrip("/") in ("exit", "quit", "q"):
            return
        if q:
            show(ask(a.user, q, a.debug, use_llm=not a.offline), a.json)


def main():
    load_env()
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--user", required=True)
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    p.add_argument("--debug", action="store_true", help="show search scores")
    p.add_argument("--offline", action="store_true", help="don't use Gemini even if GEMINI_API_KEY is set")
    p.add_argument("question", nargs="?", help="leave out to keep asking questions (chat mode)")
    a = p.parse_args()

    if a.question is None:
        chat(a)
    else:
        show(ask(a.user, a.question, a.debug, use_llm=not a.offline), a.json)


def load_env():
    """Read KEY=value lines from .env next to this file. Real environment variables win."""
    path = Path(__file__).parent / ".env"
    if not path.exists():
        return
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            if value:
                os.environ.setdefault(key.strip(), value)


if __name__ == "__main__":
    main()
