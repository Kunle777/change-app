/**
 * Single overdue definition, shared with the API (`get_overdue_tasks`) and
 * coaching context (`task_context._is_overdue`): an open task whose due
 * instant falls on a past calendar day in the user's timezone. Past days
 * only, for timed and date-only deadlines alike.
 */
export function isTaskOverdue(
  dueDate: string | null | undefined,
  status: string | null | undefined,
): boolean {
  if (!dueDate || !['pending', 'in_progress', '1', '2'].includes(status ?? '')) {
    return false;
  }

  const date = new Date(dueDate);
  if (!Number.isFinite(date.getTime())) return false;

  const now = new Date();
  return (
    date.getFullYear() < now.getFullYear() ||
    (date.getFullYear() === now.getFullYear() && date.getMonth() < now.getMonth()) ||
    (date.getFullYear() === now.getFullYear() &&
      date.getMonth() === now.getMonth() &&
      date.getDate() < now.getDate())
  );
}

/**
 * Move a reminder moment's local time-of-day onto another date, for bulk
 * rescheduling. Returns null when there is no reminder (timeless stays
 * timeless) or it cannot be parsed.
 */
export function shiftTimeOfDay(target: Date, reminderISO: string | null | undefined): Date | null {
  if (!reminderISO) return null;
  const source = new Date(reminderISO);
  if (!Number.isFinite(source.getTime())) return null;
  return new Date(
    target.getFullYear(),
    target.getMonth(),
    target.getDate(),
    source.getHours(),
    source.getMinutes(),
    source.getSeconds(),
  );
}
