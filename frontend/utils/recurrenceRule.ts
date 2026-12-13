import type { TaskRecurrence } from '../types/task';

/**
 * The backend recurrence-rule contract (TaskRecurrenceCreate). Weeks run
 * Monday=0..Sunday=6; times are wall-clock strings in `timezone` — never
 * UTC instants — so the server expands occurrences on the user's calendar
 * days. Date-only rules carry local_time null and invent no time.
 */
export type RecurrenceRulePayload = {
  frequency: 'daily' | 'weekly' | 'monthly';
  interval: 1;
  days_of_week: number[];
  start_date: string;
  local_time: string | null;
  timezone: string;
  end_date: null;
  occurrence_limit: null;
};

export function deviceTimezone(): string {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return typeof zone === 'string' && zone ? zone : 'Africa/Lagos';
  } catch {
    return 'Africa/Lagos';
  }
}

/** Local calendar day as YYYY-MM-DD. Never toISOString: UTC slicing shifts Lagos evenings. */
export function toLocalDateString(value: Date): string {
  const month = `${value.getMonth() + 1}`.padStart(2, '0');
  const day = `${value.getDate()}`.padStart(2, '0');
  return `${value.getFullYear()}-${month}-${day}`;
}

/** Local wall-clock time as HH:MM:SS. */
export function toLocalTimeString(value: Date): string {
  const part = (n: number) => `${n}`.padStart(2, '0');
  return `${part(value.getHours())}:${part(value.getMinutes())}:${part(value.getSeconds())}`;
}

/** JS Sunday-first weekday to backend Monday-first weekday. */
export function jsDayToBackendWeekday(jsDay: number): number {
  return (jsDay + 6) % 7;
}

/** A repeating task needs a start date; the rule cannot be built without one. */
export function validateRecurrenceInput(
  recurrence: TaskRecurrence,
  dueDate: Date | undefined,
): string | null {
  if (recurrence !== 'none' && !dueDate) {
    return 'Pick a due date for a repeating task.';
  }
  return null;
}

/**
 * Build the rule for a repeating task. The occurrence time comes from the
 * reminder (the moment the user actually wants to act); without a reminder
 * the series is date-only and occurrences stay all-day with no reminder.
 */
export function buildRecurrenceRule(args: {
  frequency: Exclude<TaskRecurrence, 'none'>;
  dueDate: Date;
  reminderTime: Date | undefined;
  timezone?: string;
}): RecurrenceRulePayload {
  return {
    frequency: args.frequency,
    interval: 1,
    days_of_week:
      args.frequency === 'weekly' ? [jsDayToBackendWeekday(args.dueDate.getDay())] : [],
    start_date: toLocalDateString(args.dueDate),
    local_time: args.reminderTime ? toLocalTimeString(args.reminderTime) : null,
    timezone: args.timezone ?? deviceTimezone(),
    end_date: null,
    occurrence_limit: null,
  };
}
