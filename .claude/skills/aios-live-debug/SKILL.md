---
name: aios-live-debug
description: User-only diagnostic. Verify the live AI path end to end - model provider and credentials, tool schema compatibility, the signed-in delegated session and usable tools, one real tool call, and one real model tool_use -> tool_result -> final answer round trip.
disable-model-invocation: true
allowed-tools: Read, Bash(python:*)
---

# Live AI path check

Run it in chat as `/aios-live-debug` (uses your signed-in session), or from a terminal against the running API:

    python .claude/skills/aios-live-debug/scripts/verify_live.py --base http://localhost:8010

(the terminal mode reads your session token from the `COSMO_EVAL_TOKEN` environment variable; it is never printed).

`scripts/verify_live.py` returns structured JSON checks (see `references/checks.md`). Report each failing check with
its fix: missing AWS credentials or boto3 for Bedrock, no small-model endpoint, a missing Graph scope, a GitHub or
GitLab token without access, or a model that answers without calling tools.
