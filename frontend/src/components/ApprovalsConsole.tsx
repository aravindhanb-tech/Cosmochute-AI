"use client";
import { useState } from "react";
import { apiPost, fileHref } from "@/lib/api";
import type { ApprovalDoc, RoleUser, WaypointCR } from "@/lib/types";

export function ApprovalsConsole({
  actor,
  crs,
  docs,
  onStateChanged,
}: {
  actor: RoleUser;
  crs: WaypointCR[];
  docs: ApprovalDoc[];
  onStateChanged: () => void;
}) {
  const [comments, setComments] = useState<Record<string, string>>({});
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  async function inspectCr(crId: string) {
    setErr("");
    setMsg("");
    try {
      await apiPost("/api/waypoint/inspect", { user: actor.user_id, cr_id: crId });
      setMsg(`Step 1 complete: Diff inspected for ${crId}. Step 2 Approve & Commit is now unlocked.`);
      onStateChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to inspect diff");
    }
  }

  async function decideCr(crId: string, action: "approve" | "reject") {
    setErr("");
    setMsg("");
    try {
      const updated = await apiPost<WaypointCR>("/api/waypoint/decide", {
        user: actor.user_id,
        cr_id: crId,
        action,
        comment: comments[crId] || "",
      });
      setMsg(`WayPoint ${updated.cr_id} is now ${updated.status}.`);
      onStateChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Decision failed");
    }
  }

  async function inspectDoc(id: string) {
    setErr("");
    try {
      await apiPost("/api/approvals/inspect", { user: actor.user_id, id });
      setMsg(`Diff inspected for ${id}.`);
      onStateChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Inspect failed");
    }
  }

  async function decideDoc(id: string, action: "approve" | "reject") {
    setErr("");
    setMsg("");
    try {
      const res = await apiPost<ApprovalDoc>("/api/decide", {
        user: actor.user_id,
        id,
        action,
        comment: comments[id] || "",
      });
      setMsg(`${res.doc_id} Rev ${res.revision}: ${res.status}`);
      onStateChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Decision failed");
    }
  }

  return (
    <div>
      <div className="between" style={{ marginBottom: 10 }}>
        <div>
          <h2 style={{ margin: "0 0 2px" }}>Two-Step Approval &amp; Diff Governance Console</h2>
          <p className="muted" style={{ margin: 0 }}>
            Human Governance Boundary: AI pre-stages CRs autonomously, but committing baseline updates requires explicit Step 1 Inspect Diff -&gt; Step 2 Approve.
          </p>
        </div>
        <span className="badge brand">WayPoint Role: {actor.waypoint_role}</span>
      </div>

      {msg && <div className="card card-ok">{msg}</div>}
      {err && <div className="card card-bad">{err}</div>}

      <h3>WayPoint Change Requests ({crs.length})</h3>
      {crs.map((cr) => {
        const canAct = cr.status === "Pre-Staged" && actor.can_approve_stages.includes("WayPoint CR sign-off");
        return (
          <div key={cr.cr_id} className={`card ${cr.status === "Committed" ? "card-ok" : "card-accent"}`}>
            <div className="between">
              <b>
                {cr.cr_id} · {cr.title}
              </b>
              <span className={`badge ${cr.status === "Committed" ? "ok" : cr.status === "Rejected" ? "bad" : "warn"}`}>
                {cr.status}
              </span>
            </div>
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              Target: {cr.req_id} · Artifact: {cr.artifact} · Staged by {cr.staged_by}
              {cr.inspected_by ? ` · Inspected by ${cr.inspected_by}` : ""}
              {cr.approved_by ? ` · Approved by ${cr.approved_by}` : ""}
            </div>
            <div className="diff-grid">
              <div className="diff-box base">
                <b>Locked Baseline ({cr.diff.field})</b>
                <div>{cr.diff.baseline}</div>
              </div>
              <div className="diff-box prop">
                <b>Proposed Update</b>
                <div>{cr.diff.proposed}</div>
              </div>
            </div>
            <div className="row" style={{ marginBottom: 8 }}>
              <span className={`badge ${cr.physics_checks.schema_ok ? "ok" : "bad"}`}>
                Schema: {cr.physics_checks.schema_ok ? "Valid" : "Invalid"}
              </span>
              <span className={`badge ${cr.physics_checks.unit_margin_ok ? "ok" : "warn"}`}>
                Unit/Physics Margin: {cr.physics_checks.notes}
              </span>
            </div>
            {canAct ? (
              <div className="row">
                <button className="btn" onClick={() => inspectCr(cr.cr_id)}>
                  1. Inspect Diff {cr.inspected_by ? "✔" : ""}
                </button>
                <input
                  className="input"
                  style={{ maxWidth: 260 }}
                  placeholder="Sign-off / rejection reason"
                  value={comments[cr.cr_id] || ""}
                  onChange={(e) => setComments({ ...comments, [cr.cr_id]: e.target.value })}
                />
                <button className="btn btn-ok" disabled={!cr.inspected_by} onClick={() => decideCr(cr.cr_id, "approve")}>
                  2. Approve &amp; Commit to WayPoint
                </button>
                <button className="btn btn-bad" onClick={() => decideCr(cr.cr_id, "reject")}>
                  Reject
                </button>
              </div>
            ) : cr.status === "Pre-Staged" ? (
              <div className="muted" style={{ fontSize: 12 }}>
                Sign in as <b>Systems / AI Engineer</b> or <b>CEO / Leadership</b> to inspect and approve.
              </div>
            ) : null}
          </div>
        );
      })}

      <h3 style={{ marginTop: 18 }}>SharePoint Multi-Stage Document Approvals ({docs.length})</h3>
      {docs.length === 0 ? (
        <div className="card muted">No SharePoint draft revisions queued yet. Upload samples/KR-ICD-MECH-001_RevD.docx in Uploads.</div>
      ) : (
        docs.map((doc) => {
          const curStage = doc.stages[doc.stage];
          const myTurn =
            doc.status === "Pending" &&
            (curStage.approver === actor.user_id || actor.can_approve_stages.includes(curStage.name));
          const inspected = (doc.inspected_stages || []).some((k) => k.startsWith(`stage_${doc.stage}:`));
          return (
            <div key={doc.id} className={`card ${doc.status === "Released" ? "card-ok" : "card-accent"}`}>
              <div className="between">
                <b>
                  {doc.doc_id} Rev {doc.revision} · {doc.title}
                </b>
                <span className={`badge ${doc.status === "Released" ? "ok" : doc.status === "Rejected" ? "bad" : "warn"}`}>
                  {doc.status}
                </span>
              </div>
              <div className="row" style={{ margin: "8px 0" }}>
                {doc.stages.map((s, i) => (
                  <span
                    key={s.name}
                    className={`badge ${
                      s.decision === "Approved"
                        ? "ok"
                        : s.decision === "Rejected"
                        ? "bad"
                        : doc.status === "Pending" && i === doc.stage
                        ? "warn"
                        : ""
                    }`}
                  >
                    {i + 1}. {s.name} ({s.approver}) {s.decision ? `· ${s.decision}` : ""}
                  </span>
                ))}
              </div>
              <ul style={{ margin: "6px 0 10px 18px", padding: 0 }}>
                {doc.summary.map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
              <div className="row">
                <a className="btn" href={fileHref(doc.file, actor.user_id)} target="_blank" rel="noreferrer">
                  Open Document
                </a>
                {myTurn && (
                  <>
                    <button className="btn" onClick={() => inspectDoc(doc.id)}>
                      1. Inspect Diff {inspected ? "✔" : ""}
                    </button>
                    <input
                      className="input"
                      style={{ maxWidth: 240 }}
                      placeholder="Comment (required to reject)"
                      value={comments[doc.id] || ""}
                      onChange={(e) => setComments({ ...comments, [doc.id]: e.target.value })}
                    />
                    <button className="btn btn-ok" onClick={() => decideDoc(doc.id, "approve")}>
                      2. Approve Stage
                    </button>
                    <button className="btn btn-bad" onClick={() => decideDoc(doc.id, "reject")}>
                      Reject
                    </button>
                  </>
                )}
              </div>
            </div>
          );
        })
      )}
    </div>
  );
}
