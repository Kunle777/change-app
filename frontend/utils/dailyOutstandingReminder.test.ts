import {
  DAILY_OUTSTANDING_CATCH_UP_MS,
  dailyOutstandingBody,
  decideDailyRefresh,
  nextDailyReminderTime,
  type DailyRefreshInput,
} from './dailyOutstandingReminder';
import { localDateString } from './localDate';

const MORNING = new Date(2026, 11, 13, 9, 30, 0);
const EVENING = new Date(2026, 11, 13, 18, 5, 0);

const inputFixture = (overrides: Partial<DailyRefreshInput> = {}): DailyRefreshInput => ({
  now: MORNING,
  outstandingCount: 3,
  scheduledForDate: null,
  scheduledIdPresent: false,
  deliveredDate: null,
  scheduledCount: null,
  ...overrides,
});

describe('dailyOutstandingBody', () => {
  it('uses the agreed supportive wording', () => {
    expect(dailyOutstandingBody(3)).toBe(
      "You have 3 tasks you haven't completed today. No pressure! "
      + 'Would you like to review them and decide what to do next?',
    );
  });

  it('singularizes one task', () => {
    expect(dailyOutstandingBody(1)).toContain('You have 1 task ');
  });
});

describe('nextDailyReminderTime', () => {
  it('targets today 5 PM local time before then', () => {
    const fireDate = nextDailyReminderTime(MORNING);

    expect(fireDate.getHours()).toBe(17);
    expect(fireDate.getMinutes()).toBe(0);
    expect(localDateString(fireDate)).toBe(localDateString(MORNING));
  });

  it('catches up shortly after when past 5 PM', () => {
    const fireDate = nextDailyReminderTime(EVENING);

    expect(fireDate.getTime() - EVENING.getTime()).toBe(DAILY_OUTSTANDING_CATCH_UP_MS);
  });

  it('treats exactly 5 PM as catch-up time', () => {
    const fivePm = new Date(2026, 11, 13, 17, 0, 0);

    expect(nextDailyReminderTime(fivePm).getTime()).toBe(fivePm.getTime() + DAILY_OUTSTANDING_CATCH_UP_MS);
  });
});

describe('decideDailyRefresh', () => {
  it('schedules when tasks are outstanding and nothing is set', () => {
    const decision = decideDailyRefresh(inputFixture());

    expect(decision.action).toBe('schedule');
    if (decision.action === 'schedule') {
      expect(decision.fireDate.getHours()).toBe(17);
    }
  });

  it('does nothing once today already delivered', () => {
    const today = localDateString(MORNING);

    expect(
      decideDailyRefresh(inputFixture({ deliveredDate: today, outstandingCount: 9 })).action,
    ).toBe('none');
  });

  it('marks delivered when the scheduled reminder fired', () => {
    const today = localDateString(MORNING);

    expect(
      decideDailyRefresh(
        inputFixture({ scheduledForDate: today, scheduledIdPresent: false, scheduledCount: 3 }),
      ).action,
    ).toBe('mark-delivered');
  });

  it('cancels when everything was completed', () => {
    const today = localDateString(MORNING);

    expect(
      decideDailyRefresh(
        inputFixture({
          outstandingCount: 0,
          scheduledForDate: today,
          scheduledIdPresent: true,
          scheduledCount: 3,
        }),
      ).action,
    ).toBe('cancel');
  });

  it('does nothing when nothing is outstanding and nothing is scheduled', () => {
    expect(decideDailyRefresh(inputFixture({ outstandingCount: 0 })).action).toBe('none');
  });

  it('keeps a fresh schedule instead of churning', () => {
    const today = localDateString(MORNING);

    expect(
      decideDailyRefresh(
        inputFixture({
          scheduledForDate: today,
          scheduledIdPresent: true,
          scheduledCount: 3,
        }),
      ).action,
    ).toBe('none');
  });

  it('reschedules when the outstanding count changed', () => {
    const today = localDateString(MORNING);

    expect(
      decideDailyRefresh(
        inputFixture({
          scheduledForDate: today,
          scheduledIdPresent: true,
          scheduledCount: 2,
        }),
      ).action,
    ).toBe('schedule');
  });

  it('replaces a stale past-date schedule', () => {
    const yesterday = localDateString(new Date(MORNING.getTime() - 24 * 60 * 60 * 1000));

    expect(
      decideDailyRefresh(
        inputFixture({
          scheduledForDate: yesterday,
          scheduledIdPresent: true,
          scheduledCount: 3,
        }),
      ).action,
    ).toBe('schedule');
  });

  it('ignores yesterday’s delivery', () => {
    const yesterday = localDateString(new Date(MORNING.getTime() - 24 * 60 * 60 * 1000));

    expect(decideDailyRefresh(inputFixture({ deliveredDate: yesterday })).action).toBe('schedule');
  });
});
