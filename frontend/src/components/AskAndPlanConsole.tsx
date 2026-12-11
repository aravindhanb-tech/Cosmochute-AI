"use client";
import { useEffect, useRef, useState } from "react";
import { apiGet, apiPost, fileHref } from "@/lib/api";
import type {
  AskResponse,
  ChatAttachment,
  ChatMessage,
  DocumentInspectResult,
  MorningBrief,
  RoleUser,
  ToolConnection,
} from "@/lib/types";
import { CloseIcon, ToolAppIcon } from "./AppIcons";
import { DocumentInspectorPane } from "./DocumentInspectorPane";

const ROLE_PROMPTS: Record<string, string[]> = {
  role_3d_cad: [
    "What is REQ-089 baseline mass?",
    "What torque for the wheel motor mount?",
    "What is the current revision of KR-ICD-MECH-001?",
  ],
  role_systems_ai: [
    "What is the ORCHID payload mass allocation?",
    "What's waiting for my approval?",
    "Prepare Friday design freeze after Housing_v4.step upload",
  ],
  role_intern: [
    "What torque for wheel hub bolts?",
    "What is the verification method for KR-PWR-042?",
    "What is the vendor pricing for housing CNC machining?",
  ],
  role_ceo: [
    "Summarize active milestones and design freeze blockers",
    "What is the vendor pricing for housing CNC machining?",
    "What's waiting for my approval?",
  ],
};

