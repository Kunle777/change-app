import type { Task, TaskPriority } from '../types/task';
import type { BrainDump, ParsedTaskSuggestion } from '../types/brainDump';

/**
 * In-memory backend for the web-only design preview. Dates are seeded
 * relative to "today" so every Home section populates whenever it is
 * viewed. Mutations update this store only; nothing ever leaves the
 * browser and nothing here is used outside design preview.
 */

export type PreviewRouted = { status: number; json: unknown };

function atDayOffset(days: number, hour = 23, minute = 59, second = 59): Date {
  const date = new Date();
  date.setDate(date.getDate() + days);
  date.setHours(hour, minute, second, 0);
  return date;
}

function dayString(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function dayOf(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (!Number.isFinite(parsed.getTime())) return null;
  return dayString(parsed);
}

let taskSeq = 100;
let dumpSeq = 100;

function makeTask(partial: Partial<Task> & { title: string }): Task {
  const now = new Date().toISOString();
  return {
    id: partial.id ?? `preview-t${taskSeq++}`,
    description: null,
    priority: 'medium',
    status: 'pending',
    category: null,
    due_date: null,
    due_date_is_all_day: null,
    reminder_time: null,
    snoozed_until: null,
    recurrence: null,
    created_at: now,
    updated_at: now,
    priority_reminder: false,
    ...partial,
  };
}

const tasks: Task[] = [
  makeTask({
    id: 'preview-t1',
    title: 'Morning workout',
    priority: 'high',
    category: 'Health',
    due_date: atDayOffset(0).toISOString(),
    due_date_is_all_day: false,
    reminder_time: atDayOffset(0, 7, 0, 0).toISOString(),
  }),
  makeTask({
    id: 'preview-t2',
    title: 'Review quarterly report',
    priority: 'medium',
    category: 'Work',
    description: 'Finance sent the draft yesterday — check section three.',
    due_date: atDayOffset(0).toISOString(),
    due_date_is_all_day: true,
  }),
  makeTask({
    id: 'preview-t3',
    title: 'Call the bank',
    priority: 'medium',
    status: 'completed',
    due_date: atDayOffset(0).toISOString(),
    due_date_is_all_day: true,
  }),
  makeTask({
    id: 'preview-t4',
    title: 'Water the plants',
    priority: 'low',
    status: 'in_progress',
    due_date: atDayOffset(0).toISOString(),
    due_date_is_all_day: false,
    reminder_time: atDayOffset(0, 18, 0, 0).toISOString(),
  }),
  makeTask({ id: 'preview-t5', title: 'Buy oat milk', priority: 'low' }),
  makeTask({
    id: 'preview-t6',
    title: 'Plan weekend trip',
    priority: 'medium',
    description: 'Lagos or Abeokuta? Compare transport first.',
  }),
  makeTask({
    id: 'preview-t7',
    title: 'Submit expense report',
    priority: 'high',
    category: 'Work',
    due_date: atDayOffset(-1).toISOString(),
    due_date_is_all_day: true,
  }),
  makeTask({
    id: 'preview-t8',
    title: 'Dentist appointment',
    priority: 'medium',
    category: 'Health',
    due_date: atDayOffset(1).toISOString(),
    due_date_is_all_day: false,
    reminder_time: atDayOffset(1, 10, 0, 0).toISOString(),
  }),
];

function makeDump(partial: Partial<BrainDump> & { content: string }): BrainDump {
  return {
    id: partial.id ?? `preview-d${dumpSeq++}`,
    source: 'text',
    is_converted: false,
    created_task_id: null,
    created_at: new Date().toISOString(),
    possible_task: true,
    ...partial,
  };
}

const dumps: BrainDump[] = [
  makeDump({ id: 'preview-d1', content: 'Renew gym membership before Friday' }),
  makeDump({
    id: 'preview-d2',
    content: 'Idea: batch errands on Saturday morning — market, pharmacy, then the tailor for the blue dress.',
  }),
  makeDump({ id: 'preview-d3', content: 'Email Ada the revised proposal draft', possible_task: false }),
];

const checkins = { checkins_enabled: true, morning_done: false, evening_done: false };

const profile = {
  first_name: 'Ada',
  email: 'ada@example.com',
  calendar_sync_enabled: true,
  checkins_enabled: true,
};

const wins = [
  { id: 'preview-w1', description: 'Finished the report a day early', created_at: atDayOffset(-1, 17, 30).toISOString() },
  { id: 'preview-w2', description: 'Morning walk three days in a row', created_at: atDayOffset(0, 8, 15).toISOString() },
];
let winStreak = 4;

const AI_PREVIEW_REPLY =
  'This is the design preview, so I am running on sample replies with no internet. '
  + 'In the real app I would answer here, and anything we agree on would appear as a pending action for you to confirm.';

function activeTasks(): Task[] {
  return tasks.filter((task) => task.status === 'pending' || task.status === 'in_progress');
}

function findTask(id: string): Task | undefined {
  return tasks.find((task) => task.id === id);
}

function touch(task: Task): Task {
  task.updated_at = new Date().toISOString();
  return task;
}

/**
 * Pure request router: method + API path (+ query/body) in, status + JSON
 * out. Unknown paths answer 404 so preview screens show their honest
 * error states instead of ever touching the network.
 */
export function routePreviewRequest(
  method: string,
  path: string,
  query: URLSearchParams,
  body: any,
): PreviewRouted {
  const verb = method.toUpperCase();
  const notFound = { status: 404, json: { detail: 'Not available in design preview.' } };

  // Users & account -------------------------------------------------------
  if (path === '/api/users/me' && verb === 'GET') return { status: 200, json: { ...profile } };
  if (path === '/api/users/entitlements' && verb === 'GET') return { status: 200, json: {} };
  if (path === '/api/users/country' && verb === 'PATCH') return { status: 200, json: {} };
  if (path === '/api/users/ensure' && verb === 'POST') return { status: 200, json: { ...profile } };
  if (path === '/api/auth/me/calendar-sync' && verb === 'PATCH') {
    profile.calendar_sync_enabled = body?.enabled !== false;
    return { status: 200, json: { calendar_sync_enabled: profile.calendar_sync_enabled } };
  }

  // Task reads ------------------------------------------------------------
  if (path === '/api/tasks/by-date' && verb === 'GET') {
    const date = query.get('date');
    const status = query.get('status') ?? 'all';
    const list = tasks.filter((task) => {
      if (task.status === 'cancelled' || dayOf(task.due_date) !== date) return false;
      if (status === 'incomplete') return task.status === 'pending' || task.status === 'in_progress';
      return true;
    });
    return { status: 200, json: list };
  }
  if (path === '/api/tasks/undated' && verb === 'GET') {
    return { status: 200, json: activeTasks().filter((task) => !task.due_date) };
  }
  if (path === '/api/tasks/overdue' && verb === 'GET') {
    const today = dayString(new Date());
    const list = activeTasks().filter((task) => {
      const day = dayOf(task.due_date);
      return day !== null && day < today;
    });
    const limit = Number(query.get('limit') ?? '20');
    return { status: 200, json: { tasks: list.slice(0, limit), count: list.length } };
  }
  if (path === '/api/tasks/calendar-dates' && verb === 'GET') {
    const year = Number(query.get('year'));
    const month = Number(query.get('month'));
    const dates = new Set<string>();
    for (const task of activeTasks()) {
      const day = dayOf(task.due_date);
      if (!day) continue;
      const [y, m] = day.split('-').map(Number);
      if (y === year && m === month) dates.add(day);
    }
    return { status: 200, json: { dates: [...dates].sort() } };
  }
  if ((path === '/api/tasks/upcoming' || path === '/api/tasks/calendar-sync') && verb === 'GET') {
    return { status: 200, json: [] };
  }
  if (path === '/api/tasks/parse-voice' && verb === 'POST') {
    const transcript = typeof body?.transcript === 'string' ? body.transcript.trim() : '';
    return {
      status: 200,
      json: {
        title: transcript.split(/\s+/).slice(0, 8).join(' ') || 'Voice task',
        due_date: null,
        time: null,
        priority: 'medium',
      },
    };
  }

  // Task mutations --------------------------------------------------------
  if (path === '/api/tasks' && verb === 'POST') {
    const task = makeTask({
      title: typeof body?.title === 'string' && body.title.trim() ? body.title.trim() : 'Untitled task',
      description: body?.description ?? null,
      priority: (body?.priority as TaskPriority) ?? 'medium',
      priority_reminder: body?.priority_reminder ?? false,
      due_date: body?.due_date ?? null,
      due_date_is_all_day: body?.due_date_is_all_day ?? null,
      reminder_time: body?.reminder_time ?? null,
      recurrence: body?.recurrence ?? null,
      calendar_sync: body?.calendar_sync ?? false,
    });
    tasks.unshift(task);
    return { status: 200, json: task };
  }

  const taskAction = path.match(/^\/api\/tasks\/([^/]+)\/(done|cancel|snooze|reschedule|stop-series|series-edit|breakdown|events)$/);
  if (taskAction) {
    const task = findTask(decodeURIComponent(taskAction[1]));
    if (!task) return notFound;
    const action = taskAction[2];
    if (action === 'done' && verb === 'POST') {
      task.status = 'completed';
      return { status: 200, json: touch(task) };
    }
    if (action === 'cancel' && verb === 'POST') {
      task.status = 'cancelled';
      return { status: 200, json: touch(task) };
    }
    if (action === 'snooze' && verb === 'POST') {
      task.snoozed_until = body?.snoozed_until ?? null;
      return { status: 200, json: touch(task) };
    }
    if (action === 'reschedule' && verb === 'PATCH') {
      if (body?.due_date !== undefined) task.due_date = body.due_date;
      if (body?.due_date_is_all_day !== undefined) task.due_date_is_all_day = body.due_date_is_all_day;
      if (body?.reminder_time !== undefined) task.reminder_time = body.reminder_time;
      return { status: 200, json: touch(task) };
    }
    if (action === 'stop-series' && verb === 'POST') return { status: 200, json: {} };
    if (action === 'series-edit' && verb === 'PATCH') {
      if (typeof body?.title === 'string') task.title = body.title;
      if (body?.description !== undefined) task.description = body.description;
      if (body?.priority !== undefined) task.priority = body.priority;
      return { status: 200, json: touch(task) };
    }
    if (action === 'breakdown' && verb === 'POST') {
      const noun = task.title.toLowerCase();
      return {
        status: 200,
        json: {
          steps: [
            { title: `Break ${noun} into a first small step` },
            { title: `Do the middle part of ${noun}` },
            { title: `Finish and review ${noun}` },
          ],
        },
      };
    }
    if (action === 'events' && verb === 'POST') return { status: 200, json: {} };
    return notFound;
  }

  const taskItem = path.match(/^\/api\/tasks\/([^/]+)$/);
  if (taskItem) {
    const task = findTask(decodeURIComponent(taskItem[1]));
    if (!task) return notFound;
    if (verb === 'GET') return { status: 200, json: task };
    if (verb === 'PATCH') {
      const fields = ['title', 'description', 'priority', 'priority_reminder', 'due_date',
        'due_date_is_all_day', 'reminder_time', 'recurrence', 'calendar_sync'] as const;
      for (const field of fields) {
        if (body?.[field] !== undefined) (task as any)[field] = body[field];
      }
      return { status: 200, json: touch(task) };
    }
    if (verb === 'DELETE') {
      const index = tasks.indexOf(task);
      tasks.splice(index, 1);
      return { status: 200, json: {} };
    }
    return notFound;
  }

  // Brain dumps -----------------------------------------------------------
  if (path === '/api/braindump' && verb === 'GET') return { status: 200, json: [...dumps] };
  if (path === '/api/braindump' && verb === 'POST') {
    const dump = makeDump({ content: body?.content ?? '', source: body?.source ?? 'text' });
    dumps.unshift(dump);
    return { status: 200, json: dump };
  }
  const dumpAction = path.match(/^\/api\/braindump\/([^/]+)\/(parse|convert)$/);
  if (dumpAction && verb === 'POST') {
    const dump = dumps.find((item) => item.id === decodeURIComponent(dumpAction[1]));
    if (!dump) return notFound;
    if (dumpAction[2] === 'parse') {
      const suggestion: ParsedTaskSuggestion = {
        title: dump.content.split(/\s+/).slice(0, 10).join(' ') || 'Untitled task',
        due_date: null,
        time: null,
        priority: 'medium',
      };
      return { status: 200, json: { suggestions: [suggestion] } };
    }
    const suggestions: ParsedTaskSuggestion[] = Array.isArray(body?.suggestions) ? body.suggestions : [];
    const created = suggestions.map((suggestion) => {
      const task = makeTask({ title: suggestion.title || 'Untitled task' });
      tasks.unshift(task);
      return task;
    });
    dump.is_converted = true;
    dump.created_task_id = created[0]?.id ?? null;
    return { status: 200, json: created };
  }
  const dumpItem = path.match(/^\/api\/braindump\/([^/]+)$/);
  if (dumpItem) {
    const dump = dumps.find((item) => item.id === decodeURIComponent(dumpItem[1]));
    if (!dump) return notFound;
    if (verb === 'PATCH') {
      if (typeof body?.content === 'string') dump.content = body.content;
      return { status: 200, json: dump };
    }
    if (verb === 'DELETE') {
      dumps.splice(dumps.indexOf(dump), 1);
      return { status: 200, json: {} };
    }
    return notFound;
  }

  // Check-ins -------------------------------------------------------------
  if (path === '/api/checkins/today-status' && verb === 'GET') {
    return { status: 200, json: { ...checkins } };
  }
  if (path === '/api/checkins/morning' && verb === 'POST') {
    checkins.morning_done = true;
    return { status: 200, json: {} };
  }
  if (path === '/api/checkins/evening' && verb === 'POST') {
    checkins.evening_done = true;
    return { status: 200, json: {} };
  }

  // Wins ------------------------------------------------------------------
  if (path === '/api/wins' && verb === 'GET') return { status: 200, json: [...wins] };
  if (path === '/api/wins' && verb === 'POST') {
    const win = {
      id: `preview-w${Date.now()}`,
      description: body?.description ?? '',
      created_at: new Date().toISOString(),
    };
    wins.unshift(win);
    winStreak += 1;
    return { status: 200, json: win };
  }
  if (path === '/api/wins/streak' && verb === 'GET') return { status: 200, json: { streak: winStreak } };

  // AI (canned, clearly labelled) ------------------------------------------
  if (path === '/api/ai/conversations' && verb === 'GET') {
    return {
      status: 200,
      json: [{ id: 'preview-conv', title: 'Design preview', updated_at: new Date().toISOString() }],
    };
  }
  const conversation = path.match(/^\/api\/ai\/conversations\/([^/]+)$/);
  if (conversation && verb === 'GET') {
    return {
      status: 200,
      json: {
        id: 'preview-conv',
        title: 'Design preview',
        messages: [
          {
            id: 'preview-turn-1',
            question: 'Is anyone there?',
            response: AI_PREVIEW_REPLY,
            intent: null,
            created_at: new Date().toISOString(),
            pending_action_id: null,
            resolved_action_id: null,
            resolved_action_status: null,
          },
        ],
        has_more: false,
        next_cursor: null,
      },
    };
  }
  if (path === '/api/ai/chat' && verb === 'POST') {
    return {
      status: 200,
      json: {
        message: AI_PREVIEW_REPLY,
        conversation_id: 'preview-conv',
        memory_sources: [],
        pending_action_id: null,
      },
    };
  }
  if (path === '/api/ai/actions/pending' && verb === 'GET') return { status: 200, json: [] };
  if (/^\/api\/ai\/actions\/[^/]+\/(confirm|reject)$/.test(path) && verb === 'POST') {
    return { status: 200, json: { status: 'ok' } };
  }
  if (path === '/api/ai/evening-summary' && verb === 'POST') {
    return { status: 200, json: { message: AI_PREVIEW_REPLY } };
  }

  return notFound;
}
