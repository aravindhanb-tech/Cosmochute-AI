"use client";
import { useEffect, useMemo, useState } from "react";
import { apiPost } from "@/lib/api";
import type { StudioArtifact, StudioSpec } from "@/lib/types";
import { CloseIcon } from "./AppIcons";

type Op = { op: "add" | "remove" | "replace"; path: string; value?: unknown };

const NOUN: Record<string, string> = { docs: "Doc", slides: "Slides", dashboard: "Dashboard", web: "Web preview" };

// Minimal JSON patch between two specs (same rules as the server: lists by position).
function diffSpec(a: unknown, b: unknown, path = ""): Op[] {
  const esc = (k: string) => k.replace(/~/g, "~0").replace(/\//g, "~1");
  if (Array.isArray(a) && Array.isArray(b)) {
    const ops: Op[] = [];
    for (let i = 0; i < Math.min(a.length, b.length); i++) ops.push(...diffSpec(a[i], b[i], `${path}/${i}`));
    for (let i = a.length; i < b.length; i++) ops.push({ op: "add", path: `${path}/${i}`, value: b[i] });
    for (let i = a.length - 1; i >= b.length; i--) ops.push({ op: "remove", path: `${path}/${i}` });
    return ops;
  }
  if (a && b && typeof a === "object" && typeof b === "object" && !Array.isArray(a) && !Array.isArray(b)) {
    const ao = a as Record<string, unknown>;
    const bo = b as Record<string, unknown>;
    const ops: Op[] = [];
    for (const k of Object.keys(ao)) {
      if (k in bo) ops.push(...diffSpec(ao[k], bo[k], `${path}/${esc(k)}`));
      else ops.push({ op: "remove", path: `${path}/${esc(k)}` });
    }
    for (const k of Object.keys(bo)) if (!(k in ao)) ops.push({ op: "add", path: `${path}/${esc(k)}`, value: bo[k] });
    return ops;
  }
  return JSON.stringify(a) === JSON.stringify(b) ? [] : [{ op: "replace", path: path || "/", value: b }];
}

function download(filename: string, mime: string, b64: string) {
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: mime }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function StudioPane({
  userId,
  artifact,
  onChange,
  onClose,
}: {
  userId: string;
  artifact: StudioArtifact;
  onChange: (a: StudioArtifact) => void;
  onClose: () => void;
}) {
  const [view, setView] = useState<StudioArtifact>(artifact);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<StudioSpec>(artifact.spec);
  const [tab, setTab] = useState<"preview" | "changes">("preview");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [webHtml, setWebHtml] = useState("");

  useEffect(() => {
    setView(artifact);
    setDraft(artifact.spec);
    setEditing(false);
    setError("");
  }, [artifact]);

  const isLatest = view.version === view.current_version;

  useEffect(() => {
    if (view.type !== "web") return;
    apiPost<{ data?: string; error?: string }>("/api/studio/export", {
      user: userId, artifact_id: view.artifact_id, format: "html", version: view.version,
    })
      .then((r) => setWebHtml(r.data ? new TextDecoder().decode(Uint8Array.from(atob(r.data), (c) => c.charCodeAt(0))) : ""))
      .catch(() => setWebHtml(""));
  }, [userId, view.artifact_id, view.version, view.type]);

  async function openVersion(v: number) {
    setError("");
    try {
      const r = await apiPost<StudioArtifact & { error?: string }>("/api/studio/get", { user: userId, artifact_id: view.artifact_id, version: v });
      if (r.error) throw new Error(r.error);
      setView(r);
      setDraft(r.spec);
      setEditing(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't open that version");
    }
  }

  async function save() {
    const patch = diffSpec(view.spec, draft);
    if (!patch.length) {
      setEditing(false);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const r = await apiPost<StudioArtifact & { error?: string }>("/api/studio/patch", {
        user: userId, artifact_id: view.artifact_id, patch, base_version: view.version, note: "Edited in Studio",
      });
      if (r.error) throw new Error(r.error);
      setView(r);
      setDraft(r.spec);
      setEditing(false);
      onChange(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  }

  async function exportAs(format: string) {
    setError("");
    try {
      const r = await apiPost<{ filename?: string; mime?: string; data?: string; error?: string }>("/api/studio/export", {
        user: userId, artifact_id: view.artifact_id, format, version: view.version,
      });
      if (r.error || !r.data) throw new Error(r.error || "Export failed");
      download(r.filename || `artifact.${format}`, r.mime || "application/octet-stream", r.data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Export failed");
    }
  }

  const spec = editing ? draft : view.spec;
  const set = (fn: (s: StudioSpec) => void) => {
    const next = JSON.parse(JSON.stringify(draft)) as StudioSpec;
    fn(next);
    setDraft(next);
  };
  const exports = useMemo(() => (view.type === "dashboard" ? ["md", "html", "csv", "json"] : ["md", "html", "json"]), [view.type]);

  return (
    <aside className="studio-pane" aria-label="Studio">
      <div className="studio-head">
        <div style={{ minWidth: 0 }}>
          <div className="muted studio-kicker">{NOUN[view.type] || "Studio"}</div>
          {editing ? (
            <input className="studio-title-input" value={draft.title} onChange={(e) => set((s) => { s.title = e.target.value; })} />
          ) : (
            <h3 className="studio-title">{view.spec.title}</h3>
          )}
        </div>
        <div className="row" style={{ gap: 6, flexShrink: 0 }}>
          <select
            className="studio-select"
            value={view.version}
            onChange={(e) => openVersion(Number(e.target.value))}
            aria-label="Version"
          >
            {view.versions.map((v) => (
              <option key={v.version} value={v.version}>
                v{v.version} · {v.author === "human" ? "you" : "Cosmo"}
              </option>
            ))}
          </select>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close Studio">
            <CloseIcon />
          </button>
        </div>
      </div>

      <div className="studio-toolbar">
        <div className="row" style={{ gap: 4 }}>
          <button type="button" className={`studio-tab ${tab === "preview" ? "on" : ""}`} onClick={() => setTab("preview")}>Preview</button>
          <button type="button" className={`studio-tab ${tab === "changes" ? "on" : ""}`} onClick={() => setTab("changes")}>
            Changes{view.changes.length ? ` (${view.changes.length})` : ""}
          </button>
        </div>
        <div className="row" style={{ gap: 6 }}>
          {editing ? (
            <>
              <button type="button" className="btn" onClick={() => { setDraft(view.spec); setEditing(false); }} disabled={busy}>Cancel</button>
              <button type="button" className="btn primary" onClick={save} disabled={busy}>{busy ? "Saving…" : "Save version"}</button>
            </>
          ) : (
            <button type="button" className="btn" onClick={() => { setTab("preview"); setEditing(true); }} disabled={!isLatest}
              title={isLatest ? "" : "Open the latest version to edit"}>
              Edit
            </button>
          )}
          <select className="studio-select" value="" onChange={(e) => e.target.value && exportAs(e.target.value)} aria-label="Export">
            <option value="">Export…</option>
            {exports.map((f) => <option key={f} value={f}>{f.toUpperCase()}</option>)}
          </select>
        </div>
      </div>

      {error && <div className="studio-error">{error}</div>}

      <div className="studio-body">
        {tab === "changes" ? (
          view.changes.length === 0 ? (
            <div className="muted" style={{ fontSize: 12.5 }}>{view.version === 1 ? "First version." : "No changes in this version."}</div>
          ) : (
            <ul className="studio-changes">
              <li className="muted">{view.note}</li>
              {view.changes.map((c, i) => (
                <li key={i}>
                  <code>{c.op}</code> {c.path}
                  {c.value !== undefined && <span className="muted"> → {typeof c.value === "string" ? c.value : JSON.stringify(c.value).slice(0, 160)}</span>}
                </li>
              ))}
            </ul>
          )
        ) : view.type === "web" && !editing ? (
          <iframe className="studio-web" title={view.spec.title} sandbox="" srcDoc={webHtml} />
        ) : view.type === "docs" ? (
          (spec.sections || []).map((s, i) => (
            <section key={i} className="studio-section">
              {editing ? (
                <>
                  <input value={s.heading} onChange={(e) => set((d) => { d.sections![i].heading = e.target.value; })} />
                  <textarea rows={4} value={s.body} onChange={(e) => set((d) => { d.sections![i].body = e.target.value; })} />
                  <button type="button" className="link-btn" onClick={() => set((d) => { d.sections!.splice(i, 1); })}>Remove section</button>
                </>
              ) : (
                <>
                  <h4>{s.heading}</h4>
                  <p style={{ whiteSpace: "pre-wrap" }}>{s.body}</p>
                </>
              )}
            </section>
          ))
        ) : view.type === "slides" ? (
          (spec.slides || []).map((s, i) => (
            <div key={i} className="studio-slide">
              <div className="muted studio-kicker">{i + 1}</div>
              {editing ? (
                <>
                  <input value={s.title} onChange={(e) => set((d) => { d.slides![i].title = e.target.value; })} />
                  <textarea rows={Math.max(3, s.bullets.length)} value={s.bullets.join("\n")}
                    onChange={(e) => set((d) => { d.slides![i].bullets = e.target.value.split("\n").filter((x) => x.trim()); })} />
                  <button type="button" className="link-btn" onClick={() => set((d) => { d.slides!.splice(i, 1); })}>Remove slide</button>
                </>
              ) : (
                <>
                  <h4>{s.title}</h4>
                  <ul>{s.bullets.map((b, j) => <li key={j}>{b}</li>)}</ul>
                </>
              )}
            </div>
          ))
        ) : view.type === "dashboard" ? (
          <>
            <div className="studio-tiles">
              {(spec.tiles || []).map((t, i) => (
                <div key={i} className="studio-tile">
                  <b>{t.value}</b>
                  {editing ? (
                    <input value={t.label} onChange={(e) => set((d) => { d.tiles![i].label = e.target.value; })} />
                  ) : (
                    <span>{t.label}</span>
                  )}
                </div>
              ))}
            </div>
            {spec.table && spec.table.columns.length > 0 && (
              <table className="studio-table">
                <thead><tr>{spec.table.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                <tbody>{spec.table.rows.map((r, i) => <tr key={i}>{r.map((x, j) => <td key={j}>{String(x)}</td>)}</tr>)}</tbody>
              </table>
            )}
          </>
        ) : (
          (spec.blocks || []).map((b, i) => (
            <div key={i} className="studio-section">
              {b.kind === "list" ? (
                editing ? (
                  <textarea rows={Math.max(3, (b.items || []).length)} value={(b.items || []).join("\n")}
                    onChange={(e) => set((d) => { d.blocks![i].items = e.target.value.split("\n").filter((x) => x.trim()); })} />
                ) : (
                  <ul>{(b.items || []).map((x, j) => <li key={j}>{x}</li>)}</ul>
                )
              ) : editing ? (
                <input value={b.text || ""} onChange={(e) => set((d) => { d.blocks![i].text = e.target.value; })} />
              ) : b.kind === "heading" ? (
                <h4>{b.text}</h4>
              ) : (
                <p>{b.text}</p>
              )}
            </div>
          ))
        )}
      </div>
    </aside>
  );
}
