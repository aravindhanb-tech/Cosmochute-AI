import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { DocumentSource, ToolRunStrip as Strip } from "@cosmo/sdk";
import { ms, safeUrl } from "../lib/format";
import { useCosmo, type Turn } from "../lib/store";
import { BLOCK_LABEL, BlockView } from "./blocks/Blocks";
import { Composer } from "./Composer";

/** Which apps and tools ran for this answer: always visible, in plain words. */
export function ToolRunStrip({ strip }: { strip: Strip }) {
  if (!strip.calls.length) return null;
  return (
    <div className="toolrun" role="list" aria-label="Tools used">
      {strip.calls.map((c, i) => (
        <span
          key={i}
          role="listitem"
          className={`toolrun-chip st-${c.status}`}
          title={[c.server && `Server: ${c.server}`, c.note, c.missing_scopes.length ? `Needs: ${c.missing_scopes.join(", ")}` : ""].filter(Boolean).join("\n")}
        >
          <span className="toolrun-app">{c.app}</span>
          <span className="toolrun-tool">{c.tool}</span>
          <span className="toolrun-ms">{ms(c.ms)}</span>
        </span>
      ))}
      <span className="toolrun-total muted small">{ms(strip.total_ms)}</span>
    </div>
  );
}

/** Rendered only when the server returned Sources, which it does only for documents actually read. */
export function Sources({ sources }: { sources: DocumentSource[] }) {
  if (!sources.length) return null;
  return (
    <aside className="sources" aria-label="Sources">
      <h4>Sources</h4>
      <ol>
        {sources.map((s) => (
          <li key={s.doc_id + s.section}>
            {safeUrl(s.url) ? (
              <a href={safeUrl(s.url)} target="_blank" rel="noreferrer noopener">
                {s.title}
              </a>
            ) : (
              <span>{s.title}</span>
            )}
            <span className="muted small">
              {s.revision && ` · Rev ${s.revision}`}
              {s.section && ` · ${s.section}`}
              {` · ${s.origin === "sharepoint" ? "SharePoint" : s.origin === "waypoint" ? "WayPoint" : "Library"}`}
            </span>
          </li>
        ))}
      </ol>
    </aside>
  );
}

function TurnView({ turn }: { turn: Turn }) {
  const { select, selection } = useCosmo();
  const [asText, setAsText] = useState(false);
  const r = turn.response;
  return (
    <article className="turn" data-turn-state={turn.state} aria-busy={turn.state === "running"}>
      <div className="you">
        <p>{turn.message}</p>
        {turn.via === "voice" && <span className="muted small">spoken</span>}
      </div>
      <div className="cosmo">
        {turn.state === "running" && (
          <p className="thinking" role="status">
            Working on it…
          </p>
        )}
        {turn.state === "error" && (
          <p className="error" role="alert">
            {turn.error}
          </p>
        )}
        {r && (
          <>
            <ToolRunStrip strip={r.tool_run} />
            {r.ui_blocks.length > 0 ? (
              <>
                {r.ui_blocks.map((b, i) => {
                  const selected = selection?.kind === "block" && selection.turnId === turn.id && selection.index === i;
                  return (
                    <div key={i} className={`block-frame${selected ? " selected" : ""}`}>
                      <BlockView block={b} />
                    </div>
                  );
                })}
                <div className="turn-actions">
                  {r.ui_blocks.map((b, i) =>
                    b.type === "approval_diff" ? null : (
                      <button key={i} className="btn btn-small btn-quiet" onClick={() => select({ kind: "block", turnId: turn.id, index: i })}>
                        Open {BLOCK_LABEL[b.type]} in Inspector
                      </button>
                    ),
                  )}
                  {r.answer_markdown && (
                    <button className="btn btn-small btn-quiet" aria-expanded={asText} onClick={() => setAsText((x) => !x)}>
                      {asText ? "Hide text version" : "Text version"}
                    </button>
                  )}
                </div>
                {asText && (
                  <div className="md">
                    <Markdown remarkPlugins={[remarkGfm]}>{r.answer_markdown}</Markdown>
                  </div>
                )}
              </>
            ) : (
              <div className="md">
                <Markdown remarkPlugins={[remarkGfm]}>{r.answer_markdown || "Done."}</Markdown>
              </div>
            )}
            <Sources sources={r.sources} />
          </>
        )}
      </div>
    </article>
  );
}

const STARTERS = ["Summarize today's brief and pending approvals", "Show my recent Teams messages", "List open GitLab merge requests", "What changed recently in WayPoint?"];

export function Conversation() {
  const { turns, send, newThread } = useCosmo();
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end", behavior: "smooth" }); // may return a Promise in newer browsers: never return it
  }, [turns]);
  return (
    <section className="conversation" aria-label="Conversation">
      <div className="conversation-scroll">
        {turns.length === 0 ? (
          <div className="empty">
            <h2>What do you need?</h2>
            <p className="muted">Ask about your meetings, Teams, GitLab, WayPoint or released documents. Changes always wait for your approval.</p>
            <div className="starters">
              {STARTERS.map((s) => (
                <button key={s} className="btn btn-quiet" onClick={() => void send(s)}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <>
            {turns.map((t) => (
              <TurnView key={t.id} turn={t} />
            ))}
            <div className="thread-actions">
              <button className="btn btn-small btn-quiet" onClick={newThread}>
                New conversation
              </button>
            </div>
          </>
        )}
        <div ref={end} />
      </div>
      <Composer />
    </section>
  );
}
