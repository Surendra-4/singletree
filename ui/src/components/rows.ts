// The transcript's view model: which rows the folded log produces, in order, and which margin
// number each carries. A step with nothing to read lends its number to the tool call it made.

import type { OutboxMessage } from "../state/app";
import type {
  NoteItem,
  RunItem,
  StepItem,
  ToolItem,
  Transcript,
  UserItem,
} from "../state/transcript";

export type Row =
  | { type: "user"; key: string; item: UserItem; section: string | null }
  | { type: "step"; key: string; item: StepItem; section: string }
  | { type: "tool"; key: string; item: ToolItem; section: string | null; step: StepItem | null }
  | { type: "note"; key: string; item: NoteItem }
  | { type: "run"; key: string; item: RunItem }
  | { type: "fork"; key: string; parentId: string; atSeq: number }
  | { type: "queued"; key: string; item: UserItem }
  | { type: "outbox"; key: string; message: OutboxMessage };

const hasBody = (step: StepItem) =>
  step.streaming ||
  step.text.trim() !== "" ||
  step.reasoning.trim() !== "" ||
  step.error !== null ||
  step.parseError !== null;

export function buildRows(transcript: Transcript, outbox: readonly OutboxMessage[]): Row[] {
  const rows: Row[] = [];
  const { parentId, forkedAtSeq } = transcript;
  let forkPlaced = parentId === null || forkedAtSeq === null;
  let lent: StepItem | null = null;

  const placeFork = () => {
    if (!forkPlaced && parentId !== null && forkedAtSeq !== null) {
      rows.push({ type: "fork", key: "fork", parentId, atSeq: forkedAtSeq });
      forkPlaced = true;
    }
  };

  for (const item of transcript.items) {
    if (!forkPlaced && forkedAtSeq !== null && item.seq > forkedAtSeq) placeFork();
    const borrowed = item.kind === "tool" ? lent : null;
    lent = null;
    switch (item.kind) {
      case "user":
        rows.push({
          type: "user",
          key: item.key,
          item,
          section: item.runNo === null ? null : String(item.runNo),
        });
        break;
      case "step":
        if (hasBody(item))
          rows.push({ type: "step", key: item.key, item, section: `${item.runNo}.${item.stepNo}` });
        else lent = item;
        break;
      case "tool":
        rows.push({
          type: "tool",
          key: item.key,
          item,
          section: borrowed ? `${borrowed.runNo}.${borrowed.stepNo}` : null,
          step: borrowed,
        });
        break;
      case "note":
        rows.push({ type: "note", key: item.key, item });
        break;
      case "run":
        rows.push({ type: "run", key: item.key, item });
        break;
    }
  }
  placeFork();

  for (const item of transcript.queued) rows.push({ type: "queued", key: item.key, item });
  for (const message of outbox) {
    if (!transcript.messageIds.has(message.messageId)) {
      rows.push({ type: "outbox", key: `o:${message.messageId}`, message });
    }
  }
  return rows;
}
