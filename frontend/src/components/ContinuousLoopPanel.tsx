"use client";
import { useState } from "react";
import { apiPost, fileHref } from "@/lib/api";
import type { RegisterRow, RoleUser, WaypointMilestone } from "@/lib/types";

export function ContinuousLoopPanel({
  actor,
  milestones,
  registerRows,
  onStateChanged,
}: {
  actor: RoleUser;
  milestones: WaypointMilestone[];
  registerRows: RegisterRow[];
  onStateChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const [docId, setDocId] = useState("KR-ICD-MECH-001");
  const [revision, setRevision] = useState("D");
  const [title, setTitle] = useState("Mechanical Interface Control Document");
  const [dataClass, setDataClass] = useState("general");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadStatus, setUploadStatus] = useState("");
  const [error, setError] = useState("");

  async function triggerCritic(triggerType: "cad_upload" | "eventbridge_cron") {
    setBusy(true);
    setError("");
    try {
      const res = await apiPost<Record<string, unknown>>("/api/critic/trigger", {
        user: actor.user_id,
        trigger_type: triggerType,
        artifact: "Housing_v4.step",
      });
      setResult(res);
      onStateChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to run check");
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload() {
    if (!uploadFile) {
      setError("Choose samples/Housing_v4.step or samples/KR-ICD-MECH-001_RevD.docx first.");
      return;
    }
    setBusy(true);
    setError("");
    setUploadStatus("");
    try {
      const b64 = await new Promise<string>((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
        reader.readAsDataURL(uploadFile);
      });
      const res = await apiPost<Record<string, unknown>>("/api/upload", {
        user: actor.user_id,
        filename: uploadFile.name,
        data: b64,
        doc_id: docId,
        revision,
        data_class: dataClass,
        title,
      });
      setResult(res);
      setUploadStatus(`Processed ${uploadFile.name} cleanly.`);
      onStateChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Upload failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="between" style={{ marginBottom: 12 }}>
        <div>
          <h2 style={{ margin: "0 0 2px", fontSize: 18 }}>Uploads &amp; Document Library</h2>
          <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
            Upload CAD models or new document revisions to run automated checks and stage approvals.
          </p>
        </div>
        <div className="row">
          <button className="btn btn-primary" disabled={busy} onClick={() => triggerCritic("cad_upload")}>
            Check Housing_v4.step
          </button>
          <button className="btn" disabled={busy} onClick={() => triggerCritic("eventbridge_cron")}>
            Run Milestone Check
          </button>
        </div>
      </div>

      {error && <div className="badge bad" style={{ padding: "8px 10px", marginBottom: 10 }}>{error}</div>}
      {uploadStatus && <div className="badge ok" style={{ padding: "8px 10px", marginBottom: 10 }}>{uploadStatus}</div>}

      <div className="grid-2">
        <div className="card">
          <h3 style={{ marginTop: 0, fontSize: 15 }}>Upload CAD (.step) or Revision (.docx / .pdf)</h3>
          <p className="muted" style={{ marginTop: 0, fontSize: 12.5 }}>
            Supports <span className="mono">.step</span> CAD artifacts and <span className="mono">.docx</span> / <span className="mono">.pdf</span> document revisions.
          </p>
          <input type="file" accept=".step,.stp,.pdf,.docx" onChange={(e) => setUploadFile(e.target.files?.[0] || null)} />
          <div className="grid-2" style={{ marginTop: 10 }}>
            <div>
              <label className="muted" style={{ fontSize: 12 }}>Document ID</label>
              <input className="input" value={docId} onChange={(e) => setDocId(e.target.value)} />
            </div>
            <div>
              <label className="muted" style={{ fontSize: 12 }}>Revision</label>
              <input className="input" value={revision} onChange={(e) => setRevision(e.target.value)} />
            </div>
          </div>
          <div style={{ marginTop: 8 }}>
            <label className="muted" style={{ fontSize: 12 }}>Title</label>
            <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} />
          </div>
          <div style={{ marginTop: 8 }}>
            <label className="muted" style={{ fontSize: 12 }}>Access Level</label>
            <select className="select" value={dataClass} onChange={(e) => setDataClass(e.target.value)}>
              <option value="general">general (All engineering spaces)</option>
              <option value="restricted">restricted (Systems &amp; Leadership only)</option>
            </select>
          </div>
          <button className="btn btn-primary" style={{ marginTop: 12 }} disabled={busy} onClick={handleUpload}>
            Submit Artifact
          </button>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0, fontSize: 15 }}>Active Milestones</h3>
          {milestones.map((m) => (
            <div key={m.milestone_id} className="card" style={{ marginBottom: 8 }}>
              <div className="between">
                <b style={{ fontSize: 13 }}>{m.title}</b>
                <span className={`badge ${m.status.includes("Risk") ? "warn" : "ok"}`}>{m.status}</span>
              </div>
              <div className="muted" style={{ fontSize: 11.5, marginTop: 4 }}>
                {m.milestone_id} · Due {m.due_date}
              </div>
              <div style={{ marginTop: 4, fontSize: 12.5 }}>{m.summary}</div>
            </div>
          ))}
        </div>
      </div>

      {result && (
        <div className="card">
          <div className="between">
            <h3 style={{ margin: 0, fontSize: 14 }}>Check Result</h3>
            <span className="badge ok">{String(result.latency_ms ?? "-")} ms</span>
          </div>
          <pre className="mono" style={{ fontSize: 12, overflowX: "auto", marginTop: 8 }}>
            {JSON.stringify(result, null, 2)}
          </pre>
        </div>
      )}

      <div className="card">
        <h3 style={{ marginTop: 0, fontSize: 15 }}>Released Documents</h3>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>Document</th>
                <th>Title</th>
                <th>Rev</th>
                <th>Status</th>
                <th>Released</th>
                <th>Access</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {registerRows.map((r) => (
                <tr key={`${r.doc_id}-${r.revision}`}>
                  <td className="mono">{r.doc_id}</td>
                  <td>{r.title}</td>
                  <td>{r.revision}</td>
                  <td>
                    <span className={`badge ${r.status === "Released" ? "ok" : ""}`}>{r.status}</span>
                  </td>
                  <td>{r.release_date}</td>
                  <td>{r.access_group}</td>
                  <td>
                    <a href={fileHref(r.file, actor.user_id)} target="_blank" rel="noreferrer">
                      Open
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
