"use client";
// Shared preview -> confirm dialog for every in-tool action (GitHub, Teams, SharePoint).
// Step 1 asks the backend for a preview (exact target, diff, warnings). Step 2 runs it only when
// the person clicks Confirm; the backend re-checks role and permissions and audits the result.
import { useEffect, useState } from "react";
import { apiGet, apiPost } from "@/lib/api";

export type ActionName =
  | "github.comment"
  | "github.issue_create"
  | "github.issue_state"
  | "github.pr_review"
  | "github.pr_merge"
  | "github.rerun"
  | "github.fix_pr"
  | "teams.post_message"
  | "sharepoint.upload_file";

export type ActionRequest = { action: ActionName; params: Record<string, unknown> };

type Preview = {
  action: string;
  title: string;
  target?: string;
  summary?: [string, string][];
  body_preview?: string;
  diff?: string;
  warnings?: string[];
  blocked?: string | null;
  confirm_token: string | null;
};

type ExecResult = { ok: boolean; deduplicated: boolean; result: { url?: string | null; summary?: string } };

export type ActionCatalog = Record<string, { allowed: boolean; reason: string | null; label: string }>;

export function useActionCatalog(userId: string): ActionCatalog {
  const [cat, setCat] = useState<ActionCatalog>({});
  useEffect(() => {
    apiGet<{ actions: ActionCatalog }>("/api/actions/catalog", userId)
      .then((r) => setCat(r.actions || {}))
      .catch(() => setCat({}));
  }, [userId]);
  return cat;
}

/** Button that is disabled (with the reason as tooltip) when the person's role or Microsoft consent doesn't allow it. */
export function ActionButton({
  catalog,
  action,
  onClick,
  children,
  primary,
  danger,
}: {
  catalog: ActionCatalog;
  action: ActionName;
  onClick: () => void;
  children: React.ReactNode;
  primary?: boolean;
  danger?: boolean;
}) {
  const entry = catalog[action];
  const allowed = entry ? entry.allowed : false;
  return (
    <button
      type="button"
      className={`btn ${primary ? "btn-primary" : ""}`}
      style={{ fontSize: 12, padding: "4px 10px", ...(danger ? { color: "var(--bad, #c0392b)" } : {}) }}
      disabled={!allowed}
      title={allowed ? entry?.label : entry?.reason || "Not available for your role"}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

export function ActionConfirmDialog({
  userId,
  request,
  onClose,
  onDone,
}: {
  userId: string;
  request: ActionRequest | null;
  onClose: () => void;
  onDone?: (r: ExecResult) => void;
}) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<ExecResult | null>(null);

  useEffect(() => {
    setPreview(null);
    setError("");
    setDone(null);
    if (!request) return;
    apiPost<Preview>("/api/actions/preview", { user: userId, action: request.action, params: request.params })
      .then(setPreview)
      .catch((e: Error) => setError(e.message));
  }, [request, userId]);

  if (!request) return null;

  async function confirm() {
    if (!preview?.confirm_token) return;
    setBusy(true);
    setError("");
    try {
      const r = await apiPost<ExecResult>("/api/actions/execute", { user: userId, confirm_token: preview.confirm_token });
      setDone(r);
      onDone?.(r);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" onClick={onClose}>
      <div className={`modal-card ${preview?.diff ? "modal-wide" : ""}`} onClick={(e) => e.stopPropagation()}>
        <div className="between" style={{ gap: 8, marginBottom: 8 }}>
          <b style={{ fontSize: 14 }}>{done ? "Done" : preview ? "Review before confirming" : "Preparing preview..."}</b>
          <button type="button" className="btn" style={{ fontSize: 12 }} onClick={onClose}>
            Close
          </button>
        </div>

        {error && <div className="badge bad" style={{ whiteSpace: "normal", marginBottom: 8 }}>{error}</div>}

        {preview && !done && (
          <div style={{ display: "grid", gap: 10 }}>
            <div style={{ fontWeight: 700 }}>{preview.title}</div>
            {preview.summary && preview.summary.length > 0 && (
              <table className="data-table" style={{ fontSize: 12 }}>
                <tbody>
                  {preview.summary.map(([k, v]) => (
                    <tr key={k}>
                      <td className="muted" style={{ width: 140 }}>{k}</td>
                      <td className="mono" style={{ wordBreak: "break-word" }}>{v}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {preview.body_preview && (
              <div style={{ whiteSpace: "pre-wrap", fontSize: 12.5, border: "1px solid var(--line)", borderRadius: 8, padding: 8 }}>
                {preview.body_preview}
              </div>
            )}
            {preview.diff && (
              <pre className="mono" style={{ fontSize: 11.5, maxHeight: 360, overflow: "auto", border: "1px solid var(--line)", borderRadius: 8, padding: 8, margin: 0 }}>
                {preview.diff.split("\n").map((ln, i) => (
                  <div
                    key={i}
                    style={{
                      color: ln.startsWith("+") && !ln.startsWith("+++") ? "var(--ok, #1e8e3e)" : ln.startsWith("-") && !ln.startsWith("---") ? "var(--bad, #c0392b)" : undefined,
                    }}
                  >
                    {ln || " "}
                  </div>
                ))}
              </pre>
            )}
            {(preview.warnings || []).map((w) => (
              <div key={w} className="badge warn" style={{ whiteSpace: "normal" }}>{w}</div>
            ))}
            {preview.blocked ? (
              <div className="badge bad" style={{ whiteSpace: "normal" }}>Can't run yet: {preview.blocked}</div>
            ) : (
              <div className="row" style={{ gap: 8, justifyContent: "flex-end" }}>
                <span className="muted" style={{ fontSize: 11.5, marginRight: "auto" }}>
                  Runs once, as shown above, and is recorded in the audit ledger.
                </span>
                <button type="button" className="btn" onClick={onClose} disabled={busy}>
                  Cancel
                </button>
                <button type="button" className="btn btn-primary" onClick={confirm} disabled={busy || !preview.confirm_token}>
                  {busy ? "Running..." : "Confirm"}
                </button>
              </div>
            )}
          </div>
        )}

        {done && (
          <div style={{ display: "grid", gap: 8, fontSize: 13 }}>
            <div className="badge ok" style={{ whiteSpace: "normal" }}>
              {done.deduplicated ? "Already done earlier (not repeated)." : done.result.summary || "Completed."}
            </div>
            {done.result.url && (
              <a className="text-link" href={done.result.url} target="_blank" rel="noreferrer">
                Open the completed change
              </a>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
