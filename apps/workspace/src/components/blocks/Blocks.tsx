// One renderer per server-driven block. The server decides what to show; these only lay it out.
import type {
  ApprovalDiffBlock,
  DailyBriefBlock,
  DoclingExcerptBlock,
  GitLabMRStatusBlock,
  MeetingDetailBlock,
  TeamsSummaryBlock,
  UIBlock,
  WayPointMilestoneBlock,
} from "@cosmo/sdk";
import { day, plural, safeUrl, time, when } from "../../lib/format";
import { useCosmo } from "../../lib/store";

interface Props<B> {
  block: B;
  full?: boolean;
}

function Ext({ href, children }: { href: string | undefined; children: React.ReactNode }) {
  const u = safeUrl(href);
  return u ? (
    <a href={u} target="_blank" rel="noreferrer noopener">
      {children}
    </a>
  ) : (
    <>{children}</>
  );
}

function Pill({ tone, children }: { tone?: "ok" | "warn" | "bad" | "muted" | "accent"; children: React.ReactNode }) {
  return <span className={`pill pill-${tone ?? "muted"}`}>{children}</span>;
}

const rsvpTone = (r: string) => (r === "Accepted" || r === "Organizer" ? "ok" : r === "Declined" ? "bad" : r === "Tentative" ? "warn" : "muted");

// ---------------------------------------------------------------- daily brief

