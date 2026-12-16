"""Cosmo Company AI OS layer.

Deterministic Python modules that sit between chat / MCP and the connectors:

  identity      signed-in principal straight from Entra credentials (oid, tid, app roles, groups); no Cosmo roles
  acl           access lists mirrored from SharePoint permissions, WayPoint membership, the GitHub repo
  untrusted     quarantine for text read from tools (PDFs, Teams posts, GitHub issues)
  model_router  data-class model routing (Restricted -> local/on-prem only)
  ontology      typed object + link graph (Requirement, SpecDocument, PullRequest, ChangeRequest, Decision)
  index         sync-and-index with pre-retrieval ACL + release filtering, hybrid keyword/vector search
  citations     citation validation and refusal
  skills        procedural skills with owner and expiry
  gate          READ / DRAFT / WRITE tool gate with two-step approval and idempotency
  workflows     Teams, Calendar, SharePoint brief and GitHub workflows built on the gate
  chat          deterministic intent router used by /api/chat before the general planner

Every module is a plain function surface so it maps 1:1 onto a Lambda / Step Functions state.
"""
