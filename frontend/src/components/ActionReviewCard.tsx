"use client";
// Review-and-approve card for actions that change something. Nothing runs from chat on its own:
// "Review changes" loads the exact change, "Approve" sends back what was reviewed, and the server
// re-checks everything and runs it exactly once. Drafts only get a short confirmation.
import { useState } from "react";
import { apiPost } from "@/lib/api";
import type { GateApproval, OsAction } from "@/lib/types";

const STATUS: Record<string, string> = {
  staged: "Waiting for your review",
  inspected: "Reviewed. Approve to go ahead",
  committed: "Done",
  rejected: "Cancelled",
  expired: "Expired",
  blocked: "Can't go ahead right now",
  failed: "Didn't go through",
};

export function ActionReviewCard({ action }: { action: OsAction }) {
  const [approval, setApproval] = useState<GateApproval | null | undefined>(action.approval);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (path: string, body: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    try {
      // A click on this card is the only way a change is reviewed or approved (never chat or voice).
      setApproval(await apiPost<GateApproval>(path, { ...body, confirmed_on_screen: true, via: "review_card" }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (action.tier === "DRAFT") {
    const draft = action.draft as { pr?: { url?: string; number?: number } } | null | undefined;
    return (
      <div className="draft-action-card" style={{ marginTop: 8 }}>
        <b style={{ fontSize: 13 }}>Draft ready</b>
        <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
          Nothing was merged, published or sent.
          {draft?.pr?.url && (
            <>
              {" "}
              <a href={draft.pr.url} target="_blank" rel="noreferrer">Open draft PR #{draft.pr.number}</a>
            </>
          )}
        </div>
      </div>
    );
  }
  if (action.tier !== "WRITE" || !approval) return null;

  const st = approval.status;
  return (
    <div className="draft-action-card" style={{ marginTop: 8 }}>
      <div className="between" style={{ marginBottom: 6, gap: 8 }}>
        <b style={{ fontSize: 13 }}>Review and approve: {approval.title || action.summary}</b>
        <span className={`badge ${st === "committed" ? "ok" : st === "blocked" || st === "failed" ? "bad" : "warn"}`}>
          {STATUS[st] || st}
        </span>
      </div>

      {approval.summary && approval.summary.length > 0 && (
        <div style={{ fontSize: 12.5, marginBottom: 6 }}>
          {approval.summary.map(([k, v]) => (
            <div key={k}>
              <span className="muted">{k}:</span> {v}
            </div>
          ))}
        </div>
      )}
      {approval.warnings?.map((w) => (
        <div key={w} className="muted" style={{ fontSize: 12 }}>{w}</div>
      ))}
      {approval.blocked && <div className="muted" style={{ margin: "6px 0", fontSize: 12.5 }}>{approval.blocked}</div>}

      {approval.diff !== undefined && (
        <pre
          className="mono"
          style={{ maxHeight: 320, overflow: "auto", fontSize: 11.5, background: "var(--bg-subtle)", padding: 8, borderRadius: 6 }}
        >
          {approval.diff || "(no text changes)"}
        </pre>
      )}

      <div className="row" style={{ gap: 6, justifyContent: "flex-end", marginTop: 8 }}>
        {(st === "staged" || st === "inspected") && (
          <button type="button" className="btn" disabled={busy}
            onClick={() => run("/api/aios/approvals/reject", { approval_id: approval.approval_id })}>
            Cancel
          </button>
        )}
        {st === "staged" && (
          <button type="button" className="btn btn-primary" disabled={busy}
            onClick={() => run("/api/aios/approvals/inspect", { approval_id: approval.approval_id })}>
            Review changes
          </button>
        )}
        {st === "inspected" && (
          <button type="button" className="btn btn-primary" disabled={busy || !approval.diff_hash}
            onClick={() =>
              run("/api/aios/approvals/approve", {
                approval_id: approval.approval_id,
                idem_key: approval.idem_key,
                diff_hash: approval.diff_hash,
              })
            }>
            Approve
          </button>
        )}
      </div>
      {error && <div className="muted" style={{ marginTop: 6, fontSize: 12.5, color: "var(--bad, #c0392b)" }}>{error}</div>}
    </div>
  );
}
