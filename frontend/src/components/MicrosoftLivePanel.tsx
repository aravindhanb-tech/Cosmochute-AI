"use client";
import { useCallback, useEffect, useState } from "react";
import { apiGet, endSession } from "@/lib/api";
import { ActionButton, ActionConfirmDialog, type ActionRequest, useActionCatalog } from "./ActionConfirm";
import type { DocumentInspectResult, RoleUser } from "@/lib/types";
import { DocumentInspectorPane } from "./DocumentInspectorPane";

type MsFile = { id: string; drive_id?: string; name: string; web_url?: string; modified?: string; is_folder?: boolean; size?: number; cite?: string | null; summary?: string };
type MsSite = { id: string; name: string; web_url?: string; description?: string };
type MsDrive = { id: string; name: string; drive_type?: string; web_url?: string };
type MsTeam = { id: string; name: string; description?: string };
type MsChannel = { id: string; team_id: string; name: string; web_url?: string; membership?: string; cite?: string };
type MsMessage = { id: string; created?: string; subject?: string; text: string; web_url?: string };
type MsEvent = { subject: string; start?: string; online?: boolean; web_url?: string };
type Section<T> = { items: T[]; skipped: string | null; error: string | null };
type Listish<T> = T[] | { items?: T[]; skipped?: string };

type Overview = {
  connected: boolean;
  configured?: boolean;
  allowed_accounts_configured?: boolean;
  scopes?: string[];
  capabilities?: Record<string, boolean>;
  write_scopes_on_token?: string[];
  recent_files?: Section<MsFile>;
  sites?: Section<MsSite>;
  teams?: Section<MsTeam>;
  events?: Section<MsEvent>;
};

const box: React.CSSProperties = { border: "1px solid var(--border, #e5e5e5)", borderRadius: 10, padding: "10px 12px", minWidth: 0 };
const head: React.CSSProperties = { fontWeight: 600, fontSize: 12.5, marginBottom: 6 };
const row: React.CSSProperties = { fontSize: 12, padding: "3px 0", display: "flex", gap: 6, alignItems: "baseline", minWidth: 0 };
const linkBtn: React.CSSProperties = { background: "none", border: 0, padding: 0, color: "var(--accent, #2563eb)", cursor: "pointer", fontSize: 12, textAlign: "left" };
const fmt = (d?: string) => (d ? d.slice(0, 16).replace("T", " ") : "");

function asList<T>(r: Listish<T>): { items: T[]; skipped: string | null } {
  return Array.isArray(r) ? { items: r, skipped: null } : { items: r.items || [], skipped: r.skipped || null };
}

function Skip({ text }: { text: string | null | undefined }) {
  return text ? <div className="muted" style={{ fontSize: 11.5, fontStyle: "italic" }}>{text}</div> : null;
}

