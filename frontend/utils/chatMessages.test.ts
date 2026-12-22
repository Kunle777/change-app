import {
  cardSummaryFallback,
  mapConversationMessages,
  outcomeText,
  pruneStaleLocalOnly,
  resolvedCardLabel,
} from './chatMessages';
import type {
  ChatConversationDetail,
  ChatConversationTurn,
  PendingChatAction,
} from '../services/ai';

function turn(overrides: Partial<ChatConversationTurn> = {}): ChatConversationTurn {
  return {
    id: 'turn-1',
    question: 'Add a task',
    response: 'Here is your proposal.',
    intent: 'task_action',
    created_at: '2026-12-12T10:00:00Z',
    pending_action_id: null,
    resolved_action_id: null,
    resolved_action_status: null,
    ...overrides,
  };
}

function pending(overrides: Partial<PendingChatAction> = {}): PendingChatAction {
  return {
    id: 'pa_1',
    summary: 'Add "Call mum" for tomorrow',
    expires_at: '2026-12-12T10:05:00Z',
    status: 'pending',
    tool_name: 'create_task',
    result_title: null,
    ...overrides,
  };
}

function detail(messages: ChatConversationTurn[]): ChatConversationDetail {
  return {
    id: 'conv-1',
    title: 'Chat',
    updated_at: '2026-12-12T10:00:00Z',
    messages,
    has_more: false,
    next_cursor: null,
  };
}

describe('outcomeText', () => {
  it.each([
    ['created', 'Call mum', 'Done. I added "Call mum".'],
    ['created', null, 'Done. I added the task.'],
    ['updated', 'Report', 'Done. I updated "Report".'],
    ['updated', null, 'Done. I updated the task.'],
    ['cancelled', 'Gym', 'Done. I cancelled "Gym".'],
    ['cancelled', null, 'Done. I cancelled the task.'],
    ['completed', 'Database Assignment', 'Done. I marked "Database Assignment" as completed.'],
    ['completed', null, 'Done. I marked the task as completed.'],
    ['rejected', null, 'No problem. Nothing was changed.'],
    ['expired', null, 'That one expired. Ask me again and I will set it up fresh.'],
    ['stale', null, 'That task changed in the meantime. Ask me again and I will use the latest version.'],
  ])('narrates %s', (status, title, expected) => {
    expect(outcomeText(status, title)).toBe(expected);
  });

  it('offers retry only for retryable errors', () => {
    expect(outcomeText('error', null, true)).toContain('try confirming again');
    expect(outcomeText('error', null, false)).toContain('no longer available');
  });

  it.each([['pending'], ['selecting'], ['unknown'], ['invalid'], [null], [undefined], ['bogus']])(
    'returns null for non-terminal status %s',
    (status) => {
      expect(outcomeText(status)).toBeNull();
    },
  );

  it('returns null for superseded: the revised proposal is the narration', () => {
    expect(outcomeText('superseded')).toBeNull();
  });
});

describe('resolvedCardLabel', () => {
  it.each([
    ['created', 'Added'],
    ['updated', 'Updated'],
    ['cancelled', 'Cancelled'],
    ['completed', 'Completed'],
    ['rejected', 'Not changed'],
    ['expired', 'Expired — ask me again'],
    ['stale', 'Out of date — ask me again'],
    ['error', "Couldn't complete — ask me again"],
    ['invalid', 'No longer available — ask me again'],
    ['resolved', 'Selected'],
    ['selecting', 'Waiting for your pick — reply with the number'],
    ['unknown', 'Status unavailable — open this chat again'],
    ['superseded', 'Revised — see the updated proposal below'],
    ['clarifying', 'Waiting for details — reply above'],
  ])('renders %s explicitly', (status, expected) => {
    expect(resolvedCardLabel(status)).toBe(expected);
  });

  it('never claims success for missing or unknown statuses', () => {
    // Pending renders confirm buttons, not a label, so it is not listed here.
    for (const status of [null, undefined, '', 'bogus']) {
      expect(resolvedCardLabel(status)).not.toMatch(/done/i);
    }
    expect(resolvedCardLabel('bogus')).toBe('Needs attention');
    expect(resolvedCardLabel(undefined)).toContain('unavailable');
  });
});

describe('cardSummaryFallback', () => {
  it('prompts for a number while selecting', () => {
    expect(cardSummaryFallback('selecting')).toContain('Reply with its number');
  });

  it('stays neutral otherwise', () => {
    expect(cardSummaryFallback('pending')).toBe('Proposal details are unavailable.');
    expect(cardSummaryFallback(undefined)).toBe('Proposal details are unavailable.');
  });
});

