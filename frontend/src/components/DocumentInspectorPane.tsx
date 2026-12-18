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
  const title = docData?.title || docData?.doc_id || "Document";
  const isLive = docData?.kind === "m365_file" || docData?.kind === "teams_channel";
  const openUrl = docData?.preview?.sharepoint_web_url || "";
  const pdfUrl = docData?.preview?.mode === "pdf_native" ? docData?.preview?.file_url || "" : "";
  const previewUrl = docData?.preview?.embed_url || pdfUrl;
  const summary = docData?.summary || [];
  const sections = docData?.sections || [];
  const passages = docData?.passages || [];

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel doc-pane" style={{ width: "min(720px, 100vw)" }} onClick={(e) => e.stopPropagation()}>
        <div className="doc-pane-head">
          <div style={{ minWidth: 0, flex: 1 }}>
            <div className="muted" style={{ fontSize: 11, fontWeight: 600, letterSpacing: 0.3 }}>DOCUMENT</div>
            <h3 className="doc-pane-title" title={loading ? "" : title}>{loading ? "Loading…" : title}</h3>
          </div>
          <button type="button" className="icon-btn doc-pane-close" onClick={onClose} aria-label="Close document" title="Close">
            <CloseIcon size={18} />
          </button>
        </div>

        {loading && <div className="muted">Checking your access and loading the document…</div>}
        {!loading && !docData && selectedCite && <div className="muted">This document couldn&apos;t be loaded just now.</div>}

        {!loading && docData && !docData.allowed && (
          <div className="card card-bad">
            <div className="badge bad" style={{ marginBottom: 6 }}>Access restricted</div>
            <div style={{ fontWeight: 700, marginBottom: 4 }}>You don&apos;t have access to this document. Ask the owner.</div>
            {docData.fallback_owner && (
              <div className="muted" style={{ fontSize: 12.5, marginTop: 8 }}><b>Owner:</b> {docData.fallback_owner}</div>
            )}
          </div>
        )}

        {!loading && docData && docData.allowed && (
          <div className="doc-pane-body">
            <div className="doc-pane-meta">
              {docData.tool_name && <span>{docData.tool_name}</span>}
              {docData.release_date && <span>{isLive ? "Modified" : "Released"} {docData.release_date}</span>}
              {!isLive && docData.revision && <span>Revision {docData.revision}</span>}
              {!isLive && docData.status && <span>{docData.status}</span>}
              {docData.released_by && <span>Approved by {docData.released_by}</span>}
              {openUrl && (
                <a className="text-link" href={openUrl} target="_blank" rel="noreferrer">
                  Open in {docData.kind === "teams_channel" ? "Teams" : "SharePoint"}
                </a>
              )}
            </div>

            {previewUrl && (
              <iframe
                className="doc-pane-preview"
                title={`Preview of ${title}`}
                src={previewUrl}
                sandbox="allow-scripts allow-same-origin allow-popups"
                referrerPolicy="no-referrer"
              />
            )}

            {docData.kind !== "teams_channel" && (
              <section className="doc-pane-section">
                <h4>Summary</h4>
                {summary.length > 0 ? (
                  <ul className="doc-summary">
                    {summary.map((line, i) => (
                      <li key={i}><HighlightText text={line} terms={docData.highlight_terms || []} /></li>
                    ))}
                  </ul>
                ) : (
                  <div className="muted" style={{ fontSize: 13 }}>
                    {passages.length ? "This file has no running text to summarise (it's mostly tables or figures)." : "The text of this file couldn't be read in the app."}
                    {openUrl ? " Open it in SharePoint to read it in full." : ""}
                  </div>
                )}
                <div className="muted" style={{ fontSize: 11.5, marginTop: 6 }}>Sentences taken from the document itself, in reading order.</div>
              </section>
            )}

            {matchedExcerpt && (
              <section className="doc-pane-section">
                <h4>The part your answer quoted</h4>
                <blockquote className="doc-quote">
                  <HighlightText text={matchedExcerpt} terms={docData.highlight_terms || []} />
                </blockquote>
              </section>
            )}

            {sections.length > 0 && (
              <section className="doc-pane-section">
                <h4>What&apos;s inside</h4>
                <div className="doc-sections">
                  {sections.map((h) => <span key={h} className="doc-section-chip">{h}</span>)}
                </div>
              </section>
            )}

            {(docData.thread_ids?.length ?? 0) > 0 && (
              <section className="doc-pane-section">
                <h4>Linked work items</h4>
                <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>Ids found in this file: {docData.thread_ids!.join(", ")}</div>
                {(docData.thread_links || []).length === 0 && (
                  <div className="muted" style={{ fontSize: 12 }}>No WayPoint change request or GitHub item references these ids yet.</div>
                )}
                {(docData.thread_links || []).map((l) => (
                  <div key={`${l.tool}:${l.id}`} className="between" style={{ fontSize: 12.5, padding: "3px 0", gap: 8 }}>
                    <span>
                      <b>{l.tool === "waypoint" ? "WayPoint" : "GitHub"} {l.id}</b> ·{" "}
                      {l.url ? <a className="text-link" href={l.url} target="_blank" rel="noreferrer">{l.title}</a>
                        : l.cite ? <button type="button" className="link-btn text-link" onClick={() => onInspectCite(l.cite!)}>{l.title}</button>
                        : l.title}{" "}
                      <span className="muted">({l.matched})</span>
                    </span>
                    <span className="badge">{l.status}</span>
                  </div>
                ))}
              </section>
            )}

            {docData.conflicts && docData.conflicts.length > 0 && (
              <section className="doc-pane-section">
                <h4>Tracked parameter checks</h4>
                {docData.conflicts.map((c) => (
                  <div key={c.param_id} className="between" style={{ fontSize: 12.5, padding: "3px 0" }}>
                    <span>{c.name}</span>
                    <span className={`badge ${c.status === "Nominal" || c.status === "Committed" ? "ok" : "warn"}`}>
                      {c.current_value} {c.unit} vs {c.limit_value} {c.unit} ({c.status})
                    </span>
                  </div>
                ))}
              </section>
            )}

            {docData.related_cr && (
              <section className="doc-pane-section">
                <div className="between">
                  <h4 style={{ margin: 0 }}>{docData.related_cr.cr_id} · {docData.related_cr.req_id}</h4>
                  <span className={`badge ${docData.related_cr.status === "Committed" ? "ok" : "warn"}`}>{docData.related_cr.status}</span>
                </div>
                <div className="diff-grid">
                  <div className="diff-box base"><b>Baseline</b><div>{docData.related_cr.diff.baseline}</div></div>
                  <div className="diff-box prop"><b>Proposed</b><div>{docData.related_cr.diff.proposed}</div></div>
                </div>
                {actionMsg && <div className="badge ok" style={{ marginBottom: 6 }}>{actionMsg}</div>}
                {actionErr && <div className="badge bad" style={{ marginBottom: 6 }}>{actionErr}</div>}
                {docData.related_cr.status === "Pre-Staged" && actor.can_approve_stages.includes("WayPoint CR sign-off") && (
                  <div className="row">
                    <button className="btn" onClick={() => inspectCr(docData.related_cr!.cr_id)}>
                      1. Inspect Diff {docData.related_cr.inspected_by ? "✔" : ""}
                    </button>
                    <input className="input" style={{ flex: 1, minWidth: 120 }} placeholder="Sign-off note" value={comment}
                      onChange={(e) => setComment(e.target.value)} />
                    <button className="btn btn-ok" disabled={!docData.related_cr.inspected_by}
                      onClick={() => decideCr(docData.related_cr!.cr_id, "approve")}>2. Approve</button>
                    <button className="btn btn-bad" onClick={() => decideCr(docData.related_cr!.cr_id, "reject")}>Dismiss</button>
                  </div>
                )}
              </section>
            )}

            {passages.length > 0 && (
              <details className="doc-pane-section doc-fulltext" open={!previewUrl && summary.length === 0}>
                <summary>{docData.kind === "teams_channel" ? "Channel messages and files" : `Text read from the file (${passages.length} part${passages.length === 1 ? "" : "s"})`}</summary>
                {passages.map((p, i) => (
                  <div key={i} className={`doc-paper-section ${matchedExcerpt && p.text.trim() === matchedExcerpt ? "matched" : ""}`}>
                    {(p.section || p.label) && (
                      <div className="doc-paper-sec-title">{p.section}{p.label ? ` · ${p.label}` : ""}</div>
                    )}
                    <div className="doc-paper-sec-body"><HighlightText text={p.text} terms={docData.highlight_terms || []} /></div>
                  </div>
                ))}
              </details>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
