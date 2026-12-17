"use client";
// GitHub workbench: you do the work, Cosmo helps. Diagnose failed CI runs, work on pull requests
// and issues, and open fix PRs - every write goes through the preview -> confirm dialog.
import { useEffect, useState } from "react";
import { apiGet } from "@/lib/api";
import type { GitHubIssue } from "@/lib/types";
import { ActionButton, ActionConfirmDialog, type ActionRequest, useActionCatalog } from "./ActionConfirm";

type Target =
  | { kind: "pr"; number: number }
  | { kind: "run"; runId: number }
  | { kind: "issue"; issue: GitHubIssue }
  | { kind: "new_issue"; title?: string; body?: string }
  | { kind: "fix"; title?: string; body?: string; branch?: string; base?: string }
  | null;

type PrDetail = {
  number: number;
  title: string;
  body: string;
  state: string;
  draft: boolean;
  head_ref: string;
  base_ref: string;
  head_sha: string;
  html_url: string | null;
  mergeable: boolean | null;
  files: { filename: string; status: string; additions: number; deletions: number }[];
  checks: { name: string; status: string; conclusion: string | null; url: string | null; run_id: number | null; description?: string }[];
  checks_summary: { total: number; failing: number; pending: number };
  reviews: { state: string; by: string; submitted_at: string | null }[];
};

type RunDetail = {
  run: { id: number; name: string | null; run_number: number | null; branch: string | null; conclusion: string | null; status: string | null };
  jobs: { id: number; name: string; conclusion: string | null; url: string | null; failed_steps: string[]; excerpt: string[]; log_error: string | null }[];
  hints: string[];
  failed: boolean;
  html_url: string | null;
};

const ta: React.CSSProperties = { width: "100%", minHeight: 80, fontSize: 12.5, padding: 8, borderRadius: 8, border: "1px solid var(--line)", background: "var(--bg)", color: "inherit", boxSizing: "border-box" };
const inp: React.CSSProperties = { ...ta, minHeight: 0, padding: "6px 8px" };
const section: React.CSSProperties = { border: "1px solid var(--line)", borderRadius: 10, padding: 10, display: "grid", gap: 8 };

export function useGitHubWorkbench(userId: string, onAsk: (prompt: string) => void, onChanged: () => void) {
  const [target, setTarget] = useState<Target>(null);
  const [request, setRequest] = useState<ActionRequest | null>(null);
  const catalog = useActionCatalog(userId);
  const run = (r: ActionRequest) => setRequest(r);

  const element = (
    <>
      {target && (
        <div className="drawer-backdrop" onClick={() => setTarget(null)}>
          <div className="drawer-panel" style={{ width: "min(760px, 100vw)" }} onClick={(e) => e.stopPropagation()}>
            <div className="between" style={{ marginBottom: 10 }}>
              <span className="badge">GitHub workbench · you act, Cosmo helps</span>
              <button type="button" className="btn" style={{ fontSize: 12 }} onClick={() => setTarget(null)}>
                Close
              </button>
            </div>
            {target.kind === "pr" && <PrPanel userId={userId} number={target.number} catalog={catalog} run={run} onAsk={onAsk} go={setTarget} />}
            {target.kind === "run" && <RunPanel userId={userId} runId={target.runId} catalog={catalog} run={run} onAsk={onAsk} go={setTarget} />}
            {target.kind === "issue" && <IssuePanel issue={target.issue} catalog={catalog} run={run} onAsk={onAsk} go={setTarget} />}
            {target.kind === "new_issue" && <NewIssuePanel initial={target} catalog={catalog} run={run} />}
            {target.kind === "fix" && <FixPrPanel userId={userId} initial={target} catalog={catalog} run={run} />}
          </div>
        </div>
      )}
      <ActionConfirmDialog
        userId={userId}
        request={request}
        onClose={() => setRequest(null)}
        onDone={() => onChanged()}
      />
    </>
  );
  return { open: setTarget, element, catalog };
}

type PanelProps = {
  catalog: ReturnType<typeof useActionCatalog>;
  run: (r: ActionRequest) => void;
};

