import { localDateString } from './localDate';

/** Default fire time for the shared outstanding-tasks reminder (local time). */
export const DAILY_OUTSTANDING_HOUR = 17;
export const DAILY_OUTSTANDING_MINUTE = 0;

/**
 * Catch-up delay when the app first sees outstanding tasks after today's
 * 5 PM: the reminder still belongs to today, so it fires shortly after
 * instead of waiting for tomorrow.
 */
export const DAILY_OUTSTANDING_CATCH_UP_MS = 2 * 60 * 1000;

export const DAILY_OUTSTANDING_TITLE = 'A gentle reminder from ELVYN';

export function dailyOutstandingBody(count: number): string {
  const taskWord = count === 1 ? 'task' : 'tasks';
  return (
    `You have ${count} ${taskWord} you haven't completed today. No pressure! ` +
    'Would you like to review them and decide what to do next?'
  );
}

/** Next fire moment: today 5 PM local, or a near-future catch-up. */
export function nextDailyReminderTime(now: Date): Date {
  const fivePm = new Date(now);
  fivePm.setHours(DAILY_OUTSTANDING_HOUR, DAILY_OUTSTANDING_MINUTE, 0, 0);
  if (now.getTime() < fivePm.getTime()) return fivePm;
  return new Date(now.getTime() + DAILY_OUTSTANDING_CATCH_UP_MS);
}

export type DailyRefreshInput = {
  now: Date;
  /** Incomplete tasks due today (scheduled and unscheduled). */
  outstandingCount: number;
  /** Local date the currently scheduled reminder targets, if any. */
  scheduledForDate: string | null;
  /** Whether its id is still in the OS scheduled list. */
  scheduledIdPresent: boolean;
  /** Local date a reminder last fired (or was dismissed), if any. */
  deliveredDate: string | null;
  /** Count baked into the currently scheduled reminder, if any. */
  scheduledCount: number | null;
};

export type DailyRefreshDecision =
  | { action: 'none' }
  | { action: 'cancel' }
  | { action: 'schedule'; fireDate: Date }
  | { action: 'mark-delivered' };

/**
 * Pure one-reminder-per-day policy. At most one delivery per local day;
 * nothing is ever scheduled when nothing is outstanding; a vanished
 * scheduled id means the reminder fired (or was dismissed) and counts as
 * delivered; new tasks after delivery never trigger another one that day.
 */
export function decideDailyRefresh(input: DailyRefreshInput): DailyRefreshDecision {
  const today = localDateString(input.now);

  if (input.deliveredDate === today) return { action: 'none' };

  const scheduledForToday = input.scheduledForDate === today;
  if (scheduledForToday && !input.scheduledIdPresent) {
    return { action: 'mark-delivered' };
  }

  if (input.outstandingCount <= 0) {
    // Any lingering scheduled id is dead weight once nothing is outstanding.
    if (!input.scheduledIdPresent) return { action: 'none' };
    return { action: 'cancel' };
  }
  // A stale (past-date) schedule also falls through: the service cancels it
  // before scheduling fresh, so a device that slept through 5 PM recovers.

  if (
    scheduledForToday &&
    input.scheduledIdPresent &&
    input.scheduledCount === input.outstandingCount
  ) {
    return { action: 'none' };
  }

  return { action: 'schedule', fireDate: nextDailyReminderTime(input.now) };
}
