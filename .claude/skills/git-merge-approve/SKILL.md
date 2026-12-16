---
name: git-merge-approve
description: User-only. Stage a GitHub pull request or GitLab merge request merge, or a WayPoint change-request approval, as a Review and Approve card. Nothing is merged or approved until the user inspects the diff and approves on screen.
disable-model-invocation: true
allowed-tools: github.pr_inspect, github.merge_pr, gitlab.mr_inspect, gitlab.merge_mr, waypoint.requirement, waypoint.approve_cr
---

# Merge / approve (staged for the user's own approval)

Only the user can start this skill, by typing `/git-merge-approve <PR #n | MR !n | CR id>`.

1. Inspect the change first (`github.pr_inspect` / `gitlab.mr_inspect` / `waypoint.requirement`) and summarize
   the diff, CI status and linked requirements.
2. Call the write tool (`github.merge_pr`, `gitlab.merge_mr`, `waypoint.approve_cr`). The backend only **stages**
   it: it pins the head SHA, records an idempotency key and returns a Review and Approve card.
3. Tell the user to use **Inspect diff** then **Approve and commit** on the card. If the target changes after
   review, the approval is refused and must be staged again.
4. Never say something was merged or approved unless the card's result says so.