function PrPanel({ userId, number, catalog, run, onAsk, go }: PanelProps & { userId: string; number: number; onAsk: (p: string) => void; go: (t: Target) => void }) {
  const [d, setD] = useState<PrDetail | null>(null);
  const [err, setErr] = useState("");
  const [body, setBody] = useState("");
  const [method, setMethod] = useState("squash");
  useEffect(() => {
    apiGet<PrDetail>(`/api/github/pr?number=${number}`, userId).then(setD).catch((e: Error) => setErr(e.message));
  }, [number, userId]);
  if (err) return <div className="badge bad">{err}</div>;
  if (!d) return <div className="muted">Loading PR #{number}...</div>;
  const failing = d.checks.filter((c) => ["failure", "error", "timed_out", "cancelled"].includes(c.conclusion || ""));
  return (
    <div style={{ display: "grid", gap: 10 }}>
      <div>
        <div style={{ fontWeight: 700, fontSize: 15 }}>
          PR #{d.number} ·{" "}
          {d.html_url ? <a className="text-link" href={d.html_url} target="_blank" rel="noreferrer">{d.title}</a> : d.title}
        </div>
        <div className="muted mono" style={{ fontSize: 12 }}>
          {d.head_ref} → {d.base_ref} · {d.state}{d.draft ? " · draft" : ""} · {d.files.length} file(s)
        </div>
      </div>

      <div style={section}>
        <b style={{ fontSize: 13 }}>Checks · {d.checks_summary.total - d.checks_summary.failing - d.checks_summary.pending}/{d.checks_summary.total} passing</b>
        {d.checks.map((c, i) => (
          <div key={`${c.name}-${i}`} className="between" style={{ fontSize: 12, gap: 8 }}>
            <span>
              <span className={`badge ${c.conclusion === "success" ? "ok" : failing.includes(c) ? "bad" : ""}`}>{c.conclusion || c.status}</span>{" "}
              {c.name}
              {c.description && <span className="muted"> · {c.description}</span>}
            </span>
            {failing.includes(c) && c.run_id && (
              <button type="button" className="btn" style={{ fontSize: 11.5, padding: "2px 8px" }} onClick={() => go({ kind: "run", runId: c.run_id! })}>
                Diagnose
              </button>
            )}
          </div>
        ))}
      </div>

      <div style={section}>
        <b style={{ fontSize: 13 }}>Your review or comment</b>
        <textarea style={ta} value={body} onChange={(e) => setBody(e.target.value)} placeholder="Write a comment, or the reason for requesting changes..." />
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <ActionButton catalog={catalog} action="github.comment" onClick={() => run({ action: "github.comment", params: { number, body, is_pr: true } })}>
            Comment
          </ActionButton>
          <ActionButton catalog={catalog} action="github.pr_review" onClick={() => run({ action: "github.pr_review", params: { number, event: "APPROVE", body } })}>
            Approve
          </ActionButton>
          <ActionButton catalog={catalog} action="github.pr_review" onClick={() => run({ action: "github.pr_review", params: { number, event: "REQUEST_CHANGES", body } })}>
            Request changes
          </ActionButton>
          <button type="button" className="btn" style={{ fontSize: 12, padding: "4px 10px" }} onClick={() => onAsk(
            `Review pull request #${number} "${d.title}" (${d.head_ref} → ${d.base_ref}). Failing checks: ${failing.map((c) => c.name + (c.description ? ` (${c.description})` : "")).join("; ") || "none"}. Changed files: ${d.files.slice(0, 25).map((f) => f.filename).join(", ")}. Draft a short review comment and say what must be fixed before merging.`,
          )}>
            Ask Cosmo to draft a review
          </button>
        </div>
      </div>

      <div style={section}>
        <b style={{ fontSize: 13 }}>Merge</b>
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <select value={method} onChange={(e) => setMethod(e.target.value)} style={{ ...inp, width: 130 }}>
            <option value="squash">Squash</option>
            <option value="merge">Merge commit</option>
            <option value="rebase">Rebase</option>
          </select>
          <ActionButton catalog={catalog} action="github.pr_merge" primary onClick={() => run({ action: "github.pr_merge", params: { number, method } })}>
            Merge PR #{number}
          </ActionButton>
          <ActionButton catalog={catalog} action="github.fix_pr" onClick={() => go({ kind: "fix", base: d.head_ref, title: `Fix checks on PR #${number}`, branch: `pr-${number}` })}>
            Fix on top of this PR
          </ActionButton>
        </div>
        <span className="muted" style={{ fontSize: 11.5 }}>
          Merging is blocked while checks fail, and is pinned to commit {d.head_sha.slice(0, 12)}.
        </span>
      </div>

      <div style={section}>
        <b style={{ fontSize: 13 }}>Files</b>
        {d.files.map((f) => (
          <div key={f.filename} className="mono" style={{ fontSize: 11.5 }}>
            <span className="muted">{f.status}</span> {f.filename} <span style={{ color: "var(--ok, #1e8e3e)" }}>+{f.additions}</span>{" "}
            <span style={{ color: "var(--bad, #c0392b)" }}>-{f.deletions}</span>
          </div>
        ))}
      </div>

      {d.reviews.length > 0 && (
        <div style={section}>
          <b style={{ fontSize: 13 }}>Reviews</b>
          {d.reviews.map((r, i) => (
            <div key={i} style={{ fontSize: 12 }}>
              <span className="badge">{r.state}</span> {r.by} <span className="muted">{r.submitted_at}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function RunPanel({ userId, runId, catalog, run, onAsk, go }: PanelProps & { userId: string; runId: number; onAsk: (p: string) => void; go: (t: Target) => void }) {
  const [d, setD] = useState<RunDetail | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    apiGet<RunDetail>(`/api/github/run?run_id=${runId}`, userId).then(setD).catch((e: Error) => setErr(e.message));
  }, [runId, userId]);
  if (err) return <div className="badge bad">{err}</div>;
  if (!d) return <div className="muted">Reading the run and its logs...</div>;
  const failedJobs = d.jobs.filter((j) => j.conclusion === "failure");
  const label = `${d.run.name} #${d.run.run_number}`;
  const report = [
    `CI run ${label} on ${d.run.branch}: ${d.run.conclusion}.`,
    ...failedJobs.map((j) => `Job "${j.name}" failed at: ${j.failed_steps.join(", ") || "unknown step"}.\n${j.excerpt.slice(0, 25).join("\n")}`),
    d.hints.length ? `Cosmo's checks: ${d.hints.join(" ")}` : "",
  ].filter(Boolean).join("\n\n");
  return (
    <div style={{ display: "grid", gap: 10 }}>
      <div>
        <div style={{ fontWeight: 700, fontSize: 15 }}>
          {d.html_url ? <a className="text-link" href={d.html_url} target="_blank" rel="noreferrer">{label}</a> : label}
        </div>
        <div className="muted mono" style={{ fontSize: 12 }}>{d.run.branch} · {d.run.status} · {d.run.conclusion}</div>
      </div>

      {d.hints.length > 0 && (
        <div style={section}>
          <b style={{ fontSize: 13 }}>What Cosmo found (deterministic, no LLM)</b>
          {d.hints.map((h) => (
            <div key={h} style={{ fontSize: 12.5 }}>• {h}</div>
          ))}
        </div>
      )}

      {failedJobs.length === 0 && <div className="muted">No failed jobs in this run.</div>}
      {failedJobs.map((j) => (
        <div key={j.id} style={section}>
          <div className="between">
            <b style={{ fontSize: 13 }}>{j.name}</b>
            {j.url && <a className="text-link" href={j.url} target="_blank" rel="noreferrer" style={{ fontSize: 12 }}>Read the full job log</a>}
          </div>
          <div style={{ fontSize: 12 }}>Failed step(s): {j.failed_steps.map((s) => <span key={s} className="badge bad" style={{ marginRight: 4 }}>{s}</span>)}</div>
          {j.log_error && <div className="muted" style={{ fontSize: 12 }}>{j.log_error}</div>}
          {j.excerpt.length > 0 && (
            <pre className="mono" style={{ fontSize: 11, maxHeight: 260, overflow: "auto", margin: 0, border: "1px solid var(--line)", borderRadius: 8, padding: 8 }}>
              {j.excerpt.join("\n")}
            </pre>
          )}
        </div>
      ))}

      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        <ActionButton catalog={catalog} action="github.rerun" onClick={() => run({ action: "github.rerun", params: { run_id: runId, failed_only: true } })}>
          Re-run failed jobs
        </ActionButton>
        <button type="button" className="btn" style={{ fontSize: 12, padding: "4px 10px" }} onClick={() => onAsk(`Explain this CI failure and propose the exact code fix (file and change):\n\n${report}`)}>
          Ask Cosmo to explain and propose a fix
        </button>
        <ActionButton catalog={catalog} action="github.fix_pr" primary onClick={() => go({ kind: "fix", title: `Fix CI: ${label}`, body: report.slice(0, 3000), branch: `ci-run-${d.run.run_number}` })}>
          Fix in a PR
        </ActionButton>
        <ActionButton catalog={catalog} action="github.issue_create" onClick={() => go({ kind: "new_issue", title: `CI failure: ${label}`, body: `${report.slice(0, 6000)}\n\nRun: ${d.html_url}` })}>
          Create issue
        </ActionButton>
      </div>
    </div>
  );
}

function IssuePanel({ issue, catalog, run, onAsk, go }: PanelProps & { issue: GitHubIssue; onAsk: (p: string) => void; go: (t: Target) => void }) {
  const [body, setBody] = useState("");
  const n = issue.number;
  return (
    <div style={{ display: "grid", gap: 10 }}>
      <div>
        <div style={{ fontWeight: 700, fontSize: 15 }}>
          #{n} ·{" "}
          {issue.html_url ? <a className="text-link" href={issue.html_url} target="_blank" rel="noreferrer">{issue.title}</a> : issue.title}
        </div>
        <div className="muted" style={{ fontSize: 12 }}>{issue.state} · {issue.labels.join(", ") || "no labels"} · {issue.comments} comment(s)</div>
      </div>
      {issue.body && (
        <div style={{ ...section, whiteSpace: "pre-wrap", fontSize: 12.5, maxHeight: 320, overflow: "auto", display: "block" }}>{issue.body}</div>
      )}
      <div style={section}>
        <textarea style={ta} value={body} onChange={(e) => setBody(e.target.value)} placeholder="Write a comment..." />
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <ActionButton catalog={catalog} action="github.comment" onClick={() => run({ action: "github.comment", params: { number: n, body } })}>
            Comment
          </ActionButton>
          {issue.state === "open" ? (
            <>
              <ActionButton catalog={catalog} action="github.issue_state" onClick={() => run({ action: "github.issue_state", params: { number: n, state: "closed", reason: "completed" } })}>
                Close as done
              </ActionButton>
              <ActionButton catalog={catalog} action="github.issue_state" onClick={() => run({ action: "github.issue_state", params: { number: n, state: "closed", reason: "not_planned" } })}>
                Close as not planned
              </ActionButton>
            </>
          ) : (
            <ActionButton catalog={catalog} action="github.issue_state" onClick={() => run({ action: "github.issue_state", params: { number: n, state: "open" } })}>
              Reopen
            </ActionButton>
          )}
          <button type="button" className="btn" style={{ fontSize: 12, padding: "4px 10px" }} onClick={() => onAsk(`Help me resolve GitHub issue #${n} "${issue.title}". Propose the exact code change.\n\n${issue.body.slice(0, 4000)}`)}>
            Ask Cosmo
          </button>
          <ActionButton catalog={catalog} action="github.fix_pr" primary onClick={() => go({ kind: "fix", title: `Fix #${n}: ${issue.title}`.slice(0, 200), body: `Closes #${n}`, branch: `issue-${n}` })}>
            Fix in a PR
          </ActionButton>
        </div>
      </div>
    </div>
  );
}

function NewIssuePanel({ initial, catalog, run }: PanelProps & { initial: { title?: string; body?: string } }) {
  const [title, setTitle] = useState(initial.title || "");
  const [body, setBody] = useState(initial.body || "");
  const [labels, setLabels] = useState("bug");
  return (
    <div style={{ display: "grid", gap: 8 }}>
      <b style={{ fontSize: 15 }}>New issue</b>
      <input style={inp} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title" />
      <textarea style={{ ...ta, minHeight: 200 }} value={body} onChange={(e) => setBody(e.target.value)} placeholder="Describe the problem, where it fails and what done looks like" />
      <input style={inp} value={labels} onChange={(e) => setLabels(e.target.value)} placeholder="Labels, comma separated" />
      <div>
        <ActionButton catalog={catalog} action="github.issue_create" primary onClick={() => run({ action: "github.issue_create", params: { title, body, labels: labels.split(",").map((s) => s.trim()).filter(Boolean) } })}>
          Preview and create
        </ActionButton>
      </div>
    </div>
  );
}

function FixPrPanel({ userId, initial, catalog, run }: PanelProps & { userId: string; initial: { title?: string; body?: string; branch?: string; base?: string } }) {
  const [base, setBase] = useState(initial.base || "main");
  const [branch, setBranch] = useState(initial.branch || "");
  const [title, setTitle] = useState(initial.title || "");
  const [body, setBody] = useState(initial.body || "");
  const [path, setPath] = useState("");
  const [files, setFiles] = useState<{ path: string; content: string }[]>([]);
  const [err, setErr] = useState("");

  async function load() {
    setErr("");
    if (!path.trim()) return;
    try {
      const f = await apiGet<{ path: string; exists: boolean; content: string }>(`/api/github/file?path=${encodeURIComponent(path.trim())}&ref=${encodeURIComponent(base)}`, userId);
      setFiles((prev) => [...prev.filter((x) => x.path !== f.path), { path: f.path, content: f.content }]);
      if (!f.exists) setErr(`${f.path} doesn't exist on ${base}; it will be created.`);
      setPath("");
    } catch (e) {
      setErr((e as Error).message);
    }
  }

  return (
    <div style={{ display: "grid", gap: 8 }}>
      <b style={{ fontSize: 15 }}>Fix in a pull request</b>
      <span className="muted" style={{ fontSize: 12 }}>
        Edit the files here. Cosmo opens a new <span className="mono">cosmo-fix/…</span> branch and a PR; nothing is pushed to the base branch.
      </span>
      <div className="row" style={{ gap: 6 }}>
        <input style={inp} value={base} onChange={(e) => setBase(e.target.value)} placeholder="Base branch" title="Base branch" />
        <input style={inp} value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="New branch name" title="New branch (cosmo-fix/ is added)" />
      </div>
      <input style={inp} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="PR title" />
      <textarea style={ta} value={body} onChange={(e) => setBody(e.target.value)} placeholder="PR description (what failed, what this changes)" />
      <div className="row" style={{ gap: 6 }}>
        <input style={inp} value={path} onChange={(e) => setPath(e.target.value)} placeholder="File path, e.g. eval/test_e2e_workflows.py" onKeyDown={(e) => e.key === "Enter" && load()} />
        <button type="button" className="btn" style={{ fontSize: 12, whiteSpace: "nowrap" }} onClick={load}>
          Load file
        </button>
      </div>
      {err && <div className="badge warn" style={{ whiteSpace: "normal" }}>{err}</div>}
      {files.map((f, i) => (
        <div key={f.path} style={section}>
          <div className="between">
            <span className="mono" style={{ fontSize: 12 }}>{f.path}</span>
            <button type="button" className="btn" style={{ fontSize: 11.5, padding: "2px 8px" }} onClick={() => setFiles((prev) => prev.filter((_, k) => k !== i))}>
              Remove
            </button>
          </div>
          <textarea
            className="mono"
            style={{ ...ta, minHeight: 260, fontSize: 11.5 }}
            value={f.content}
            spellCheck={false}
            onChange={(e) => setFiles((prev) => prev.map((x, k) => (k === i ? { ...x, content: e.target.value } : x)))}
          />
        </div>
      ))}
      <div>
        <ActionButton
          catalog={catalog}
          action="github.fix_pr"
          primary
          onClick={() => run({ action: "github.fix_pr", params: { base, branch, title, body, edits: files } })}
        >
          Preview diff and open PR
        </ActionButton>
      </div>
    </div>
  );
}
