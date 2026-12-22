import type { ChatMessage } from '../components/ai/chatTypes';
import type { ChatConversationDetail, PendingChatAction } from '../services/ai';
import { formatClock } from './chatFormat';

/** Terminal statuses that close a proposal (no further action possible). */
const TERMINAL_STATUSES = new Set([
  'created', 'updated', 'cancelled', 'completed', 'rejected', 'expired', 'stale', 'error',
  'superseded',
]);

const RESOLVED_CARD_LABEL: Record<string, string> = {
  created: 'Added',
  updated: 'Updated',
  cancelled: 'Cancelled',
  completed: 'Completed',
  rejected: 'Not changed',
  expired: 'Expired — ask me again',
  stale: 'Out of date — ask me again',
  superseded: 'Revised — see the updated proposal below',
  clarifying: 'Waiting for details — reply above',
  error: "Couldn't complete — ask me again",
  invalid: 'No longer available — ask me again',
  resolved: 'Selected',
  selecting: 'Waiting for your pick — reply with the number',
  unknown: 'Status unavailable — open this chat again',
};

/**
 * Status line for a non-pending card. Every known state renders
 * explicitly; an unknown status gets an attention label — never a
 * success claim.
 */
export function resolvedCardLabel(status?: string | null): string {
  return RESOLVED_CARD_LABEL[status ?? 'unknown'] ?? 'Needs attention';
}

/** Card body when the server summary is missing; the card still renders. */
export function cardSummaryFallback(status?: string | null): string {
  return status === 'selecting'
    ? 'Which task did you mean? Reply with its number.'
    : 'Proposal details are unavailable.';
}

/**
 * The confirmation-outcome bubble text for a resolved proposal, shared by the
 * live confirm/reject flow and conversation restoration so both views agree.
 * Returns null when no outcome bubble applies (still open, or a selection
 * that simply led to a new proposal).
 */
export function outcomeText(
  status: string | null | undefined,
  title?: string | null,
  retryable = false,
): string | null {
  switch (status) {
    case 'created':
      return `Done. I added${title ? ` "${title}"` : ' the task'}.`;
    case 'updated':
      return `Done. I updated${title ? ` "${title}"` : ' the task'}.`;
    case 'cancelled':
      return `Done. I cancelled${title ? ` "${title}"` : ' the task'}.`;
    case 'completed':
      return `Done. I marked${title ? ` "${title}"` : ' the task'} as completed.`;
    case 'rejected':
      return 'No problem. Nothing was changed.';
    case 'expired':
      return 'That one expired. Ask me again and I will set it up fresh.';
    case 'stale':
      return 'That task changed in the meantime. Ask me again and I will use the latest version.';
    case 'error':
      return retryable
        ? "I couldn't complete that yet. Please check the details and try confirming again."
        : "That action is no longer available. Ask me to prepare it again if you still want it.";
    case 'superseded':
      // The revised proposal below is the narration; a bubble here would
      // read as a second, contradictory outcome.
      return null;
    default:
      return null;
  }
}

function proposalStatus(
  pending: PendingChatAction | undefined,
  hasReference: boolean,
  pendingFailed: boolean,
): string | undefined {
  if (pending) {
    if (pending.tool_name === 'select_task' && pending.status === 'pending') return 'selecting';
    return pending.status;
  }
  if (!hasReference) return undefined;
  return pendingFailed ? 'unknown' : 'invalid';
}

function proposalSummary(
  pending: PendingChatAction | undefined,
  status: string | undefined,
): string | undefined {
  if (pending) return pending.summary;
  if (status === 'selecting') return 'Which task did you mean? Reply with its number.';
  if (status === 'invalid') return 'This proposal is no longer available.';
  if (status === 'unknown') return 'Proposal status could not be loaded.';
  return undefined;
}

/**
 * A failed turn kept locally so its retry bubble survives switching
 * conversations. Re-attached only to its own conversation, never mixed
 * into another one.
 */
export type FailedTurnStash = {
  user: ChatMessage;
  failed: ChatMessage;
};

/**
 * Drop stashed failures whose question already appears among restored user
 * messages: the turn either persisted despite the client error
 * (timeout-after-commit) or the user re-sent and got an answer. Keeping
 * those retries would only send duplicate turns.
 */
export function pruneStaleLocalOnly(
  stash: FailedTurnStash[],
  mapped: ChatMessage[],
): FailedTurnStash[] {
  if (stash.length === 0) return stash;
  const answered = new Set(
    mapped.filter((message) => message.role === 'user').map((message) => message.text),
  );
  return stash.filter((entry) => !answered.has(entry.user.text));
}

/**
 * Map a restored conversation to chat bubbles. Card state always derives
 * from the authoritative pending list; resolved proposals get the same
 * outcome bubble the live flow pushed, so history survives restoration.
 *
 * knownNarrated carries narration ids from already-loaded pages: a
 * paged-older restore must not re-narrate a proposal whose outcome turn
 * lives on a newer page.
 */
export function mapConversationMessages(
  detail: ChatConversationDetail,
  pendingActions: PendingChatAction[],
  pendingFailed = false,
  knownNarrated: readonly string[] = [],
): ChatMessage[] {
  const pendingById = new Map(pendingActions.map((action) => [action.id, action]));
  const narratedIds = new Set(
    detail.messages
      .map((turn) => turn.resolved_action_id)
      .filter((id): id is string => !!id)
      .concat(knownNarrated),
  );
  const mapped: ChatMessage[] = [];
  for (const turn of detail.messages) {
    const time = formatClock(turn.created_at);
    mapped.push({
      id: `${turn.id}-user`,
      role: 'user',
      text: turn.question,
      timestamp: time,
    });
    const pending = turn.pending_action_id
      ? pendingById.get(turn.pending_action_id)
      : undefined;
    const status = proposalStatus(pending, !!turn.pending_action_id, pendingFailed);
    mapped.push({
      id: `${turn.id}-ai`,
      role: 'ai',
      text: turn.response,
      timestamp: time,
      pendingActionId: turn.pending_action_id ?? undefined,
      pendingActionSummary: proposalSummary(pending, status),
      pendingActionKind: pending?.tool_name ?? null,
      pendingActionStatus: status,
      resolvedActionId: turn.resolved_action_id ?? undefined,
      resolvedActionStatus: turn.resolved_action_status ?? undefined,
    });
  }
  for (const turn of detail.messages) {
    if (!turn.resolved_action_id || !turn.resolved_action_status) continue;
    const proposedMessage = mapped.find(
      (message) => message.role === 'ai' && message.pendingActionId === turn.resolved_action_id,
    );
    if (proposedMessage) proposedMessage.pendingActionStatus = turn.resolved_action_status;
  }
  // Direct (button) confirmations create no new turn, so their outcome would
  // otherwise vanish on restore; text confirmations already narrate theirs.
  return mapped.flatMap((message) => {
    if (
      message.role !== 'ai' ||
      !message.pendingActionId ||
      narratedIds.has(message.pendingActionId) ||
      !message.pendingActionStatus ||
      !TERMINAL_STATUSES.has(message.pendingActionStatus)
    ) {
      return [message];
    }
    const resolved = pendingById.get(message.pendingActionId);
    const text = outcomeText(message.pendingActionStatus, resolved?.result_title ?? null);
    if (!text) return [message];
    return [
      message,
      {
        id: `${message.id}-outcome`,
        role: 'ai' as const,
        text,
        timestamp: message.timestamp,
      },
    ];
  });
}
