# Normalized Git shapes (GitHub and GitLab)

PR/MR: provider, number, title, state (open|merged|closed), draft, head_ref, base_ref, head_sha, author,
requested_reviewers, assignees, ci (latest pipeline/check status), html_url, updated_at
Issue: provider, number, title, state, author, assignees, labels, html_url, updated_at
CI run/pipeline: id, status, conclusion, ref/branch, html_url, failed jobs with log tail
Ontology: PR and MR -> `PullRequest` (`pr:<n>` / `pr:gitlab:<iid>`); issues -> `Issue`; merges -> `Decision`.
