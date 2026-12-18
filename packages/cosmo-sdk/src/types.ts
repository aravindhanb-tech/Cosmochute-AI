// The contract every client shares, generated from schemas/ui_blocks.schema.json (see src/generated/ui_blocks.ts).
import type {
  ApprovalCommittedEvent,
  ApprovalDiffBlock,
  ApprovalPendingEvent,
  TurnProgress,
  TurnResponse,
  WorkflowAlert,
} from "./generated/ui_blocks.js";

export type * from "./generated/ui_blocks.js";

/** Any block in `TurnResponse.ui_blocks`, discriminated on `type`. */
export type UIBlock = TurnResponse["ui_blocks"][number];
export type BlockType = UIBlock["type"];
/** One of the blocks, by its `type`. */
export type BlockOf<T extends BlockType> = Extract<UIBlock, { type: T }>;

/** What GET /api/stream sends, discriminated on `event`. */
export type StreamEvent = WorkflowAlert | ApprovalPendingEvent | ApprovalCommittedEvent | TurnProgress;
export type StreamEventName = StreamEvent["event"];

export const BLOCK_TYPES = [
  "daily_brief",
  "meeting_detail",
  "teams_summary",
  "gitlab_mr_status",
  "waypoint_milestone",
  "docling_excerpt",
  "approval_diff",
] as const satisfies readonly BlockType[];

export const STREAM_EVENTS = ["workflow_alert", "approval_pending", "approval_committed", "turn_progress"] as const satisfies readonly StreamEventName[];

export function isBlock<T extends BlockType>(block: UIBlock, type: T): block is BlockOf<T> {
  return block.type === type;
}

export function blocksOf<T extends BlockType>(turn: Pick<TurnResponse, "ui_blocks">, type: T): BlockOf<T>[] {
  return turn.ui_blocks.filter((b): b is BlockOf<T> => b.type === type);
}

/** The result of Approve & Commit. */
export interface CommitResult {
  approvalId: string;
  status: "committed" | "rejected" | "failed" | string;
  /** true when this idempotency key had already committed: nothing was sent again */
  deduplicated: boolean;
  result: unknown;
}

/** A staged change as listed for review (the same shape the turn's approval block uses). */
export type PendingChange = ApprovalDiffBlock & { createdAt: number | null; expiresInS: number | null };