function readFileAsBase64(file: File): Promise<{ data: string; previewUrl?: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const full = String(reader.result || "");
      const data = full.includes(",") ? full.split(",")[1] : "";
      const previewUrl = file.type.startsWith("image/") && file.size < 250_000 ? full : undefined;
      resolve({ data, previewUrl });
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function renderRichText(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      return <strong key={idx}>{part.slice(2, -2)}</strong>;
    }
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      return (
        <code key={idx} style={{ background: "var(--code-bg)", padding: "1px 5px", borderRadius: 4, fontSize: 12.5 }}>
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

export function AskAndPlanConsole({
  actor,
  tools,
  briefing,
  externalPrompt,
  messages,
  onMessagesChange,
  onStateChanged,
  onToggleConnectTool,
  onOpenToolWorkspace,
  onOpenWorkflow,
}: {
  actor: RoleUser;
  tools: ToolConnection[];
  briefing?: MorningBrief | null;
  externalPrompt?: { id: number; text: string } | null;
  messages: ChatMessage[];
  onMessagesChange: (nextMsgs: ChatMessage[], firstTitle?: string) => Promise<void>;
  onStateChanged: () => void;
  onToggleConnectTool: (toolId: string, connected: boolean) => Promise<void>;
  onOpenToolWorkspace: (toolId: string) => void;
  onOpenWorkflow: (wfId: string) => void;
}) {
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState<ChatAttachment[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [commentMap, setCommentMap] = useState<Record<string, string>>({});
  const [selectedCite, setSelectedCite] = useState<string | null>(null);
  const [docData, setDocData] = useState<DocumentInspectResult | null>(null);
  const [docLoading, setDocLoading] = useState(false);

  const [plusOpen, setPlusOpen] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [connectingId, setConnectingId] = useState<string | null>(null);
  const [briefExpanded, setBriefExpanded] = useState(false);
  const [bookCallOpen, setBookCallOpen] = useState(false);
  const [callTitle, setCallTitle] = useState("");
  const [callTime, setCallTime] = useState("Today · All-Day");
  const [bookingBusy, setBookingBusy] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const plusRef = useRef<HTMLDivElement | null>(null);
  const toolsRef = useRef<HTMLDivElement | null>(null);
  const lastExternalIdRef = useRef<number>(0);

  useEffect(() => {
    function handleOutside(e: MouseEvent) {
      if (plusRef.current && !plusRef.current.contains(e.target as Node)) setPlusOpen(false);
      if (toolsRef.current && !toolsRef.current.contains(e.target as Node)) setToolsOpen(false);
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, []);

  const prompts = ROLE_PROMPTS[actor.user_id] || ROLE_PROMPTS.role_3d_cad;
  const coreTools = tools.filter((t) => t.builtin !== false);
  const connectedTools = coreTools.filter((t) => t.connected);

  async function inspectCitation(cite: string) {
    setSelectedCite(cite);
    setDocLoading(true);
    try {
      const res = await apiGet<DocumentInspectResult>(
        `/api/document/inspect?cite=${encodeURIComponent(cite)}`,
        actor.user_id
      );
      setDocData(res);
    } catch (e) {
      setDocData({
        allowed: false,
        resource: cite,
        reason: e instanceof Error ? e.message : "Failed to inspect source",
        fallback_owner: "CEO / Leadership or Systems / AI Engineer",
      });
    } finally {
      setDocLoading(false);
    }
  }

  async function handleFilesPicked(files: FileList | null) {
    if (!files || files.length === 0) return;
    setPlusOpen(false);
    const added: ChatAttachment[] = [];
    for (const file of Array.from(files)) {
      const { data, previewUrl } = await readFileAsBase64(file);
      added.push({
        name: file.name,
        mime: file.type || "application/octet-stream",
        size: file.size,
        data,
        previewUrl,
      });
    }
    setAttachments((prev) => [...prev, ...added]);
  }

  async function handleConnectAction(t: ToolConnection) {
    if (t.connected) {
      setToolsOpen(false);
      onOpenToolWorkspace(t.tool_id);
      return;
    }
    setConnectingId(t.tool_id);
    try {
      await onToggleConnectTool(t.tool_id, true);
    } finally {
      setConnectingId(null);
    }
  }

  async function ask(qText?: string) {
    const rawMsg = (qText ?? input).trim();
    const activeAtts = qText ? [] : attachments;
    if ((!rawMsg && activeAtts.length === 0) || loading) return;

    const displayPrompt =
      rawMsg || `Analyze attached file${activeAtts.length > 1 ? "s" : ""}: ${activeAtts.map((a) => a.name).join(", ")}`;

    if (!qText) {
      setInput("");
      setAttachments([]);
    }
    setPlusOpen(false);
    setToolsOpen(false);
    setError("");
    setLoading(true);

    const persistedAtts = activeAtts.map((a) => ({
      name: a.name,
      mime: a.mime,
      size: a.size,
      previewUrl: a.previewUrl,
    }));

    const withUser: ChatMessage[] = [
      ...messages,
      { who: "me", text: displayPrompt, attachments: persistedAtts.length ? persistedAtts : undefined },
    ];
    const suggestedTitle = messages.length === 0 ? displayPrompt.slice(0, 42) : undefined;
    await onMessagesChange(withUser, suggestedTitle);

    try {
      const res = await apiPost<AskResponse>("/api/chat", {
        user: actor.user_id,
        message: displayPrompt,
        attachments: activeAtts.length
          ? activeAtts.map((a) => ({ name: a.name, mime: a.mime, size: a.size, data: a.data }))
          : undefined,
      });
      await onMessagesChange([...withUser, { who: "bot", res }], suggestedTitle);
      onStateChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Request failed");
    } finally {
      setLoading(false);
    }
  }

  const askRef = useRef(ask);
  askRef.current = ask;

  useEffect(() => {
    if (externalPrompt && externalPrompt.id !== lastExternalIdRef.current && externalPrompt.text) {
      lastExternalIdRef.current = externalPrompt.id;
      askRef.current(externalPrompt.text);
    }
  }, [externalPrompt]);

  async function inspectCr(crId: string) {
    await apiPost("/api/waypoint/inspect", { user: actor.user_id, cr_id: crId });
    onStateChanged();
    await ask("What's waiting for my approval?");
  }

  async function decideCr(crId: string, action: "approve" | "reject") {
    try {
      await apiPost("/api/waypoint/decide", {
        user: actor.user_id,
        cr_id: crId,
        action,
        comment: commentMap[crId] || "",
      });
      onStateChanged();
      await ask("What's waiting for my approval?");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Action failed");
    }
  }

  async function handleBookCall(e: React.FormEvent) {
    e.preventDefault();
    if (!callTitle.trim() || bookingBusy) return;
    setBookingBusy(true);
    try {
      await apiPost("/api/calendar/book", {
        user: actor.user_id,
        title: callTitle.trim(),
        meeting_time: callTime.trim() || "Anytime",
        day_scope: "All-Day / 24x7",
      });
      setCallTitle("");
      setBookCallOpen(false);
      onStateChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to book call");
    } finally {
      setBookingBusy(false);
    }
  }

  async function decideDoc(id: string, action: "approve" | "reject") {
    try {
      await apiPost("/api/approvals/inspect", { user: actor.user_id, id });
      await apiPost("/api/decide", {
        user: actor.user_id,
        id,
        action,
        comment: commentMap[id] || "",
      });
      onStateChanged();
      await ask("What's waiting for my approval?");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Action failed");
    }
  }

  return (
    <div className="claude-canvas">
      <div className="claude-scroll">
        <div className="claude-inner">
          {messages.length === 0 && (
            <div className="claude-empty">
              <h2 style={{ margin: "0 0 6px", fontSize: 21, fontWeight: 700, letterSpacing: "-0.02em" }}>
                What can I help check, {actor.role}?
              </h2>
              <p className="muted" style={{ margin: "0 auto 14px", maxWidth: 580, fontSize: 13 }}>
                Verified answers from authorized engineering docs, specs, and live tools.
              </p>

              {/* Calm Aerospace Status Bar (SpaceX / AskBoeing pattern — expand Schedule & Priorities on demand) */}
              {briefing && (
                <div className="row" style={{ justifyContent: "center", gap: 7, flexWrap: "wrap", marginBottom: 12 }}>
                  <button
                    type="button"
                    className="tool-option-pill btn-mode"
                    onClick={() => onOpenToolWorkspace("m365")}
                  >
                    {briefing.connected_count} connected apps
                  </button>
                  {briefing.action_items.filter((a) => a.severity === "warn").map((a) => (
                    <button
                      key={a.id}
                      type="button"
                      className="badge warn"
                      style={{ cursor: "pointer" }}
                      onClick={() => onOpenToolWorkspace(a.tool_id)}
                    >
                      {a.id} pending · Open {a.tool_name} →
                    </button>
                  ))}
                  <button
                    type="button"
                    className={`tool-option-pill btn-mode ${briefExpanded ? "active" : ""}`}
                    onClick={() => setBriefExpanded(!briefExpanded)}
                  >
                    {briefExpanded ? "Hide Brief ▲" : `Today's Brief (${briefing.meetings.length} calls) ▾`}
                  </button>
                </div>
              )}

              {briefing && briefExpanded && (
                <div className="brief-shell" style={{ marginBottom: 12 }}>
                  <div className="brief-summary-bar">
                    <span>
                      {briefing.summary}
                    </span>
                    <div className="row" style={{ gap: 6 }}>
                      {briefing.auto_runs.length > 0 && (
                        <span className="badge ok">Auto-checked {briefing.auto_runs.length} workflow(s)</span>
                      )}
                    </div>
                  </div>

                  <div className="brief-grid">
                    {/* Always-On 24/7 Booked Calls & Calendar */}
                    <div className="brief-card">
                      <div className="brief-card-head">
                        <span>Calls &amp; Calendar ({briefing.meetings.length})</span>
                        <div className="row" style={{ gap: 4 }}>
                          <button
                            type="button"
                            className="btn"
                            style={{ fontSize: 11, padding: "3px 8px" }}
                            onClick={() => setBookCallOpen(!bookCallOpen)}
                          >
                            {bookCallOpen ? "Close" : "+ Book call"}
                          </button>
                          <button
                            type="button"
                            className="btn"
                            style={{ fontSize: 11, padding: "3px 8px" }}
                            onClick={() => onOpenToolWorkspace("m365")}
                          >
                            Open Calendar →
                          </button>
                        </div>
                      </div>
                      {bookCallOpen && (
                        <form onSubmit={handleBookCall} className="meeting-row" style={{ background: "var(--surface)" }}>
                          <div className="row" style={{ gap: 6 }}>
                            <input
                              className="input"
                              style={{ flex: 1, height: 30, fontSize: 12 }}
                              placeholder="Call topic (auto-prepped 24/7)..."
                              value={callTitle}
                              onChange={(e) => setCallTitle(e.target.value)}
                              required
                            />
                            <input
                              className="input"
                              style={{ width: 118, height: 30, fontSize: 12 }}
                              placeholder="Time (e.g. 9:30 PM)"
                              value={callTime}
                              onChange={(e) => setCallTime(e.target.value)}
                            />
                          </div>
                          <div>
                            <button type="submit" className="btn btn-primary" style={{ fontSize: 11, padding: "4px 9px" }} disabled={bookingBusy}>
                              {bookingBusy ? "Prepping..." : "Save & Auto-Prep Call"}
                            </button>
                          </div>
                        </form>
                      )}
                      {briefing.meetings.map((m) => (
                        <div key={m.meeting_id} className="meeting-row">
                          <div className="between">
                            <span className="badge mono">{m.time}</span>
                            <span className="muted" style={{ fontSize: 11 }}>{m.day_scope || "Today"} · {m.platform}</span>
                          </div>
                          <div style={{ fontWeight: 600, fontSize: 12.5 }}>{m.title}</div>
                          <div className="muted" style={{ fontSize: 11.5, lineHeight: 1.4 }}>{m.prep_note}</div>
                          <div className="row" style={{ marginTop: 2 }}>
                            <button
                              type="button"
                              className="btn"
                              style={{ fontSize: 11, padding: "3px 8px" }}
                              onClick={() => ask(m.prep_prompt)}
                            >
                              Prep brief
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>

                    {/* Auto-Checked Action Items */}
                    <div className="brief-card">
                      <div className="brief-card-head">
                        <span>Auto-Checked Priorities ({briefing.action_items.length})</span>
                        <button
                          type="button"
                          className="btn"
                          style={{ fontSize: 11, padding: "3px 8px" }}
                          onClick={() => onOpenToolWorkspace("waypoint")}
                        >
                          WayPoint →
                        </button>
                      </div>
                      {briefing.action_items.map((item) => (
                        <div key={item.id} className="brief-action-row">
                          <div className="between">
                            <span className={`badge ${item.severity === "warn" ? "warn" : "ok"}`}>{item.tool_name}</span>
                            <span className="muted mono" style={{ fontSize: 11 }}>{item.id}</span>
                          </div>
                          <div style={{ fontWeight: 600, fontSize: 12.5 }}>{item.title}</div>
                          <div className="muted" style={{ fontSize: 11.5, lineHeight: 1.4 }}>{item.detail}</div>
                          <div className="row" style={{ marginTop: 2 }}>
                            <button
                              type="button"
                              className="btn btn-primary"
                              style={{ fontSize: 11, padding: "3px 8px" }}
                              onClick={() => onOpenToolWorkspace(item.tool_id)}
                            >
                              {item.action_label} →
                            </button>
                            {item.chat_prompt && (
                              <button
                                type="button"
                                className="btn"
                                style={{ fontSize: 11, padding: "3px 8px" }}
                                onClick={() => ask(item.chat_prompt)}
                              >
                                Check in Chat
                              </button>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              <div className="row" style={{ justifyContent: "center", marginTop: 12 }}>
                {prompts.map((p) => (
                  <button key={p} className="btn" onClick={() => ask(p)}>
                    {p}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((entry, idx) =>
            entry.who === "me" ? (
              <div key={idx} className="msg-user">
                {entry.attachments && entry.attachments.length > 0 && (
                  <div className="row" style={{ marginBottom: 6 }}>
                    {entry.attachments.map((att, ai) =>
                      att.previewUrl ? (
                        <img
                          key={ai}
                          src={att.previewUrl}
                          alt={att.name}
                          style={{ maxWidth: 160, maxHeight: 110, borderRadius: 8, border: "1px solid var(--line)" }}
                        />
                      ) : (
                        <span key={ai} className="badge">
                          {att.name}
                        </span>
                      )
                    )}
                  </div>
                )}
                <div>{entry.text}</div>
              </div>
            ) : (
              <div key={idx} className="msg-assistant">
                {entry.res && (
                  <>
                    {entry.res.tool_steps && entry.res.tool_steps.length > 0 && (
                      <details className="claude-trace">
                        <summary className="muted" style={{ cursor: "pointer", fontSize: 12, fontWeight: 600 }}>
                          Ran {entry.res.tool_steps.length} checks · {entry.res.recall_ms} ms
                          {entry.res.zero_llm_replay ? " · Verified" : ""}
                        </summary>
                        <div style={{ marginTop: 6 }}>
                          {entry.res.tool_steps.map((st) => (
                            <div key={st.id} className="claude-step">
                              <div>
                                <span
                                  className={`badge ${
                                    st.status === "deny"
                                      ? "bad"
                                      : st.status === "warn"
                                      ? "warn"
                                      : st.status === "replay"
                                      ? "ok"
                                      : ""
                                  }`}
                                  style={{ marginRight: 6 }}
                                >
                                  {st.tool}
                                </span>
                                <span>{st.label}</span>
                              </div>
                              <div className="row" style={{ flexShrink: 0 }}>
                                {st.source_ref && (
                                  <button
                                    className="cite-chip"
                                    style={{ padding: "2px 6px", fontSize: 11 }}
                                    onClick={() => inspectCitation(st.source_ref!)}
                                  >
                                    View source
                                  </button>
                                )}
                                <span className="mono muted" style={{ fontSize: 11 }}>
                                  {st.duration_ms}ms
                                </span>
                              </div>
                            </div>
                          ))}
                        </div>
                      </details>
                    )}

                    <div style={{ whiteSpace: "pre-wrap", fontSize: 14, lineHeight: 1.6 }}>
                      {renderRichText(entry.res.answer)}
                    </div>

                    {entry.res.workflow && (
                      <div className="card" style={{ marginTop: 10 }}>
                        <div className="between" style={{ marginBottom: 8 }}>
                          <b>{entry.res.workflow.name}</b>
                          <span className="badge ok">{entry.res.workflow.nodes.length} connected nodes</span>
                        </div>
                        <div className="row" style={{ gap: 6, marginBottom: 10 }}>
                          {entry.res.workflow.nodes.map((n, ni) => (
                            <span key={n.id} className="row" style={{ gap: 4 }}>
                              <span className="badge">
                                <ToolAppIcon id={n.toolId} size={12} />
                                {n.title}
                              </span>
                              {ni < entry.res!.workflow!.nodes.length - 1 && <span className="muted">→</span>}
                            </span>
                          ))}
                        </div>
                        <div className="row">
                          <button
                            type="button"
                            className="btn btn-primary"
                            style={{ fontSize: 12 }}
                            onClick={() => onOpenWorkflow(entry.res!.workflow!.workflow_id)}
                          >
                            Open in Workflows
                          </button>
                          <button
                            type="button"
                            className="btn"
                            style={{ fontSize: 12 }}
                            onClick={() => ask(`Run workflow ${entry.res!.workflow!.name}`)}
                          >
                            ▶ Run Workflow
                          </button>
                        </div>
                      </div>
                    )}

                    {entry.res.fallback_owner && (
                      <div className="card" style={{ marginTop: 10, marginBottom: 0 }}>
                        <b>Escalation Contact:</b> {entry.res.fallback_owner}
                      </div>
                    )}

                    {entry.res.sources && entry.res.sources.length > 0 && (
                      <div className="row" style={{ marginTop: 10 }}>
                        {entry.res.sources.map((src) => (
                          <button
                            key={src}
                            className={`cite-chip ${selectedCite === src ? "active" : ""}`}
                            onClick={() => inspectCitation(src)}
                          >
                            {src}
                          </button>
                        ))}
                      </div>
                    )}

                    {entry.res.waypoint_crs?.map((cr) => (
                      <div key={cr.cr_id} className="card" style={{ marginTop: 10 }}>
                        <div className="between">
                          <b>
                            {cr.cr_id} · {cr.title}
                          </b>
                          <span className="badge warn">{cr.status}</span>
                        </div>
                        <div className="diff-grid">
                          <div className="diff-box base">
                            <b>Baseline ({cr.req_id})</b>
                            <div>{cr.diff.baseline}</div>
                          </div>
                          <div className="diff-box prop">
                            <b>Proposed ({cr.artifact})</b>
                            <div>{cr.diff.proposed}</div>
                          </div>
                        </div>
                        <div className="row">
                          <button className="btn" onClick={() => inspectCr(cr.cr_id)}>
                            1. Inspect Diff {cr.inspected_by ? "✓" : ""}
                          </button>
                          <input
                            className="input"
                            style={{ maxWidth: 210 }}
                            placeholder="Sign-off comment"
                            value={commentMap[cr.cr_id] || ""}
                            onChange={(e) => setCommentMap({ ...commentMap, [cr.cr_id]: e.target.value })}
                          />
                          <button
                            className="btn btn-ok"
                            disabled={!cr.inspected_by}
                            onClick={() => decideCr(cr.cr_id, "approve")}
                          >
                            2. Approve &amp; Commit
                          </button>
                          <button className="btn btn-bad" onClick={() => decideCr(cr.cr_id, "reject")}>
                            Reject
                          </button>
                        </div>
                      </div>
                    ))}

                    {entry.res.items?.map((doc) => (
                      <div key={doc.id} className="card" style={{ marginTop: 10 }}>
                        <div className="between">
                          <b>
                            {doc.doc_id} Rev {doc.revision} · {doc.title}
                          </b>
                          <span className="badge warn">{doc.status}</span>
                        </div>
                        <ul style={{ margin: "6px 0 10px 18px", padding: 0 }}>
                          {doc.summary.map((s, si) => (
                            <li key={si}>{s}</li>
                          ))}
                        </ul>
                        <div className="row">
                          <a className="btn" href={fileHref(doc.file, actor.user_id)} target="_blank" rel="noreferrer">
                            Open Document
                          </a>
                          <input
                            className="input"
                            style={{ maxWidth: 210 }}
                            placeholder="Comment (required to reject)"
                            value={commentMap[doc.id] || ""}
                            onChange={(e) => setCommentMap({ ...commentMap, [doc.id]: e.target.value })}
                          />
                          <button className="btn btn-ok" onClick={() => decideDoc(doc.id, "approve")}>
                            Approve Stage
                          </button>
                          <button className="btn btn-bad" onClick={() => decideDoc(doc.id, "reject")}>
                            Reject
                          </button>
                        </div>
                      </div>
                    ))}
                  </>
                )}
              </div>
            )
          )}
        </div>
      </div>

      {/* Claude-style Composer Dock with +, File/Image Upload, and Connected Tools */}
      <div className="claude-composer-dock">
        <div className="claude-composer-box">
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept="image/*,.pdf,.docx,.doc,.xlsx,.xls,.step,.stp,.csv,.txt,.json,.yaml,.yml,.md"
            style={{ display: "none" }}
            onChange={(e) => {
              handleFilesPicked(e.target.files);
              e.target.value = "";
            }}
          />

          {attachments.length > 0 && (
            <div className="composer-attachments">
              {attachments.map((att, i) => (
                <div key={`${att.name}-${i}`} className="att-chip">
                  {att.previewUrl ? (
                    <img src={att.previewUrl} alt={att.name} className="att-thumb" />
                  ) : (
                    <span className="mono" style={{ fontSize: 11, fontWeight: 700 }}>FILE</span>
                  )}
                  <span style={{ maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {att.name}
                  </span>
                  <button
                    type="button"
                    className="icon-btn"
                    style={{ width: 20, height: 20 }}
                    onClick={() => setAttachments((prev) => prev.filter((_, idx) => idx !== i))}
                    aria-label="Remove attachment"
                  >
                    <CloseIcon size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="claude-input-row">
            <input
              className="claude-input"
              placeholder={`Message Cosmochute as ${actor.role}...`}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && ask()}
            />
          </div>

          <div className="composer-toolbar">
            <div className="composer-left-tools">
              {/* + Plus Upload & Skills Button */}
              <div style={{ position: "relative" }} ref={plusRef}>
                <button
                  type="button"
                  className="composer-tool-btn"
                  onClick={() => {
                    setPlusOpen(!plusOpen);
                    setToolsOpen(false);
                  }}
                  aria-label="Add files, images, or skills"
                  title="Add files, images, or skills"
                >
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                    <line x1="12" y1="5" x2="12" y2="19" />
                    <line x1="5" y1="12" x2="19" y2="12" />
                  </svg>
                </button>
                {plusOpen && (
                  <div className="composer-popover">
                    <button
                      type="button"
                      className="menu-item"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      <span className="row" style={{ gap: 8 }}>
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                          <rect x="3" y="3" width="18" height="18" rx="2" />
                          <circle cx="8.5" cy="8.5" r="1.5" />
                          <polyline points="21 15 16 10 5 21" />
                        </svg>
                        <span>Upload images or files</span>
                      </span>
                    </button>
                    <div style={{ height: 1, background: "var(--line)", margin: "4px 0" }} />
                    <button
                      type="button"
                      className="menu-item"
                      onClick={() => ask("Create an automation workflow when CAD uploads to check WayPoint and notify Teams")}
                    >
                      <span className="row" style={{ gap: 8 }}>
                        <ToolAppIcon id="ai" size={15} />
                        <span>Create workflow automation</span>
                      </span>
                    </button>
                    <div style={{ height: 1, background: "var(--line)", margin: "4px 0" }} />
                    <div className="chat-section-label" style={{ padding: "2px 8px" }}>Skills &amp; Apps</div>
                    {coreTools.map((t) => (
                      <button
                        key={t.tool_id}
                        type="button"
                        className="menu-item"
                        onClick={() => {
                          setPlusOpen(false);
                          onOpenToolWorkspace(t.tool_id);
                        }}
                      >
                        <span className="row" style={{ gap: 8 }}>
                          <ToolAppIcon id={t.tool_id} size={15} />
                          <span>Open {t.name}</span>
                        </span>
                        <span className="muted" style={{ fontSize: 11 }}>{t.connected ? "Connected" : "Connect"}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Connect Tools Popover Button */}
              <div style={{ position: "relative" }} ref={toolsRef}>
                <button
                  type="button"
                  className="composer-tools-pill"
                  onClick={() => {
                    setToolsOpen(!toolsOpen);
                    setPlusOpen(false);
                  }}
                  title="Connect tools & inspect apps"
                >
                  <span className="tool-mini-stack">
                    <ToolAppIcon id="m365" size={13} />
                    <ToolAppIcon id="teams" size={13} />
                    <ToolAppIcon id="waypoint" size={13} />
                  </span>
                  <span>
                    {connectedTools.length > 0 ? `Connect tools (${connectedTools.length})` : "Connect tools"}
                  </span>
                </button>

                {toolsOpen && (
                  <div className="composer-popover" style={{ width: 300 }}>
                    <div className="between" style={{ padding: "4px 8px 6px", borderBottom: "1px solid var(--line)", marginBottom: 4 }}>
                      <span style={{ fontSize: 12, fontWeight: 700 }}>Connected Apps</span>
                      <button
                        type="button"
                        className="icon-btn"
                        style={{ width: 22, height: 22 }}
                        onClick={() => setToolsOpen(false)}
                        aria-label="Close tools menu"
                      >
                        <CloseIcon size={13} />
                      </button>
                    </div>

                    {coreTools.map((t) => (
                      <div key={t.tool_id} className="tool-pop-row">
                        <button
                          type="button"
                          className="tool-pop-open"
                          onClick={() => {
                            setToolsOpen(false);
                            onOpenToolWorkspace(t.tool_id);
                          }}
                          title={`Open ${t.name}`}
                        >
                          <ToolAppIcon id={t.tool_id} size={18} />
                          <div style={{ textAlign: "left", minWidth: 0 }}>
                            <div style={{ fontSize: 12.5, fontWeight: 600 }}>{t.name}</div>
                            <div className="muted" style={{ fontSize: 11, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                              {t.connected ? `Connected · ${t.account_email}` : t.subtitle}
                            </div>
                          </div>
                        </button>
                        <button
                          type="button"
                          className={`btn ${t.connected ? "" : "btn-primary"}`}
                          style={{ fontSize: 11, padding: "3px 9px", flexShrink: 0 }}
                          disabled={connectingId === t.tool_id}
                          onClick={() => handleConnectAction(t)}
                        >
                          {connectingId === t.tool_id ? "..." : t.connected ? "Open" : "Connect"}
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <button
              type="button"
              className="send-circle-btn"
              disabled={loading || (!input.trim() && attachments.length === 0)}
              onClick={() => ask()}
              aria-label="Send message"
              title="Send message"
            >
              {loading ? (
                <span style={{ fontSize: 12, fontWeight: 700 }}>·</span>
              ) : (
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round">
                  <line x1="12" y1="19" x2="12" y2="5" />
                  <polyline points="5 12 12 5 19 12" />
                </svg>
              )}
            </button>
          </div>

          {error && <div style={{ color: "var(--bad)", marginTop: 6, fontSize: 12 }}>{error}</div>}
        </div>
      </div>

      {selectedCite && (
        <DocumentInspectorPane
          actor={actor}
          selectedCite={selectedCite}
          docData={docData}
          loading={docLoading}
          onInspectCite={inspectCitation}
          onStateChanged={onStateChanged}
          onClose={() => {
            setSelectedCite(null);
            setDocData(null);
          }}
        />
      )}
    </div>
  );
}
