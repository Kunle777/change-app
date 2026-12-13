import type { Task } from '../types/task';
import {
  excludeById,
  hasAssignedTime,
  sortByPriorityThenTime,
  splitScheduledUnscheduled,
  splitTodayTasks,
} from './homeTasks';

const taskFixture = (overrides: Partial<Task> = {}): Task => ({
  id: 'task-1',
  title: 'Read a book',
  priority: 'medium',
  status: 'pending',
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  priority_reminder: false,
  ...overrides,
});

describe('splitTodayTasks', () => {
  it('separates active from completed and drops cancelled rows', () => {
    const tasks = [
      taskFixture({ id: 'active', status: 'pending' }),
      taskFixture({ id: 'progress', status: 'in_progress' }),
      taskFixture({ id: 'done', status: 'completed' }),
      taskFixture({ id: 'gone', status: 'cancelled' }),
    ];

    const { active, completed } = splitTodayTasks(tasks);

    expect(active.map((task) => task.id)).toEqual(['active', 'progress']);
    expect(completed.map((task) => task.id)).toEqual(['done']);
  });
});

describe('sortByPriorityThenTime', () => {
  it('orders high before medium before low', () => {
    const tasks = [
      taskFixture({ id: 'low', priority: 'low' }),
      taskFixture({ id: 'high', priority: 'high' }),
      taskFixture({ id: 'medium', priority: 'medium' }),
    ];

    expect(sortByPriorityThenTime(tasks).map((task) => task.id)).toEqual([
      'high',
      'medium',
      'low',
    ]);
  });

  it('never rewrites the stored priorities', () => {
    const tasks = [taskFixture({ id: 'a', priority: 'low' })];
    const sorted = sortByPriorityThenTime(tasks);

    expect(sorted).not.toBe(tasks);
    expect(tasks[0].priority).toBe('low');
    expect(sorted[0].priority).toBe('low');
  });

  it('breaks priority ties by earliest reminder, then due date', () => {
    const tasks = [
      taskFixture({ id: 'late', reminder_time: '2026-12-13T18:00:00+00:00' }),
      taskFixture({ id: 'early', reminder_time: '2026-12-13T09:00:00+00:00' }),
      taskFixture({ id: 'due-only', due_date: '2026-12-13T12:00:00+00:00' }),
    ];

    expect(sortByPriorityThenTime(tasks).map((task) => task.id)).toEqual([
      'early',
      'due-only',
      'late',
    ]);
  });

  it('sinks timeless and unreadable dates last, keeping their order', () => {
    const tasks = [
      taskFixture({ id: 'timeless-a' }),
      taskFixture({ id: 'timed', reminder_time: '2026-12-13T09:00:00+00:00' }),
      taskFixture({ id: 'broken', reminder_time: 'not-a-date' }),
      taskFixture({ id: 'timeless-b' }),
    ];

    expect(sortByPriorityThenTime(tasks).map((task) => task.id)).toEqual([
      'timed',
      'timeless-a',
      'broken',
      'timeless-b',
    ]);
  });

  it('keeps equal tasks stable', () => {
    const tasks = [taskFixture({ id: 'a' }), taskFixture({ id: 'b' }), taskFixture({ id: 'c' })];

    expect(sortByPriorityThenTime(tasks).map((task) => task.id)).toEqual(['a', 'b', 'c']);
  });
});

describe('hasAssignedTime', () => {
  it('treats a reminder moment as an assigned time', () => {
    expect(
      hasAssignedTime(taskFixture({ reminder_time: '2026-12-13T09:00:00+00:00' })),
    ).toBe(true);
  });

  it('treats an explicitly timed due date as an assigned time', () => {
    expect(
      hasAssignedTime(
        taskFixture({ due_date: '2026-12-13T09:00:00+00:00', due_date_is_all_day: false }),
      ),
    ).toBe(true);
  });

  it('treats an all-day due date as unscheduled', () => {
    expect(
      hasAssignedTime(
        taskFixture({ due_date: '2026-12-13T23:59:59+00:00', due_date_is_all_day: true }),
      ),
    ).toBe(false);
  });

  it('treats dateless tasks as unscheduled', () => {
    expect(hasAssignedTime(taskFixture({}))).toBe(false);
  });
});

describe('splitScheduledUnscheduled', () => {
  it('splits by assigned time, keeping order', () => {
    const tasks = [
      taskFixture({ id: 'timeless', due_date: '2026-12-13T23:59:59+00:00', due_date_is_all_day: true }),
      taskFixture({ id: 'timed', reminder_time: '2026-12-13T09:00:00+00:00' }),
      taskFixture({ id: 'dateless' }),
    ];

    const { scheduled, unscheduled } = splitScheduledUnscheduled(tasks);

    expect(scheduled.map((task) => task.id)).toEqual(['timed']);
    expect(unscheduled.map((task) => task.id)).toEqual(['timeless', 'dateless']);
  });
});

describe('excludeById', () => {
  it('drops tasks already shown in the other section', () => {
    const today = [taskFixture({ id: 'today-1' }), taskFixture({ id: 'shared' })];
    const overdue = [taskFixture({ id: 'shared' }), taskFixture({ id: 'overdue-1' })];

    expect(excludeById(today, overdue).map((task) => task.id)).toEqual(['today-1']);
  });

  it('keeps everything when there is no overlap', () => {
    const today = [taskFixture({ id: 'today-1' })];

    expect(excludeById(today, [])).toEqual(today);
    expect(excludeById([], [taskFixture({ id: 'overdue-1' })])).toEqual([]);
  });
});
