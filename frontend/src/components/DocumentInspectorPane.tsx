"use client";
import { useState } from "react";
import { apiPost } from "@/lib/api";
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
  const [viewMode, setViewMode] = useState<"document" | "diff">("document");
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

  const matchedExcerpt = (docData?.highlighted_excerpt || "").trim();

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel" style={{ width: "min(620px, 100vw)" }} onClick={(e) => e.stopPropagation()}>
        <div className="between" style={{ marginBottom: 12, paddingBottom: 10, borderBottom: "1px solid var(--line)" }}>
          <div style={{ minWidth: 0 }}>
            <div className="muted" style={{ fontSize: 11, fontWeight: 600 }}>
              DOCUMENT REVIEW
            </div>
            <h3 style={{ margin: "2px 0 0", fontSize: 15, overflow: "hidden", textOverflow: "ellipsis" }}>
              {selectedCite}
            </h3>
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="Close inspector" title="Close">
            <CloseIcon size={17} />
          </button>
        </div>

        {loading && <div className="muted">Verifying permissions &amp; loading document...</div>}

        {!loading && docData && !docData.allowed && (
          <div className="card card-bad">
            <div className="badge bad" style={{ marginBottom: 6 }}>
              Access restricted
            </div>
            <div style={{ fontWeight: 700, marginBottom: 4 }}>You don&apos;t have access to this document. Ask the owner.</div>
            <div className="muted" style={{ fontSize: 12.5, marginTop: 8 }}>
              <b>Owner:</b> {docData.fallback_owner}
            </div>
          </div>
        )}

        {!loading && docData && docData.allowed && (
          <div>
            <div className="row" style={{ marginBottom: 10, gap: 6 }}>
              <span className="badge ok">Access Verified</span>
              <span className="badge">
                {docData.doc_id} · Rev {docData.revision}
              </span>
              <span className="badge">{docData.status}</span>
            </div>

            {(docData.kind === "m365_file" || docData.kind === "teams_channel") && (
              <div style={{ marginBottom: 12 }}>
                <div className="row" style={{ gap: 6, marginBottom: 8, flexWrap: "wrap" }}>
                  <span className="badge ok">Live · {docData.tool_name}</span>
                  {docData.release_date && <span className="badge">Modified {docData.release_date}</span>}
                  {docData.preview?.sharepoint_web_url && (
                    <a className="btn" style={{ fontSize: 12 }} href={docData.preview.sharepoint_web_url} target="_blank" rel="noreferrer">
                      Open in {docData.kind === "teams_channel" ? "Teams" : "SharePoint"} ↗
                    </a>
                  )}
                </div>
                {docData.preview?.embed_url && (
                  <iframe
                    title={`Preview of ${docData.title || docData.doc_id}`}
                    src={docData.preview.embed_url}
                    style={{ width: "100%", height: 360, border: "1px solid var(--line)", borderRadius: 8, background: "#fff" }}
                    sandbox="allow-scripts allow-same-origin allow-popups"
                    referrerPolicy="no-referrer"
                  />
                )}
                {(docData.thread_ids?.length ?? 0) > 0 && (
                  <div className="card card-accent" style={{ marginTop: 10 }}>
                    <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 6 }}>Digital thread</div>
                    <div className="muted" style={{ fontSize: 11.5, marginBottom: 6 }}>
                      Ids found in this source: {docData.thread_ids!.join(", ")}
                    </div>
                    {(docData.thread_links || []).length === 0 && (
                      <div className="muted" style={{ fontSize: 12 }}>No WayPoint change request or GitHub item references these ids yet.</div>
                    )}
                    {(docData.thread_links || []).map((l) => (
                      <div key={`${l.tool}:${l.id}`} className="between" style={{ fontSize: 12, padding: "3px 0", gap: 8 }}>
                        <span>
                          <b>{l.tool === "waypoint" ? "WayPoint" : "GitHub"} {l.id}</b> · {l.title} <span className="muted">({l.matched})</span>
                        </span>
                        {l.url ? (
                          <a href={l.url} target="_blank" rel="noreferrer" className="badge">{l.status} ↗</a>
                        ) : l.cite ? (
                          <button type="button" className="badge" onClick={() => onInspectCite(l.cite!)}>{l.status}</button>
                        ) : (
                          <span className="badge">{l.status}</span>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="row" style={{ marginBottom: 12, gap: 6 }}>
              <button
                type="button"
                className={`btn ${viewMode === "document" ? "btn-primary" : ""}`}
                onClick={() => setViewMode("document")}
              >
                Document View
              </button>
              <button
                type="button"
                className={`btn ${viewMode === "diff" ? "btn-primary" : ""}`}
                onClick={() => setViewMode("diff")}
              >
                Excerpts &amp; Diff
              </button>
            </div>

            {viewMode === "document" && (
              <div className="doc-paper">
                <div className="doc-paper-head">
                  <h4 className="doc-paper-title">{docData.title || docData.doc_id}</h4>
                  <div className="doc-paper-meta">
                    {docData.tool_name && <>Source: <b>{docData.tool_name}</b> · </>}
                    Document ID: <span className="mono">{docData.doc_id}</span> · Revision: <b>{docData.revision}</b> · Status: <b>{docData.status}</b>
                    {docData.release_date ? ` · Released: ${docData.release_date}` : ""}
                    {docData.released_by ? ` · Released / Approved by: ${docData.released_by}` : ""}
                    {docData.updated_by && docData.updated_by !== docData.released_by ? ` · Changed by: ${docData.updated_by}` : ""}
                  </div>
                </div>

                {docData.passages && docData.passages.length > 0 ? (
                  docData.passages.map((p, i) => {
                    const isMatched = Boolean(matchedExcerpt && p.text.trim() === matchedExcerpt);
                    return (
                      <div key={i} className={`doc-paper-section ${isMatched ? "matched" : ""}`}>
                        <div className="doc-paper-sec-title">
                          {p.section} {p.label ? `· ${p.label}` : ""}
                          {isMatched && <span className="badge ok" style={{ marginLeft: 8, fontSize: 10 }}>Cited section</span>}
                        </div>
                        <div className="doc-paper-sec-body">
                          <HighlightText text={p.text} terms={docData.highlight_terms || []} />
                        </div>
                      </div>
                    );
                  })
                ) : (
                  <div className="doc-paper-section matched">
                    <div className="doc-paper-sec-title">Released Record</div>
                    <div className="doc-paper-sec-body">
                      <HighlightText text={matchedExcerpt || docData.title || ""} terms={docData.highlight_terms || []} />
                    </div>
                  </div>
                )}
              </div>
            )}

            {viewMode === "diff" && (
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
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
