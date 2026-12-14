"use client";
import { useState } from "react";
import type { ArtifactSpec } from "@/lib/types";
import { CheckIcon, CloseIcon, CopyIcon } from "./AppIcons";

export function ArtifactInspectorPane({
  artifact,
  onClose,
}: {
  artifact: ArtifactSpec;
  onClose: () => void;
}) {
  const [viewMode, setViewMode] = useState<"preview" | "data">("preview");
  const [copiedJson, setCopiedJson] = useState(false);

  async function handleCopyJson() {
    const raw = JSON.stringify(artifact, null, 2);
    try {
      await navigator.clipboard.writeText(raw);
      setCopiedJson(true);
      setTimeout(() => setCopiedJson(false), 1500);
    } catch {
      // Best-effort clipboard
    }
  }

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel" style={{ width: "min(620px, 100vw)" }} onClick={(e) => e.stopPropagation()}>
        <div className="between" style={{ marginBottom: 14, paddingBottom: 10, borderBottom: "1px solid var(--line)", gap: 8 }}>
          <div style={{ minWidth: 0 }}>
            <div className="muted" style={{ fontSize: 11, fontWeight: 600 }}>
              COMPOSABLE ARTIFACT · {artifact.artifact_id}
            </div>
            <h3 style={{ margin: "2px 0 0", fontSize: 15, overflow: "hidden", textOverflow: "ellipsis" }}>
              {artifact.title}
            </h3>
          </div>
          <div className="row" style={{ gap: 6, flexShrink: 0 }}>
            <button
              type="button"
              className={`btn ${viewMode === "preview" ? "btn-primary" : ""}`}
              style={{ fontSize: 12, padding: "4px 10px" }}
              onClick={() => setViewMode("preview")}
            >
              Preview
            </button>
            <button
              type="button"
              className={`btn ${viewMode === "data" ? "btn-primary" : ""}`}
              style={{ fontSize: 12, padding: "4px 10px" }}
              onClick={() => setViewMode("data")}
            >
              Data
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label="Close artifact preview" title="Close">
              <CloseIcon size={16} />
            </button>
          </div>
        </div>

        {viewMode === "preview" ? (
          <div>
            <div className="muted" style={{ fontSize: 12.5, marginBottom: 12 }}>
              {artifact.subtitle}
            </div>
            <div style={{ overflowX: "auto" }}>
              <table className="matrix-table">
                <thead>
                  <tr>
                    <th>Parameter / Item</th>
                    {artifact.columns.map((col) => (
                      <th key={col}>{col}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {artifact.rows.map((r, ri) => (
                    <tr key={ri}>
                      <td style={{ fontWeight: 600 }}>{r.label}</td>
                      {r.cells.map((cell, ci) => {
                        const cls =
                          cell.tone === "bad"
                            ? "matrix-cell-bad"
                            : cell.tone === "warn"
                            ? "matrix-cell-warn"
                            : cell.tone === "ok"
                            ? "matrix-cell-ok"
                            : "";
                        return (
                          <td key={ci} className={cls}>
                            {cell.text}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {artifact.summary_note && (
              <div className="muted" style={{ fontSize: 11.5, marginTop: 10 }}>
                {artifact.summary_note}
              </div>
            )}
          </div>
        ) : (
          <div>
            <div className="between" style={{ marginBottom: 8 }}>
              <span className="muted" style={{ fontSize: 12 }}>Structured Artifact JSON</span>
              <button type="button" className="btn" style={{ fontSize: 12 }} onClick={handleCopyJson}>
                {copiedJson ? <CheckIcon size={13} /> : <CopyIcon size={13} />}
                <span>{copiedJson ? "Copied" : "Copy JSON"}</span>
              </button>
            </div>
            <pre
              className="mono"
              style={{
                background: "var(--code-bg)",
                border: "1px solid var(--line)",
                borderRadius: 8,
                padding: 12,
                fontSize: 12,
                overflowX: "auto",
                margin: 0,
              }}
            >
              {JSON.stringify(artifact, null, 2)}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}
