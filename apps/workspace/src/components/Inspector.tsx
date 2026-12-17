import { useEffect, useState } from "react";
import { CosmoApiError, type ApprovalDiffBlock } from "@cosmo/sdk";
import { useCosmo } from "../lib/store";
import { CloseIcon } from "./Icons";
import { BlockView } from "./blocks/Blocks";

type Step = "review" | "inspecting" | "inspected" | "committing" | "done" | "dismissed";

/** Two steps, both on screen: Inspect Diff shows the exact change, then Approve & Commit makes it, once. */
export function ApprovalReview({ approvalId }: { approvalId: string }) {
  const { client, approvalBlock, refreshApprovals, approvals } = useCosmo();
  const block = approvalBlock(approvalId);
  const [step, setStep] = useState<Step>("review");
  const [diff, setDiff] = useState<ApprovalDiffBlock | null>(null);
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const pending = approvals.some((a) => a.approval_id === approvalId);

  useEffect(() => {
    setStep("review");
    setDiff(null);
    setError("");
    setResult("");
  }, [approvalId]);

  if (!block) return <p className="muted">This change is no longer waiting for review.</p>;

  async function inspect() {
    setError("");
    setStep("inspecting");
    try {
      setDiff(await client.inspectApproval(approvalId, { confirmedOnScreen: true }));
      setStep("inspected");
    } catch (e) {
      setError(e instanceof CosmoApiError ? e.message : "The change could not be loaded.");
      setStep("review");
    }
  }

  async function commit() {
    if (!diff) return;
    setError("");
    setStep("committing");
    try {
      const r = await client.commitApproval(approvalId, diff.idempotency_key || block!.idempotency_key, {
        confirmedOnScreen: true,
        diffHash: diff.diff_hash,
      });
      setResult(r.status === "committed" ? (r.deduplicated ? "Already done. Nothing was sent again." : "Done. The change was made.") : `Finished: ${r.status}.`);
      setStep("done");
    } catch (e) {
      setError(e instanceof CosmoApiError ? e.message : "The change was not made.");
      setStep("inspected");
    } finally {
      void refreshApprovals();
    }
  }

  async function dismiss() {
    setError("");
    try {
      await client.rejectApproval(approvalId);
      setStep("dismissed");
    } catch (e) {
      setError(e instanceof CosmoApiError ? e.message : "Could not dismiss the change.");
    } finally {
      void refreshApprovals();
    }
  }

  const inspected = step === "inspected" || step === "committing";
  return (
    <section className="review" aria-label="Review change">
      <span className="eyebrow">Review change</span>
      <h3>{block.title}</h3>
      {block.target && <p className="muted small">{block.target}</p>}
      {block.summary.length > 0 && (
        <dl className="facts">
          {block.summary.map(([k, v]) => (
            <div key={k} className="fact">
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
      {block.warnings.map((w) => (
        <p key={w} className="warning">
          {w}
        </p>
      ))}

      <ol className="steps steps-live">
        <li className={inspected || step === "done" ? "done" : "current"}>
          <span className="step-n">1</span> Inspect Diff
        </li>
        <li className={step === "done" ? "done" : inspected ? "current" : ""}>
          <span className="step-n">2</span> Approve &amp; Commit
        </li>
      </ol>

      {diff && (
        <div className="diff" aria-label="Exact change">
          <pre>{diff.diff || "(no textual diff for this change)"}</pre>
          <div className="muted small">Change fingerprint {diff.diff_hash.slice(0, 12)}</div>
        </div>
      )}

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <p className="ok" role="status">
          {result}
        </p>
      )}
      {step === "dismissed" && <p role="status">Dismissed. Nothing was sent.</p>}

      {pending && step !== "done" && step !== "dismissed" && (
        <div className="review-actions">
          {!inspected ? (
            <button className="btn btn-primary" onClick={() => void inspect()} disabled={step === "inspecting"}>
              {step === "inspecting" ? "Loading…" : "Inspect Diff"}
            </button>
          ) : (
            <button className="btn btn-primary btn-commit" onClick={() => void commit()} disabled={step === "committing"}>
              {step === "committing" ? "Committing…" : "Approve & Commit"}
            </button>
          )}
          <button className="btn btn-quiet" onClick={() => void dismiss()} disabled={step === "committing"}>
            Dismiss
          </button>
        </div>
      )}
    </section>
  );
}

export function Inspector({ onClose }: { onClose: () => void }) {
  const { selection, selectedBlock } = useCosmo();
  return (
    <aside className="inspector" aria-label="Inspector">
      <header className="inspector-head">
        <h2>Inspector</h2>
        <button className="icon-btn" aria-label="Close Inspector" onClick={onClose}>
          <CloseIcon />
        </button>
      </header>
      <div className="inspector-body">
        {selection?.kind === "approval" ? (
          <ApprovalReview approvalId={selection.approvalId} />
        ) : selectedBlock ? (
          <BlockView block={selectedBlock} full />
        ) : (
          <p className="muted">Open a meeting, merge request, document or approval to see it here in full.</p>
        )}
      </div>
    </aside>
  );
}
