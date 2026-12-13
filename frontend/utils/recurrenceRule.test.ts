import {
  buildRecurrenceRule,
  deviceTimezone,
  jsDayToBackendWeekday,
  toLocalDateString,
  toLocalTimeString,
  validateRecurrenceInput,
} from './recurrenceRule';

describe('toLocalDateString', () => {
  it('uses the local calendar day, not the UTC slice', () => {
    // 00:30 local can sit on the previous UTC day; the rule must keep the local day.
    const early = new Date(2026, 11, 16, 0, 30, 0);
    expect(toLocalDateString(early)).toBe('2026-12-16');

    const late = new Date(2026, 11, 16, 23, 59, 59);
    expect(toLocalDateString(late)).toBe('2026-12-16');
  });

  it('zero-pads month and day', () => {
    expect(toLocalDateString(new Date(2026, 0, 5, 12, 0, 0))).toBe('2026-01-05');
  });
});

describe('toLocalTimeString', () => {
  it('renders wall-clock time with seconds', () => {
    expect(toLocalTimeString(new Date(2026, 11, 16, 16, 30, 5))).toBe('16:30:05');
    expect(toLocalTimeString(new Date(2026, 11, 16, 9, 5, 0))).toBe('09:05:00');
  });
});

describe('jsDayToBackendWeekday', () => {
  it('maps Sunday-first days to Monday-first days', () => {
    // JS: Sun=0..Sat=6. Backend: Mon=0..Sun=6.
    expect([0, 1, 2, 3, 4, 5, 6].map(jsDayToBackendWeekday)).toEqual([6, 0, 1, 2, 3, 4, 5]);
  });
});

describe('validateRecurrenceInput', () => {
  it('requires a due date for repeating tasks', () => {
    expect(validateRecurrenceInput('weekly', undefined)).toContain('due date');
    expect(validateRecurrenceInput('daily', undefined)).toContain('due date');
    expect(validateRecurrenceInput('monthly', undefined)).toContain('due date');
  });

  it('accepts repeating tasks with a date and anything one-shot', () => {
    const due = new Date(2026, 11, 16, 12, 0, 0);
    expect(validateRecurrenceInput('weekly', due)).toBeNull();
    expect(validateRecurrenceInput('none', undefined)).toBeNull();
    expect(validateRecurrenceInput('none', due)).toBeNull();
  });
});

describe('buildRecurrenceRule', () => {
  // Wednesday 2026-12-16.
  const due = new Date(2026, 11, 16, 23, 59, 59);
  const reminder = new Date(2026, 11, 16, 16, 30, 0);

  it('builds a weekly rule pinned to the due weekday with the reminder time', () => {
    expect(due.getDay()).toBe(3);

    const rule = buildRecurrenceRule({
      frequency: 'weekly',
      dueDate: due,
      reminderTime: reminder,
      timezone: 'Africa/Lagos',
    });

    expect(rule).toEqual({
      frequency: 'weekly',
      interval: 1,
      days_of_week: [2],
      start_date: '2026-12-16',
      local_time: '16:30:00',
      timezone: 'Africa/Lagos',
      end_date: null,
      occurrence_limit: null,
    });
  });

  it('pins a Sunday due date to backend weekday 6', () => {
    const sunday = new Date(2026, 11, 20, 12, 0, 0);
    expect(sunday.getDay()).toBe(0);

    const rule = buildRecurrenceRule({
      frequency: 'weekly',
      dueDate: sunday,
      reminderTime: undefined,
      timezone: 'Africa/Lagos',
    });

    expect(rule.days_of_week).toEqual([6]);
    expect(rule.start_date).toBe('2026-12-20');
  });

  it('sends an empty weekday list for daily and monthly rules', () => {
    for (const frequency of ['daily', 'monthly'] as const) {
      const rule = buildRecurrenceRule({
        frequency,
        dueDate: due,
        reminderTime: reminder,
        timezone: 'Africa/Lagos',
      });
      expect(rule.frequency).toBe(frequency);
      expect(rule.days_of_week).toEqual([]);
      expect(rule.start_date).toBe('2026-12-16');
    }
  });

  it('builds date-only rules without inventing a time', () => {
    const rule = buildRecurrenceRule({
      frequency: 'weekly',
      dueDate: due,
      reminderTime: undefined,
      timezone: 'Africa/Lagos',
    });

    expect(rule.local_time).toBeNull();
    expect(rule.start_date).toBe('2026-12-16');
  });

  it('keeps an early-morning start on its local day', () => {
    const early = new Date(2026, 11, 16, 0, 30, 0);
    const rule = buildRecurrenceRule({
      frequency: 'daily',
      dueDate: early,
      reminderTime: new Date(2026, 11, 16, 0, 0, 0),
      timezone: 'Africa/Lagos',
    });

    expect(rule.start_date).toBe('2026-12-16');
    expect(rule.local_time).toBe('00:00:00');
  });

  it('defaults to the device timezone', () => {
    const rule = buildRecurrenceRule({ frequency: 'daily', dueDate: due, reminderTime: reminder });

    expect(rule.timezone).toBe(deviceTimezone());
    expect(typeof rule.timezone).toBe('string');
    expect(rule.timezone.length).toBeGreaterThan(0);
  });
});

describe('deviceTimezone', () => {
  it('falls back to Lagos when Intl is unavailable', () => {
    expect(deviceTimezone()).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone || 'Africa/Lagos');
  });
});