export function DailyBrief({ block }: Props<DailyBriefBlock>) {
  const { send, select } = useCosmo();
  return (
    <section className="block" aria-label={block.title} data-block="daily_brief">
      <header className="block-head">
        <h3>{block.title}</h3>
        {block.window && <span className="muted">{block.window}</span>}
      </header>
      {block.meetings.length > 0 ? (
        <ul className="rows">
          {block.meetings.map((m) => (
            <li key={m.event_id || m.subject + m.start} className="row">
              <div className="row-time">
                <strong>{time(m.start)}</strong>
                <span className="muted">{time(m.end)}</span>
              </div>
              <div className="row-main">
                <div className="row-title">{m.subject}</div>
                <div className="muted small">
                  {day(m.start)} · {m.organizer.name || "No organizer"} · {plural(m.attendee_count, "attendee")}
                  {m.status && m.status !== "Scheduled" ? ` · ${m.status}` : ""}
                </div>
              </div>
              <div className="row-actions">
                {safeUrl(m.join_url) && (
                  <a className="btn btn-small" href={safeUrl(m.join_url)} target="_blank" rel="noreferrer noopener">
                    Join
                  </a>
                )}
                <button className="btn btn-small btn-quiet" onClick={() => void send(`Explain the "${m.subject}" meeting`)}>
                  Details
                </button>
              </div>
            </li>
          ))}
        </ul>
      ) : block.title !== "Pending approvals" ? (
        <p className="muted">No meetings in this window.</p>
      ) : null}
      {block.pending_approvals !== null && (
        <div className="brief-approvals">
          <h4>{block.pending_approvals === 0 ? "No pending approvals" : plural(block.pending_approvals, "pending approval")}</h4>
          {block.pending_approvals === 0 ? (
            <p className="muted small">Nothing is waiting for your review.</p>
          ) : (
            <ul className="rows">
              {block.approvals.map((a) => (
                <li key={a.approval_id} className="row">
                  <div className="row-main">
                    <div className="row-title">{a.title}</div>
                    <div className="muted small">
                      {a.target} {a.inspected ? "· diff inspected" : ""}
                    </div>
                  </div>
                  <button className="btn btn-small" onClick={() => select({ kind: "approval", approvalId: a.approval_id })}>
                    Review
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- meeting details

export function MeetingDetail({ block, full }: Props<MeetingDetailBlock>) {
  const attendees = full ? block.attendees : block.attendees.slice(0, 8);
  return (
    <section className="block" aria-label="Meeting Details" data-block="meeting_detail">
      <header className="block-head">
        <div>
          <span className="eyebrow">Meeting Details</span>
          <h3>{block.subject}</h3>
        </div>
        {block.status && <Pill tone={block.status === "Cancelled" ? "bad" : "muted"}>{block.status}</Pill>}
      </header>
      <dl className="facts">
        <dt>Date &amp; time</dt>
        <dd>
          {day(block.start)}, {time(block.start)}–{time(block.end)} {block.timezone && <span className="muted">({block.timezone})</span>}
        </dd>
        {block.recurrence && (
          <>
            <dt>Recurrence</dt>
            <dd>{block.recurrence}</dd>
          </>
        )}
        <dt>Where</dt>
        <dd>
          {safeUrl(block.join_url) ? (
            <a href={safeUrl(block.join_url)} target="_blank" rel="noreferrer noopener" className="btn btn-small">
              Join meeting
            </a>
          ) : (
            block.location || <span className="muted">No location or join link in the invite</span>
          )}
        </dd>
        <dt>Organizer</dt>
        <dd>
          {block.organizer.name}
          {block.organizer.email && <span className="muted"> · {block.organizer.email}</span>}
        </dd>
        <dt>Your response</dt>
        <dd>
          <Pill tone={rsvpTone(block.your_rsvp)}>{block.your_rsvp}</Pill>
        </dd>
      </dl>
      <h4>Attendees ({block.attendees.length})</h4>
      <ul className="people">
        {attendees.map((a) => (
          <li key={a.email || a.name}>
            <span>{a.name}</span>
            {a.role === "optional" && <span className="muted small"> optional</span>}
            <Pill tone={rsvpTone(a.rsvp)}>{a.rsvp}</Pill>
          </li>
        ))}
        {attendees.length < block.attendees.length && <li className="muted small">+{block.attendees.length - attendees.length} more</li>}
      </ul>
      <h4>Agenda / Notes</h4>
      {block.agenda.length ? (
        <ul className="agenda">
          {block.agenda.map((x, i) => (
            <li key={i}>{x}</li>
          ))}
        </ul>
      ) : (
        <p className="muted">{block.agenda_note || "No agenda or description was included in this calendar invite."}</p>
      )}
      {block.attachments.length > 0 && (
        <>
          <h4>Files</h4>
          <ul className="agenda">
            {block.attachments.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
        </>
      )}
      {block.related.length > 0 && (
        <>
          <h4>Related context</h4>
          <ul className="rows">
            {block.related.map((r, i) => (
              <li key={i} className="row">
                <Pill tone="accent">{r.source}</Pill>
                <div className="row-main">
                  <div className="small">
                    <strong>{r.sender}</strong> <span className="muted">{when(r.when)}</span>
                  </div>
                  <Ext href={r.link}>{r.text}</Ext>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
      {safeUrl(block.web_link) && (
        <p className="small">
          <a href={safeUrl(block.web_link)} target="_blank" rel="noreferrer noopener">
            Open in Outlook
          </a>
        </p>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- Teams

export function TeamsSummary({ block, full }: Props<TeamsSummaryBlock>) {
  const items = full ? block.items : block.items.slice(0, 6);
  const label = block.kind === "mentions" ? "Mentions" : block.kind === "chats" ? "Chats" : "Teams messages";
  return (
    <section className="block" aria-label={label} data-block="teams_summary">
      <header className="block-head">
        <h3>{label}</h3>
        <span className="muted">
          {plural(block.total, "item")}
          {block.window ? ` · ${block.window}` : ""}
        </span>
      </header>
      {items.length === 0 ? (
        <p className="muted">Nothing new.</p>
      ) : (
        <ul className="rows">
          {items.map((m) => (
            <li key={m.ref} className="row">
              <div className="row-main">
                <div className="small">
                  <strong>{m.sender}</strong> <span className="muted">in {m.where} · {when(m.when)}</span>
                </div>
                <Ext href={m.web_url}>{m.snippet}</Ext>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- GitLab

const ciTone = (s: string) => (s === "success" || s === "passed" ? "ok" : s === "failed" ? "bad" : s ? "warn" : "muted");

export function GitLabMRStatus({ block, full }: Props<GitLabMRStatusBlock>) {
  return (
    <section className="block" aria-label="GitLab merge requests" data-block="gitlab_mr_status">
      <header className="block-head">
        <h3>GitLab merge requests</h3>
        <span className="muted">{plural(block.items.length, "merge request")}</span>
      </header>
      <ul className="rows">
        {block.items.map((m) => (
          <li key={m.mr_iid} className="row">
            <div className="row-main">
              <div className="row-title">
                <Ext href={m.web_url}>
                  !{m.mr_iid} {m.title}
                </Ext>
                {m.draft && <Pill>Draft</Pill>}
              </div>
              <div className="muted small">
                {m.author} · {m.source_branch} → {m.target_branch} · {m.state}
                {m.merge_status ? ` · ${m.merge_status.replace(/_/g, " ")}` : ""}
              </div>
            </div>
            {m.pipeline_status && <Pill tone={ciTone(m.pipeline_status)}>CI {m.pipeline_status}</Pill>}
          </li>
        ))}
      </ul>
      {block.files.length > 0 && (
        <>
          <h4>Changed files</h4>
          <ul className="files">
            {(full ? block.files : block.files.slice(0, 8)).map((f) => (
              <li key={f.path}>
                <code>{f.path}</code>
                <span className="add">+{f.additions}</span>
                <span className="del">−{f.deletions}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {block.pipelines.length > 0 && (
        <>
          <h4>Pipelines</h4>
          <ul className="rows">
            {block.pipelines.map((p) => (
              <li key={p.pipeline_id} className="row">
                <Ext href={p.web_url}>#{p.pipeline_id}</Ext>
                <span className="muted small">{p.ref}</span>
                <Pill tone={ciTone(p.status)}>{p.status}</Pill>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- WayPoint

export function WayPointMilestone({ block, full }: Props<WayPointMilestoneBlock>) {
  const items = full ? block.items : block.items.slice(0, 8);
  return (
    <section className="block" aria-label="WayPoint" data-block="waypoint_milestone">
      <header className="block-head">
        <h3>WayPoint{block.project ? ` · ${block.project}` : ""}</h3>
        <span className="muted">{plural(block.total, "item")}</span>
      </header>
      <ul className="rows">
        {items.map((w) => (
          <li key={w.waypoint_task_id} className="row">
            <code className="id">{w.waypoint_task_id}</code>
            <div className="row-main">
              <div className="row-title">{w.title}</div>
              <div className="muted small">
                {w.kind === "change_request" ? "Change request" : "Requirement"}
                {w.project ? ` · ${w.project}` : ""}
                {w.updated_at ? ` · updated ${when(w.updated_at)}` : ""}
              </div>
            </div>
            {w.status && <Pill tone={/verified|closed|approved/i.test(w.status) ? "ok" : /open|pending/i.test(w.status) ? "warn" : "muted"}>{w.status}</Pill>}
          </li>
        ))}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------- document excerpt

export function DoclingExcerpt({ block }: Props<DoclingExcerptBlock>) {
  return (
    <section className="block" aria-label={block.title} data-block="docling_excerpt">
      <header className="block-head">
        <div>
          <span className="eyebrow">Document</span>
          <h3>
            <Ext href={block.web_url}>{block.title}</Ext>
          </h3>
        </div>
        {block.revision && <Pill>Rev {block.revision}</Pill>}
      </header>
      <ol className="excerpts">
        {block.excerpts.map((x) => (
          <li key={x.n}>
            <blockquote>{x.text}</blockquote>
            {x.section && <span className="muted small">{x.section}</span>}
          </li>
        ))}
      </ol>
      {block.tables.map((t, i) => (
        <div className="table-wrap" key={i}>
          {t.caption && <div className="muted small">{t.caption}</div>}
          <table>
            <thead>
              <tr>
                {t.columns.map((c) => (
                  <th key={c}>{c}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {t.rows.map((r, j) => (
                <tr key={j}>
                  {r.map((c, k) => (
                    <td key={k}>{c}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </section>
  );
}

// ---------------------------------------------------------------- staged change (summary; review happens in the Inspector)

export function ApprovalDiff({ block }: Props<ApprovalDiffBlock>) {
  const { select, approvals } = useCosmo();
  const pending = approvals.some((a) => a.approval_id === block.approval_id);
  return (
    <section className="block block-approval" aria-label={block.title} data-block="approval_diff">
      <header className="block-head">
        <div>
          <span className="eyebrow">Needs your approval</span>
          <h3>{block.title}</h3>
        </div>
        <Pill tone={pending ? "warn" : "muted"}>{pending ? "Waiting for review" : "Closed"}</Pill>
      </header>
      {block.target && <p className="muted small">{block.target}</p>}
      {block.summary.length > 0 && (
        <dl className="facts">
          {block.summary.map(([k, v]) => (
            <div key={k} className="fact">
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
      {block.warnings.map((w) => (
        <p key={w} className="warning">
          {w}
        </p>
      ))}
      <ol className="steps" aria-label="Approval steps">
        {block.steps.map((s, i) => (
          <li key={s}>
            <span className="step-n">{i + 1}</span>
            {s}
          </li>
        ))}
      </ol>
      {pending && (
        <button className="btn btn-primary" onClick={() => select({ kind: "approval", approvalId: block.approval_id })}>
          Review change
        </button>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- dispatcher

export function BlockView({ block, full }: { block: UIBlock; full?: boolean }) {
  switch (block.type) {
    case "daily_brief":
      return <DailyBrief block={block} full={full} />;
    case "meeting_detail":
      return <MeetingDetail block={block} full={full} />;
    case "teams_summary":
      return <TeamsSummary block={block} full={full} />;
    case "gitlab_mr_status":
      return <GitLabMRStatus block={block} full={full} />;
    case "waypoint_milestone":
      return <WayPointMilestone block={block} full={full} />;
    case "docling_excerpt":
      return <DoclingExcerpt block={block} full={full} />;
    case "approval_diff":
      return <ApprovalDiff block={block} full={full} />;
    default: {
      const unknown: never = block;
      return <pre className="muted small">{JSON.stringify(unknown, null, 2)}</pre>;
    }
  }
}

export const BLOCK_LABEL: Record<UIBlock["type"], string> = {
  daily_brief: "Brief",
  meeting_detail: "Meeting",
  teams_summary: "Teams",
  gitlab_mr_status: "GitLab",
  waypoint_milestone: "WayPoint",
  docling_excerpt: "Document",
  approval_diff: "Approval",
};
