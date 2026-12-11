"use client";
import { useState } from "react";
import { apiPost, fileHref } from "@/lib/api";
import type { DocumentInspectResult, RoleUser, WaypointCR } from "@/lib/types";
import { CloseIcon } from "./AppIcons";

function HighlightText({ text, terms }: { text: string; terms: string[] }) {
  if (!terms.length) return <>{text}</>;
  const escaped = terms.filter(Boolean).map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!escaped.length) return <>{text}</>;
  const re = new RegExp(`(${escaped.join("|")})`, "gi");
  const parts = text.split(re);
  return (
    <>
      {parts.map((part, idx) =>
        terms.some((t) => t.toLowerCase() === part.toLowerCase()) ? <mark key={idx}>{part}</mark> : <span key={idx}>{part}</span>
      )}
    </>
  );
}

export function DocumentInspectorPane({
  actor,
  selectedCite,
  docData,
  loading,
  onInspectCite,
  onStateChanged,
  onClose,
}: {
  actor: RoleUser;
  selectedCite: string;
  docData: DocumentInspectResult | null;
  loading: boolean;
  onInspectCite: (cite: string) => void;
  onStateChanged: () => void;
  onClose: () => void;
}) {
  const [viewMode, setViewMode] = useState<"excerpt" | "embed">("excerpt");
  const [comment, setComment] = useState("");
  const [actionMsg, setActionMsg] = useState("");
  const [actionErr, setActionErr] = useState("");

  async function inspectCr(crId: string) {
    setActionErr("");
    setActionMsg("");
    try {
      await apiPost("/api/waypoint/inspect", { user: actor.user_id, cr_id: crId });
      setActionMsg(`Diff inspected for ${crId}.`);
      onInspectCite(selectedCite || crId);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Failed");
    }
  }

  async function decideCr(crId: string, action: "approve" | "reject") {
    setActionErr("");
    setActionMsg("");
    try {
      const updated = await apiPost<WaypointCR>("/api/waypoint/decide", {
        user: actor.user_id,
        cr_id: crId,
        action,
        comment,
      });
      setActionMsg(`${updated.cr_id} is now ${updated.status}.`);
      onInspectCite(selectedCite || crId);
      onStateChanged();
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : "Decision failed");
    }
  }

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel" onClick={(e) => e.stopPropagation()}>
        <div className="between" style={{ marginBottom: 12, paddingBottom: 10, borderBottom: "1px solid var(--line)" }}>
          <div>
            <div className="muted" style={{ fontSize: 11, fontWeight: 600 }}>
              VERIFIED SOURCE INSPECTOR
            </div>
            <h3 style={{ margin: "2px 0 0", fontSize: 15 }}>{selectedCite}</h3>
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="Close inspector" title="Close">
            <CloseIcon size={17} />
          </button>
        </div>

        {loading && <div className="muted">Verifying permissions &amp; loading source...</div>}

        {!loading && docData && !docData.allowed && (
          <div className="card card-bad">
            <div className="badge bad" style={{ marginBottom: 6 }}>
              403 · Access Denied
            </div>
            <div style={{ fontWeight: 700, marginBottom: 4 }}>Restricted Document</div>
            <div style={{ fontSize: 13 }}>{docData.reason}</div>
            <div className="muted" style={{ fontSize: 12.5, marginTop: 8 }}>
              <b>Contact / Owner:</b> {docData.fallback_owner}
            </div>
          </div>
        )}

        {!loading && docData && docData.allowed && (
          <div>
            <div className="row" style={{ marginBottom: 8 }}>
              <span className="badge ok">Access Verified</span>
              <span className="badge">
                {docData.doc_id} · Rev {docData.revision}
              </span>
              <span className="badge">{docData.status}</span>
              {docData.preview?.file_url && (
                <a
                  className="badge"
                  style={{ textDecoration: "none", color: "var(--ink)" }}
                  href={fileHref(docData.preview.file_url.replace(/^\/file\//, ""), actor.user_id)}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open Original ↗
                </a>
              )}
            </div>

            <div style={{ fontWeight: 700, marginBottom: 10 }}>{docData.title}</div>

            <div className="row" style={{ marginBottom: 12 }}>
              <button
                className={`btn ${viewMode === "excerpt" ? "btn-primary" : ""}`}
                onClick={() => setViewMode("excerpt")}
              >
                Excerpts &amp; Diff
              </button>
              <button
                className={`btn ${viewMode === "embed" ? "btn-primary" : ""}`}
                onClick={() => setViewMode("embed")}
              >
                Document Preview
              </button>
            </div>

            {viewMode === "excerpt" && (
              <div>
                {docData.highlighted_excerpt && (
                  <div className="card card-ok" style={{ marginBottom: 10 }}>
                    <div className="muted" style={{ fontSize: 11, fontWeight: 700, marginBottom: 4 }}>
                      MATCHED SOURCE EXCERPT
                    </div>
                    <div style={{ fontSize: 13 }}>
                      <HighlightText text={docData.highlighted_excerpt} terms={docData.highlight_terms || []} />
                    </div>
                  </div>
                )}

                {docData.conflicts && docData.conflicts.length > 0 && (
                  <div className="card card-accent" style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 6 }}>Tracked Parameter Checks</div>
                    {docData.conflicts.map((c) => (
                      <div key={c.param_id} className="between" style={{ fontSize: 12, padding: "3px 0" }}>
                        <span>{c.name}</span>
                        <span className={`badge ${c.status === "Nominal" || c.status === "Committed" ? "ok" : "warn"}`}>
                          {c.current_value} {c.unit} vs {c.limit_value} {c.unit} ({c.status})
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {docData.related_cr && (
                  <div className="card card-accent" style={{ marginBottom: 10 }}>
                    <div className="between">
                      <b>
                        {docData.related_cr.cr_id} · {docData.related_cr.req_id}
                      </b>
                      <span className={`badge ${docData.related_cr.status === "Committed" ? "ok" : "warn"}`}>
                        {docData.related_cr.status}
                      </span>
                    </div>
                    <div className="diff-grid">
                      <div className="diff-box base">
                        <b>Baseline</b>
                        <div>{docData.related_cr.diff.baseline}</div>
                      </div>
                      <div className="diff-box prop">
                        <b>Proposed</b>
                        <div>{docData.related_cr.diff.proposed}</div>
                      </div>
                    </div>
                    {actionMsg && <div className="badge ok" style={{ marginBottom: 6 }}>{actionMsg}</div>}
                    {actionErr && <div className="badge bad" style={{ marginBottom: 6 }}>{actionErr}</div>}
                    {docData.related_cr.status === "Pre-Staged" &&
                      actor.can_approve_stages.includes("WayPoint CR sign-off") && (
                        <div className="row">
                          <button className="btn" onClick={() => inspectCr(docData.related_cr!.cr_id)}>
                            1. Inspect Diff {docData.related_cr.inspected_by ? "✔" : ""}
                          </button>
                          <input
                            className="input"
                            style={{ flex: 1, minWidth: 120 }}
                            placeholder="Sign-off note"
                            value={comment}
                            onChange={(e) => setComment(e.target.value)}
                          />
                          <button
                            className="btn btn-ok"
                            disabled={!docData.related_cr.inspected_by}
                            onClick={() => decideCr(docData.related_cr!.cr_id, "approve")}
                          >
                            2. Approve
                          </button>
                          <button className="btn btn-bad" onClick={() => decideCr(docData.related_cr!.cr_id, "reject")}>
                            Dismiss
                          </button>
                        </div>
                      )}
                  </div>
                )}

                {docData.passages && docData.passages.length > 0 && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div className="muted" style={{ fontSize: 12, fontWeight: 600 }}>
                      Document Sections ({docData.passages.length})
                    </div>
                    {docData.passages.slice(0, 20).map((p, i) => (
                      <div
                        key={i}
                        style={{
                          padding: 8,
                          borderRadius: 7,
                          border: "1px solid var(--line)",
                          background: "var(--surface-soft)",
                          fontSize: 12,
                        }}
                      >
                        <div className="muted mono" style={{ fontSize: 11 }}>
                          {p.section} {p.label ? `· ${p.label}` : ""}
                        </div>
                        <div style={{ whiteSpace: "pre-wrap" }}>
                          <HighlightText text={p.text} terms={docData.highlight_terms || []} />
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {viewMode === "embed" && (
              <div>
                {docData.preview?.mode === "pdf_native" && docData.preview.file_url ? (
                  <iframe
                    className="pdf-frame"
                    title={`Preview ${docData.doc_id}`}
                    src={fileHref(docData.preview.file_url.replace(/^\/file\//, ""), actor.user_id)}
                  />
                ) : (
                  <pre
                    className="mono"
                    style={{
                      fontSize: 11.5,
                      background: "var(--code-bg)",
                      padding: 12,
                      borderRadius: 8,
                      overflowX: "auto",
                      maxHeight: 420,
                    }}
                  >
                    {docData.passages?.map((p) => `[${p.section}${p.label ? ` / ${p.label}` : ""}]\n${p.text}`).join("\n\n")}
                  </pre>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