/** Live Microsoft 365 for the signed-in account only (delegated Graph v1.0). Ids come from Graph, never from config. */
export function MicrosoftLivePanel({ actor, focus }: { actor: RoleUser; focus: "m365" | "teams" }) {
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<{ items: MsFile[]; skipped: string | null } | null>(null);
  const [drives, setDrives] = useState<Record<string, { items: MsDrive[]; skipped: string | null }>>({});
  const [path, setPath] = useState<{ drive_id: string; item_id: string; name: string }[]>([]);
  const [children, setChildren] = useState<{ items: MsFile[]; skipped: string | null } | null>(null);
  const [channels, setChannels] = useState<Record<string, { items: MsChannel[]; skipped: string | null }>>({});
  const [channel, setChannel] = useState<MsChannel | null>(null);
  const [chanFiles, setChanFiles] = useState<{ items: MsFile[]; skipped: string | null } | null>(null);
  const [chanMsgs, setChanMsgs] = useState<{ items: MsMessage[]; skipped: string | null } | null>(null);
  const [cite, setCite] = useState("");
  const [citeLabel, setCiteLabel] = useState("");
  const [doc, setDoc] = useState<DocumentInspectResult | null>(null);
  const [docLoading, setDocLoading] = useState(false);
  // In-tool actions (you act, preview then confirm). Need ChannelMessage.Send / Files.ReadWrite.All consent.
  const catalog = useActionCatalog(actor.user_id);
  const [request, setRequest] = useState<ActionRequest | null>(null);
  const [postText, setPostText] = useState("");
  const [upFile, setUpFile] = useState<File | null>(null);
  const [upReplace, setUpReplace] = useState(false);
  const [upErr, setUpErr] = useState("");

  async function uploadToCurrentFolder() {
    setUpErr("");
    const cur = path[path.length - 1];
    if (!cur || !upFile) return;
    if (upFile.size > 4 * 1024 * 1024) {
      setUpErr("Files up to 4 MB can be uploaded here.");
      return;
    }
    const buf = new Uint8Array(await upFile.arrayBuffer());
    let bin = "";
    for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
    setRequest({
      action: "sharepoint.upload_file",
      params: { drive_id: cur.drive_id, parent_id: cur.item_id, filename: upFile.name, content_b64: btoa(bin), replace: upReplace },
    });
  }

  const fail = (e: unknown, fallback: string) => setError(e instanceof Error ? e.message : fallback);

  const load = useCallback(() => {
    setError("");
    apiGet<Overview>("/api/m365/overview", actor.user_id)
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not reach Microsoft 365."));
  }, [actor.user_id]);

  useEffect(() => {
    load();
  }, [load]);

  async function openSource(c: string | null | undefined, label: string) {
    if (!c) return;
    setCite(c);
    setCiteLabel(label);
    setDocLoading(true);
    try {
      setDoc(await apiGet<DocumentInspectResult>(`/api/document/inspect?cite=${encodeURIComponent(c)}`, actor.user_id));
    } catch (e) {
      setDoc({ allowed: false, resource: label, reason: e instanceof Error ? e.message : "Could not open this source.", fallback_owner: "the file owner in SharePoint" });
    } finally {
      setDocLoading(false);
    }
  }

  async function runSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    try {
      setHits(asList(await apiGet<Listish<MsFile>>(`/api/m365/search?q=${encodeURIComponent(query.trim())}`, actor.user_id)));
    } catch (err) {
      fail(err, "Search failed.");
    }
  }

  async function toggleSite(siteId: string) {
    if (drives[siteId]) {
      const next = { ...drives };
      delete next[siteId];
      setDrives(next);
      return;
    }
    try {
      const res = asList(await apiGet<Listish<MsDrive>>(`/api/m365/drives?site_id=${encodeURIComponent(siteId)}`, actor.user_id));
      setDrives({ ...drives, [siteId]: res });
    } catch (err) {
      fail(err, "Could not load document libraries.");
    }
  }

  async function browse(next: { drive_id: string; item_id: string; name: string }[]) {
    setPath(next);
    if (!next.length) {
      setChildren(null);
      return;
    }
    const cur = next[next.length - 1];
    try {
      const q = `drive_id=${encodeURIComponent(cur.drive_id)}${cur.item_id ? `&item_id=${encodeURIComponent(cur.item_id)}` : ""}`;
      setChildren(asList(await apiGet<Listish<MsFile>>(`/api/m365/children?${q}`, actor.user_id)));
    } catch (err) {
      fail(err, "Could not open folder.");
    }
  }

  async function toggleTeam(teamId: string) {
    if (channels[teamId]) {
      const next = { ...channels };
      delete next[teamId];
      setChannels(next);
      return;
    }
    try {
      const res = asList(await apiGet<Listish<MsChannel>>(`/api/m365/channels?team_id=${encodeURIComponent(teamId)}`, actor.user_id));
      setChannels({ ...channels, [teamId]: res });
    } catch (err) {
      fail(err, "Could not load channels.");
    }
  }

  async function openChannel(c: MsChannel) {
    setChannel(c);
    setChanFiles(null);
    setChanMsgs(null);
    const q = `team_id=${encodeURIComponent(c.team_id)}&channel_id=${encodeURIComponent(c.id)}`;
    apiGet<Listish<MsFile>>(`/api/m365/channel/files?${q}`, actor.user_id).then((r) => setChanFiles(asList(r))).catch((e) => fail(e, "Could not load channel files."));
    apiGet<Listish<MsMessage>>(`/api/m365/channel/messages?${q}`, actor.user_id).then((r) => setChanMsgs(asList(r))).catch((e) => fail(e, "Could not load channel messages."));
  }

  if (!data && !error) {
    return <div className="muted" style={{ fontSize: 12, padding: "8px 16px" }}>Checking your Microsoft 365 connection...</div>;
  }

  if (data && !data.connected) {
    return (
      <div style={{ ...box, margin: "10px 16px" }} className="row">
        <div style={{ flex: 1, fontSize: 12.5 }}>
          <b>Live Microsoft 365 is not connected in this session.</b>{" "}
          <span className="muted">
            {data.configured
              ? "Your Microsoft sign-in has ended. Sign in again on the login page; all tools use that one sign-in."
              : "Microsoft sign-in isn't configured on the backend yet."}
          </span>
        </div>
        {data.configured && (
          <button type="button" className="btn btn-primary" style={{ fontSize: 12 }} onClick={() => endSession()}>
            Sign in again
          </button>
        )}
      </div>
    );
  }

  const fileRow = (f: MsFile, onFolder?: () => void) => (
    <div key={`${f.drive_id}:${f.id}`} style={row}>
      <span aria-hidden>{f.is_folder ? "📁" : "📄"}</span>
      {f.is_folder && onFolder ? (
        <button type="button" style={linkBtn} onClick={onFolder}>{f.name}</button>
      ) : (
        <button type="button" style={linkBtn} title="Open in source viewer" onClick={() => openSource(f.cite, f.name)}>{f.name}</button>
      )}
      <span className="muted" style={{ whiteSpace: "nowrap" }}>· {fmt(f.modified)}</span>
      {f.web_url && <a className="muted" href={f.web_url} target="_blank" rel="noreferrer" title="Open in Microsoft 365">↗</a>}
    </div>
  );

  const files = hits ?? { items: data?.recent_files?.items ?? [], skipped: data?.recent_files?.skipped ?? null };
  const caps = data?.capabilities || {};

  return (
    <div style={{ margin: "10px 16px", display: "grid", gap: 10 }}>
      <div className="row" style={{ gap: 8, fontSize: 12.5, flexWrap: "wrap" }}>
        <span className="badge ok">Live · Microsoft Graph v1.0 · delegated</span>
        <span className="muted" style={{ flex: 1 }}>
          Signed in as <b>{actor.email || actor.name}</b> · role {actor.role} · writes only when you confirm · {Object.entries(caps).filter(([, v]) => v).map(([k]) => k.replace("_", " ")).join(", ") || "profile only"}
        </span>
        <button type="button" className="btn" style={{ fontSize: 12 }} onClick={load}>Refresh</button>
      </div>
      {(data?.write_scopes_on_token?.length ?? 0) > 0 && (
        <div className="muted" style={{ fontSize: 11.5 }}>
          Write permissions granted: {data!.write_scopes_on_token!.join(", ")}. They are used only for actions you preview and confirm.
        </div>
      )}
      <ActionConfirmDialog
        userId={actor.user_id}
        request={request}
        onClose={() => setRequest(null)}
        onDone={() => {
          setPostText("");
          setUpFile(null);
          if (channel) openChannel(channel);
          if (path.length) browse(path);
        }}
      />
      {error && <div className="badge bad" style={{ padding: "6px 10px" }}>{error}</div>}

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 10 }}>
        {focus === "m365" && (
          <>
            <div style={box}>
              <form onSubmit={runSearch} className="row" style={{ gap: 6, marginBottom: 8 }}>
                <input className="input" style={{ flex: 1, fontSize: 12.5 }} placeholder="Search SharePoint & OneDrive files..." value={query} onChange={(e) => setQuery(e.target.value)} />
                <button className="btn" type="submit" style={{ fontSize: 12 }}>Search</button>
                {hits && <button className="btn" type="button" style={{ fontSize: 12 }} onClick={() => setHits(null)}>Clear</button>}
              </form>
              <div style={head}>{hits ? `Results (${hits.items.length})` : "Recent files"}</div>
              <Skip text={files.skipped} />
              {!files.skipped && files.items.length === 0 && <div className="muted" style={{ fontSize: 12 }}>No files found.</div>}
              {files.items.slice(0, 15).map((f) => fileRow(f))}
            </div>

            <div style={box}>
              <div style={head}>SharePoint sites ({data?.sites?.items.length ?? 0})</div>
              <Skip text={data?.sites?.skipped || data?.sites?.error} />
              {(data?.sites?.items || []).slice(0, 20).map((s) => (
                <div key={s.id}>
                  <div style={row}>
                    <button type="button" className="btn" style={{ fontSize: 11.5, padding: "1px 7px" }} onClick={() => toggleSite(s.id)}>{drives[s.id] ? "▾" : "▸"}</button>
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{s.name}</span>
                    {s.web_url && <a className="muted" href={s.web_url} target="_blank" rel="noreferrer">↗</a>}
                  </div>
                  {drives[s.id] && (
                    <div style={{ paddingLeft: 26 }}>
                      <Skip text={drives[s.id].skipped} />
                      {drives[s.id].items.map((d) => (
                        <div key={d.id} style={row}>
                          <span aria-hidden>🗂</span>
                          <button type="button" style={linkBtn} onClick={() => browse([{ drive_id: d.id, item_id: "", name: `${s.name} › ${d.name}` }])}>{d.name}</button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>

            {path.length > 0 && (
              <div style={{ ...box, gridColumn: "1 / -1" }}>
                <div className="row" style={{ gap: 4, fontSize: 12, marginBottom: 6, flexWrap: "wrap" }}>
                  {path.map((p, i) => (
                    <span key={`${p.drive_id}:${p.item_id}`}>
                      {i > 0 && " › "}
                      <button type="button" style={linkBtn} onClick={() => browse(path.slice(0, i + 1))}>{p.name}</button>
                    </span>
                  ))}
                  <button type="button" className="btn" style={{ fontSize: 11.5, marginLeft: "auto" }} onClick={() => browse([])}>Close</button>
                </div>
                {!children && <div className="muted" style={{ fontSize: 12 }}>Loading...</div>}
                <Skip text={children?.skipped} />
                {children && !children.skipped && children.items.length === 0 && <div className="muted" style={{ fontSize: 12 }}>This folder is empty.</div>}
                {children?.items.map((f) =>
                  fileRow(f, () => browse([...path, { drive_id: f.drive_id || path[path.length - 1].drive_id, item_id: f.id, name: f.name }]))
                )}
                <div className="row" style={{ gap: 6, marginTop: 8, flexWrap: "wrap", fontSize: 12, borderTop: "1px solid var(--line, #eee)", paddingTop: 8 }}>
                  <b>Upload here</b>
                  <input type="file" onChange={(e) => setUpFile(e.target.files?.[0] || null)} style={{ fontSize: 12 }} />
                  <label className="row" style={{ gap: 4 }}>
                    <input type="checkbox" checked={upReplace} onChange={(e) => setUpReplace(e.target.checked)} /> replace if it exists
                  </label>
                  <ActionButton catalog={catalog} action="sharepoint.upload_file" onClick={uploadToCurrentFolder}>
                    Preview upload
                  </ActionButton>
                  {upErr && <span className="badge bad">{upErr}</span>}
                </div>
              </div>
            )}
          </>
        )}

        {focus === "teams" && (
          <>
            <div style={box}>
              <div style={head}>Your Teams ({data?.teams?.items.length ?? 0})</div>
              <Skip text={data?.teams?.skipped || data?.teams?.error} />
              {(data?.teams?.items || []).map((t) => (
                <div key={t.id} style={{ fontSize: 12, padding: "3px 0" }}>
                  <button type="button" className="btn" style={{ fontSize: 11.5, padding: "2px 8px" }} onClick={() => toggleTeam(t.id)}>
                    {channels[t.id] ? "▾" : "▸"} {t.name}
                  </button>
                  {channels[t.id] && (
                    <div style={{ paddingLeft: 22 }}>
                      <Skip text={channels[t.id].skipped} />
                      {channels[t.id].items.map((c) => (
                        <div key={c.id} style={row}>
                          #
                          <button type="button" style={linkBtn} onClick={() => openChannel(c)}>{c.name}</button>
                          {c.membership && c.membership !== "standard" && <span className="badge" style={{ fontSize: 10 }}>{c.membership}</span>}
                          <button type="button" className="muted" style={{ ...linkBtn, color: "inherit" }} title="Open in source viewer" onClick={() => openSource(c.cite, `${t.name} › ${c.name}`)}>⧉</button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
              <div className="muted" style={{ fontSize: 11, marginTop: 6 }}>Private 1:1 and group chats are never read.</div>
            </div>

            {channel && (
              <div style={box}>
                <div className="between" style={head}>
                  <span># {channel.name}</span>
                  <button type="button" className="btn" style={{ fontSize: 11.5 }} onClick={() => setChannel(null)}>Close</button>
                </div>
                <div style={{ fontWeight: 600, fontSize: 12, margin: "6px 0 4px" }}>Channel files</div>
                {!chanFiles && <div className="muted" style={{ fontSize: 12 }}>Loading...</div>}
                <Skip text={chanFiles?.skipped} />
                {chanFiles && !chanFiles.skipped && chanFiles.items.length === 0 && <div className="muted" style={{ fontSize: 12 }}>No files.</div>}
                {chanFiles?.items.slice(0, 15).map((f) => fileRow(f))}
                <div style={{ fontWeight: 600, fontSize: 12, margin: "10px 0 4px" }}>Post to # {channel.name}</div>
                <textarea
                  value={postText}
                  onChange={(e) => setPostText(e.target.value)}
                  placeholder="Write a message to the channel (posted as you)..."
                  style={{ width: "100%", minHeight: 60, fontSize: 12.5, padding: 6, borderRadius: 8, border: "1px solid var(--line, #ddd)", background: "transparent", color: "inherit", boxSizing: "border-box" }}
                />
                <div style={{ marginTop: 4 }}>
                  <ActionButton
                    catalog={catalog}
                    action="teams.post_message"
                    onClick={() => setRequest({ action: "teams.post_message", params: { team_id: channel.team_id, channel_id: channel.id, text: postText } })}
                  >
                    Preview post
                  </ActionButton>
                </div>
                <div style={{ fontWeight: 600, fontSize: 12, margin: "10px 0 4px" }}>Recent messages</div>
                {!chanMsgs && <div className="muted" style={{ fontSize: 12 }}>Loading...</div>}
                <Skip text={chanMsgs?.skipped} />
                {chanMsgs?.items.slice(0, 10).map((m) => (
                  <div key={m.id} style={{ fontSize: 12, padding: "4px 0", borderTop: "1px solid var(--line, #eee)" }}>
                    <span className="muted">{fmt(m.created)}</span> {m.subject && <b>{m.subject} · </b>}
                    {m.text.slice(0, 280)}
                  </div>
                ))}
              </div>
            )}
          </>
        )}

        <div style={box}>
          <div style={head}>Upcoming meetings (7 days)</div>
          <Skip text={data?.events?.skipped || data?.events?.error} />
          {!data?.events?.skipped && (data?.events?.items || []).length === 0 && <div className="muted" style={{ fontSize: 12 }}>No upcoming events.</div>}
          {(data?.events?.items || []).map((ev, i) => (
            <div key={i} style={row}>
              <b>{fmt(ev.start)}</b> <span>{ev.subject}</span>
              {ev.web_url && <a className="muted" href={ev.web_url} target="_blank" rel="noreferrer">↗</a>}
            </div>
          ))}
        </div>
      </div>

      {cite && (
        <DocumentInspectorPane
          actor={actor}
          selectedCite={citeLabel}
          docData={doc}
          loading={docLoading}
          onInspectCite={(c) => openSource(c, c)}
          onStateChanged={() => undefined}
          onClose={() => {
            setCite("");
            setDoc(null);
          }}
        />
      )}
    </div>
  );
}
