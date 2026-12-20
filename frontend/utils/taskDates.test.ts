import { isTaskOverdue, shiftTimeOfDay } from './taskDates';

function localIso(year: number, month: number, day: number, hour: number, minute: number): string {
  return new Date(year, month, day, hour, minute).toISOString();
}

describe('isTaskOverdue', () => {
  const now = new Date();
  const yesterday = localIso(now.getFullYear(), now.getMonth(), now.getDate() - 1, 23, 59);
  const todayMorning = localIso(now.getFullYear(), now.getMonth(), now.getDate(), 0, 1);
  const tomorrow = localIso(now.getFullYear(), now.getMonth(), now.getDate() + 1, 9, 0);

  it('flags pending and in-progress tasks due before today', () => {
    expect(isTaskOverdue(yesterday, 'pending')).toBe(true);
    expect(isTaskOverdue(yesterday, 'in_progress')).toBe(true);
  });

  it('treats late yesterday as overdue even one minute after midnight', () => {
    // The Lagos edge: 23:59 local yesterday is already a new UTC day, but the
    // label follows the calendar day on the device.
    expect(isTaskOverdue(yesterday, 'pending')).toBe(true);
    expect(isTaskOverdue(todayMorning, 'pending')).toBe(false);
  });

  it('does not flag today or future dues', () => {
    expect(isTaskOverdue(todayMorning, 'pending')).toBe(false);
    expect(isTaskOverdue(tomorrow, 'pending')).toBe(false);
  });

  it('does not flag a timed task due earlier this evening', () => {
    // Same-evening dues flip at midnight, like the API and coaching context.
    jest.useFakeTimers().setSystemTime(new Date(2026, 5, 15, 21, 30, 0));
    try {
      const earlierThisEvening = new Date(2026, 5, 15, 18, 0, 0).toISOString();
      const yesterdayEvening = new Date(2026, 5, 14, 18, 0, 0).toISOString();
      expect(isTaskOverdue(earlierThisEvening, 'pending')).toBe(false);
      expect(isTaskOverdue(yesterdayEvening, 'pending')).toBe(true);
    } finally {
      jest.useRealTimers();
    }
  });

  it('never flags undated, completed, cancelled, or unreadable dues', () => {
    expect(isTaskOverdue(null, 'pending')).toBe(false);
    expect(isTaskOverdue(undefined, 'pending')).toBe(false);
    expect(isTaskOverdue(yesterday, 'completed')).toBe(false);
    expect(isTaskOverdue(yesterday, 'cancelled')).toBe(false);
    expect(isTaskOverdue('not-a-date', 'pending')).toBe(false);
    expect(isTaskOverdue(yesterday, null)).toBe(false);
  });

  it('honours the legacy numeric status codes', () => {
    expect(isTaskOverdue(yesterday, '1')).toBe(true);
    expect(isTaskOverdue(yesterday, '2')).toBe(true);
  });
});

describe('shiftTimeOfDay', () => {
  const target = new Date(2026, 11, 14);

  it('moves the local time-of-day onto the target date', () => {
    const shifted = shiftTimeOfDay(target, new Date(2026, 11, 10, 9, 30, 15).toISOString());

    expect(shifted).not.toBeNull();
    expect(shifted?.getFullYear()).toBe(2026);
    expect(shifted?.getMonth()).toBe(11);
    expect(shifted?.getDate()).toBe(14);
    expect(shifted?.getHours()).toBe(9);
    expect(shifted?.getMinutes()).toBe(30);
    expect(shifted?.getSeconds()).toBe(15);
  });

  it('returns null for missing or unreadable reminders', () => {
    expect(shiftTimeOfDay(target, null)).toBeNull();
    expect(shiftTimeOfDay(target, undefined)).toBeNull();
    expect(shiftTimeOfDay(target, 'not-a-date')).toBeNull();
  });
});