describe('mapConversationMessages', () => {
  it('maps a plain turn to user and ai bubbles without card fields', () => {
    const messages = mapConversationMessages(detail([turn()]), []);

    expect(messages).toHaveLength(2);
    expect(messages[0]).toMatchObject({ role: 'user', text: 'Add a task' });
    expect(messages[1]).toMatchObject({ role: 'ai', text: 'Here is your proposal.' });
    expect(messages[1].pendingActionId).toBeUndefined();
    expect(messages[1].pendingActionStatus).toBeUndefined();
  });

  it('derives an open card from the authoritative pending list', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [pending()],
    );

    const ai = messages[1];
    expect(ai.pendingActionId).toBe('pa_1');
    expect(ai.pendingActionStatus).toBe('pending');
    expect(ai.pendingActionSummary).toBe('Add "Call mum" for tomorrow');
    expect(ai.pendingActionKind).toBe('create_task');
  });

  it('marks an open selection as selecting', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [pending({ tool_name: 'select_task' })],
    );

    expect(messages[1].pendingActionStatus).toBe('selecting');
    expect(messages).toHaveLength(2); // selecting is not terminal: no outcome bubble
  });

  it('marks a dangling reference invalid instead of hiding the card', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_gone' })]),
      [pending()],
    );

    const ai = messages[1];
    expect(ai.pendingActionId).toBe('pa_gone');
    expect(ai.pendingActionStatus).toBe('invalid');
    expect(ai.pendingActionSummary).toBe('This proposal is no longer available.');
  });

  it('marks missing references unknown when the pending list failed to load', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [],
      true,
    );

    expect(messages[1].pendingActionStatus).toBe('unknown');
    expect(messages[1].pendingActionSummary).toBe('Proposal status could not be loaded.');
  });

  it('synthesizes the outcome bubble for a button-confirmed proposal', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [pending({ status: 'created', result_title: 'Call mum' })],
    );

    expect(messages).toHaveLength(3);
    expect(messages[1].pendingActionStatus).toBe('created');
    expect(messages[2]).toMatchObject({
      id: expect.stringContaining('-outcome'),
      role: 'ai',
      text: 'Done. I added "Call mum".',
    });
  });

  it('lets the recorded resolution override the pending-list status', () => {
    const messages = mapConversationMessages(
      detail([
        turn({ id: 't1', pending_action_id: 'pa_1' }),
        turn({
          id: 't2',
          question: 'Yes',
          response: 'Done.',
          resolved_action_id: 'pa_1',
          resolved_action_status: 'updated',
        }),
      ]),
      [pending()], // stale snapshot still says pending
    );

    const proposed = messages.find(
      (message) => message.role === 'ai' && message.pendingActionId === 'pa_1',
    );
    expect(proposed?.pendingActionStatus).toBe('updated');
  });

  it('retains resolution metadata so paginated pages can reconcile proposal state', () => {
    const messages = mapConversationMessages(
      detail([
        turn({
          id: 'resolution',
          resolved_action_id: 'pa_1',
          resolved_action_status: 'completed',
        }),
      ]),
      [],
    );

    expect(messages[1]).toMatchObject({
      resolvedActionId: 'pa_1',
      resolvedActionStatus: 'completed',
    });
  });

  it('does not duplicate the narration of a text confirmation', () => {
    const messages = mapConversationMessages(
      detail([
        turn({ id: 't1', pending_action_id: 'pa_1' }),
        turn({
          id: 't2',
          question: 'Yes please',
          response: 'Done. I added "Call mum".',
          resolved_action_id: 'pa_1',
          resolved_action_status: 'created',
        }),
      ]),
      [pending({ status: 'created', result_title: 'Call mum' })],
    );

    // Two turns, four bubbles: the second turn already narrates the outcome.
    expect(messages).toHaveLength(4);
    expect(messages.some((message) => message.id.includes('-outcome'))).toBe(false);
  });

  it('narrates failed proposals as unavailable without a retry claim', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [pending({ status: 'error' })],
    );

    expect(messages).toHaveLength(3);
    expect(messages[2].text).toContain('no longer available');
  });

  it('never narrates a superseded proposal as rejected', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [pending({ status: 'superseded' })],
    );

    expect(messages).toHaveLength(2);
    expect(messages[1].pendingActionStatus).toBe('superseded');
    expect(messages.some((message) => message.id.includes('-outcome'))).toBe(false);
  });

  it('suppresses outcome bubbles narrated on already-loaded pages', () => {
    const messages = mapConversationMessages(
      detail([turn({ pending_action_id: 'pa_1' })]),
      [pending({ status: 'created', result_title: 'Call mum' })],
      false,
      ['pa_1'],
    );

    expect(messages).toHaveLength(2);
    expect(messages.some((message) => message.id.includes('-outcome'))).toBe(false);
  });
});

describe('pruneStaleLocalOnly', () => {
  const bubble = (role: 'user' | 'ai', text: string, extra = {}) => ({
    id: `${role}-${text}`,
    role,
    text,
    timestamp: '10:00',
    ...extra,
  });
  const stashEntry = (text: string, key = 'req-1') => ({
    user: bubble('user', text),
    failed: bubble('ai', "Elvyn couldn't complete that request.", {
      failed: true,
      retryText: text,
      retryRequestId: key,
    }),
  });

  it('keeps failures with no matching restored turn', () => {
    const stash = [stashEntry('Unsent question')];
    const mapped = [
      bubble('user', 'Older question'),
      bubble('ai', 'Older answer'),
    ];

    expect(pruneStaleLocalOnly(stash, mapped)).toEqual(stash);
  });

  it('drops failures whose question already appears (persisted or re-sent)', () => {
    const stash = [stashEntry('Add a task'), stashEntry('Still unsent')];
    const mapped = [
      bubble('user', 'Add a task'),
      bubble('ai', 'Done.'),
    ];

    const kept = pruneStaleLocalOnly(stash, mapped);

    expect(kept).toHaveLength(1);
    expect(kept[0].user.text).toBe('Still unsent');
  });

  it('matches user messages only, never assistant text', () => {
    const stash = [stashEntry('Done.')];
    const mapped = [bubble('ai', 'Done.')];

    expect(pruneStaleLocalOnly(stash, mapped)).toHaveLength(1);
  });

  it('returns the same empty array without work', () => {
    const empty: ReturnType<typeof stashEntry>[] = [];
    expect(pruneStaleLocalOnly(empty, [])).toBe(empty);
  });
});
