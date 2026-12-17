---
name: sharepoint-doc-brief
description: Read-only answers and briefs from released SharePoint/OneDrive documents with exact document, revision and section citations, using hybrid RAG over the user's permitted index plus a live SharePoint brief. Use for questions about what a spec, ICD, plan or released document says.
allowed-tools: Read, Bash(python:*), index.answer, sharepoint.brief, ontology.impact, waypoint.requirement
---

# Released-document briefs (the only workflow that shows Sources)

## Steps
1. Questions about document contents: call `index.answer` with the user's question. It searches only released
   documents this user may open (ACL-filtered before retrieval), reranks, and validates every citation.
2. A brief of one named file: `sharepoint.brief` (`name` or `cite`, plus `focus`).
3. Keep the `[n]` citations exactly as returned; the Sources panel is built only from those validated citations.
   Check a draft answer with `scripts/citation_check.py` if you rewrote it.
4. If the tool refuses or finds nothing released, say "I don't know" plainly and suggest who owns the document.
   Never answer from drafts, unreleased revisions or memory.

## Rules
- SharePoint is read-only: never upload, publish or edit.
- Restricted documents stay out of cloud models; the runtime routes them to the local small model.
- See `references/citations.md` for the citation format.
