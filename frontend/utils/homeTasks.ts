import type { Task } from '../types/task';

const PRIORITY_RANK: Record<string, number> = { high: 0, medium: 1, low: 2 };

function actionTime(task: Task): number | null {
  const raw = task.reminder_time ?? task.due_date;
  if (!raw) return null;
  const time = new Date(raw).getTime();
  return Number.isFinite(time) ? time : null;
}

/** Active versus completed, dropping cancelled rows the server still returns. */
export function splitTodayTasks(tasks: Task[]): { active: Task[]; completed: Task[] } {
  const live = tasks.filter((task) => task.status !== 'cancelled');
  return {
    active: live.filter((task) => task.status !== 'completed'),
    completed: live.filter((task) => task.status === 'completed'),
  };
}

/**
 * Display order only — user priorities are never rewritten. Higher priority
 * first, then earliest action time (reminder, else due); timeless and
 * unreadable dates sink to the end in their original relative order.
 */
export function sortByPriorityThenTime(tasks: Task[]): Task[] {
  return [...tasks]
    .map((task, index) => ({ task, index }))
    .sort((a, b) => {
      const rank = (PRIORITY_RANK[a.task.priority] ?? 1) - (PRIORITY_RANK[b.task.priority] ?? 1);
      if (rank !== 0) return rank;
      const timeA = actionTime(a.task);
      const timeB = actionTime(b.task);
      if (timeA !== null && timeB !== null && timeA !== timeB) return timeA - timeB;
      if (timeA !== null) return -1;
      if (timeB !== null) return 1;
      return a.index - b.index;
    })
    .map(({ task }) => task);
}

/**
 * Drop tasks already shown in another section. The day and overdue queries
 * are disjoint by construction, but they resolve the day boundary from
 * different timezone sources, so a task near midnight can land in both.
 */
export function excludeById(tasks: Task[], excluded: Task[]): Task[] {
  const excludedIds = new Set(excluded.map((task) => task.id));
  return tasks.filter((task) => !excludedIds.has(task.id));
}
