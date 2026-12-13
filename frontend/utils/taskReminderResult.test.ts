const store = new Map<string, string>();

jest.mock('@react-native-async-storage/async-storage', () => ({
  getItem: jest.fn(async (key: string) => (store.has(key) ? store.get(key)! : null)),
  setItem: jest.fn(async (key: string, value: string) => {
    store.set(key, value);
  }),
  multiGet: jest.fn(async (keys: string[]) => keys.map((key) => [key, store.has(key) ? store.get(key)! : null])),
  multiSet: jest.fn(async (pairs: [string, string][]) => {
    for (const [key, value] of pairs) store.set(key, value);
  }),
  multiRemove: jest.fn(async (keys: string[]) => {
    for (const key of keys) store.delete(key);
  }),
  getAllKeys: jest.fn(async () => [...store.keys()]),
}));

jest.mock('expo-constants', () => ({
  appOwnership: 'standalone',
  executionEnvironment: 'standalone',
  expoGo: false,
}));

const mockDeviceState = { isDevice: true };
const mockPlatform = { OS: 'android' };

jest.mock('expo-device', () => ({
  get isDevice() {
    return mockDeviceState.isDevice;
  },
}));

jest.mock('react-native', () => ({
  Platform: {
    get OS() {
      return mockPlatform.OS;
    },
  },
}));

type ScheduledEntry = {
  identifier: string;
  content: { data?: Record<string, unknown> };
  trigger: unknown;
};
const scheduled: ScheduledEntry[] = [];

jest.mock('expo-notifications', () => ({
  AndroidImportance: { NONE: 0, MIN: 1, LOW: 2, DEFAULT: 3, HIGH: 4, MAX: 5 },
  SchedulableTriggerInputTypes: { DATE: 'date' },
  getPermissionsAsync: jest.fn(),
  requestPermissionsAsync: jest.fn(),
  setNotificationHandler: jest.fn(),
  getNotificationChannelAsync: jest.fn(),
  setNotificationChannelAsync: jest.fn().mockResolvedValue(undefined),
  scheduleNotificationAsync: jest.fn(async (request: any) => {
    const identifier = `notif-${scheduled.length + 1}`;
    scheduled.push({ identifier, content: request.content, trigger: request.trigger });
    return identifier;
  }),
  getAllScheduledNotificationsAsync: jest.fn(async () => [...scheduled]),
  cancelScheduledNotificationAsync: jest.fn(async (identifier: string) => {
    const index = scheduled.findIndex((entry) => entry.identifier === identifier);
    if (index >= 0) scheduled.splice(index, 1);
  }),
}));

jest.mock('../services/supabase', () => ({
  getAuthHeader: jest.fn().mockResolvedValue({ Authorization: 'Bearer test' }),
}));
jest.mock('../services/calendarSync', () => ({
  removeTaskFromCalendar: jest.fn(),
  syncTaskToCalendar: jest.fn(),
}));
jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.example.test',
  fetchWithTimeout: jest.fn(),
  api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() },
}));
jest.mock('../services/taskEvents', () => ({ recordTaskEvent: jest.fn() }));
jest.mock('../utils/localDate', () => {
  const actual = jest.requireActual('../utils/localDate');
  return { ...actual, localTimeZone: () => 'Africa/Lagos' };
});

import * as Notifications from 'expo-notifications';
import type { Task } from '../types/task';
import * as tasksModule from '../services/tasks';
import {
  cancelTask,
  completeTask,
  createTask,
  editTaskSeries,
  notNowTask,
  rescheduleTask,
  updateTask,
} from '../services/tasks';
import { removeTaskFromCalendar, syncTaskToCalendar } from '../services/calendarSync';

const expo = jest.mocked(Notifications);
const fetchMock = jest.spyOn(globalThis, 'fetch');
// Mutations fire-and-forget the daily-reminder refresh, which reads today's
// tasks through this same module instance. Pin it to empty so the refresh
// consumes no fetch mocks and schedules nothing in these tests.
jest.spyOn(tasksModule, 'getTasksByDate').mockResolvedValue([]);
const removeFromCalendarMock = jest.mocked(removeTaskFromCalendar);
const syncToCalendarMock = jest.mocked(syncTaskToCalendar);

const taskFixture = (overrides: Partial<Task> = {}): Task => ({
  id: 'task-1',
  title: 'Read a book',
  priority: 'medium',
  status: 'pending',
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  priority_reminder: false,
  reminder_time: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
  ...overrides,
});

const jsonResponse = (body: unknown, ok = true, status = 200) =>
  ({ ok, status, json: async () => body, text: async () => JSON.stringify(body) } as Response);

beforeEach(() => {
  store.clear();
  scheduled.length = 0;
  jest.clearAllMocks();
  mockDeviceState.isDevice = true;
  mockPlatform.OS = 'android';
  expo.getPermissionsAsync.mockResolvedValue({ status: 'granted' } as any);
  expo.requestPermissionsAsync.mockResolvedValue({ status: 'granted' } as any);
  expo.getNotificationChannelAsync.mockResolvedValue({ importance: 4 } as any);
});

describe('task mutations return the reminder outcome', () => {
  it('createTask saves the task and reports a scheduled reminder', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));

    const { task, reminder } = await createTask({ title: 'Read a book', priority: 'medium' });

    expect(task.id).toBe('task-1');
    expect(reminder).toEqual({ status: 'scheduled', notificationId: 'notif-1' });
  });

  it('createTask saves the task but reports permission-denied distinctly', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));
    expo.getPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);
    expo.requestPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);

    const { task, reminder } = await createTask({ title: 'Read a book', priority: 'medium' });

    expect(task.id).toBe('task-1');
    expect(reminder).toMatchObject({ status: 'failed', reason: 'permission-denied' });
    expect(scheduled).toHaveLength(0);
  });

  it('createTask returns a null reminder when none was requested', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture({ reminder_time: null })));

    const { task, reminder } = await createTask({ title: 'Read a book', priority: 'medium' });

    expect(task.id).toBe('task-1');
    expect(reminder).toBeNull();
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
  });

  it('updateTask reports not-required when the reminder was removed', async () => {
    // First save with a reminder so there is something to cancel.
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));
    await createTask({ title: 'Read a book', priority: 'medium' });
    expect(scheduled).toHaveLength(1);

    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture({ reminder_time: null })));
    const { task, reminder } = await updateTask('task-1', { title: 'Read two books' });

    expect(task.id).toBe('task-1');
    expect(reminder).toEqual({ status: 'not-required' });
    expect(scheduled).toHaveLength(0);
  });

  it('updateTask reports a past-date failure while keeping the saved task', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(taskFixture({ reminder_time: new Date(Date.now() - 5000).toISOString() })),
    );

    const { task, reminder } = await updateTask('task-1', { title: 'Read a book' });

    expect(task.id).toBe('task-1');
    expect(reminder).toMatchObject({ status: 'failed', reason: 'past-date' });
  });

  it('notNowTask postpones and schedules', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));

    const { task, reminder } = await notNowTask('task-1', 'later_today');

    expect(task.id).toBe('task-1');
    expect(reminder?.status).toBe('scheduled');
  });

  it('rescheduleTask without a reminder time cancels and reports not-required', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));
    await createTask({ title: 'Read a book', priority: 'medium' });
    expect(scheduled).toHaveLength(1);

    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture({ reminder_time: null })));
    const { reminder } = await rescheduleTask('task-1', new Date(Date.now() + 86400000));

    expect(reminder).toEqual({ status: 'not-required' });
    expect(scheduled).toHaveLength(0);
  });

  it('rescheduleTask with a reminder time schedules exactly one notification', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));
    await createTask({ title: 'Read a book', priority: 'medium' });

    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture()));
    const { reminder } = await rescheduleTask(
      'task-1',
      new Date(Date.now() + 86400000),
      new Date(Date.now() + 2 * 60 * 60 * 1000),
    );

    expect(reminder?.status).toBe('scheduled');
    expect(scheduled).toHaveLength(1);
  });
});

describe('task mutations keep device calendar events in sync', () => {
  it('completeTask removes the calendar event', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture({ status: 'completed' })));

    const task = await completeTask('task-1');

    expect(task.status).toBe('completed');
    expect(removeFromCalendarMock).toHaveBeenCalledWith('task-1');
  });

  it('cancelTask removes the calendar event', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture({ status: 'cancelled' })));

    const task = await cancelTask('task-1');

    expect(task.status).toBe('cancelled');
    expect(removeFromCalendarMock).toHaveBeenCalledWith('task-1');
  });

  it('rescheduleTask refreshes the event for a synced task', async () => {
    const due = new Date(Date.now() + 86400000);
    const reminderTime = new Date(Date.now() + 2 * 60 * 60 * 1000);
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        taskFixture({
          due_date: due.toISOString(),
          reminder_time: reminderTime.toISOString(),
          calendar_sync: true,
        }),
      ),
    );

    const { task, reminder } = await rescheduleTask('task-1', due, reminderTime);

    expect(task.id).toBe('task-1');
    expect(reminder?.status).toBe('scheduled');
    expect(syncToCalendarMock).toHaveBeenCalledWith(expect.objectContaining({ id: 'task-1' }));
  });

  it('rescheduleTask skips the calendar for an unsynced task', async () => {
    const due = new Date(Date.now() + 86400000);
    const reminderTime = new Date(Date.now() + 2 * 60 * 60 * 1000);
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        taskFixture({
          due_date: due.toISOString(),
          reminder_time: reminderTime.toISOString(),
          calendar_sync: false,
        }),
      ),
    );

    await rescheduleTask('task-1', due, reminderTime);

    expect(syncToCalendarMock).not.toHaveBeenCalled();
  });

  it('rescheduleTask still succeeds when the calendar update fails', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    const due = new Date(Date.now() + 86400000);
    const reminderTime = new Date(Date.now() + 2 * 60 * 60 * 1000);
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        taskFixture({
          due_date: due.toISOString(),
          reminder_time: reminderTime.toISOString(),
          calendar_sync: true,
        }),
      ),
    );
    syncToCalendarMock.mockRejectedValueOnce(new Error('No writable calendar is available.'));

    const { task, reminder } = await rescheduleTask('task-1', due, reminderTime);

    expect(task.id).toBe('task-1');
    expect(reminder?.status).toBe('scheduled');
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });

  it('editTaskSeries refreshes the event for a synced task', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(taskFixture({ title: 'Read two books', calendar_sync: true })),
    );

    const task = await editTaskSeries('task-1', 'occurrence', {
      title: 'Read two books',
      priority: 'medium',
    });

    expect(task.title).toBe('Read two books');
    expect(syncToCalendarMock).toHaveBeenCalledWith(expect.objectContaining({ id: 'task-1' }));
  });

  it('editTaskSeries still succeeds when the calendar update fails', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    fetchMock.mockResolvedValueOnce(
      jsonResponse(taskFixture({ title: 'Read two books', calendar_sync: true })),
    );
    syncToCalendarMock.mockRejectedValueOnce(new Error('No writable calendar is available.'));

    const task = await editTaskSeries('task-1', 'occurrence', {
      title: 'Read two books',
      priority: 'medium',
    });

    expect(task.title).toBe('Read two books');
    warn.mockRestore();
  });
});

describe('updateTask edits the existing record in place', () => {
  it('issues PATCH to the task URL with only the given changes', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(taskFixture({ reminder_time: null })));

    await updateTask('task-1', {
      title: 'Read two books',
      due_date: '2026-12-20T00:00:00.000Z',
    });

    // Scheduling an existing task must update it, never POST a duplicate.
    expect(fetchMock).toHaveBeenCalledWith(
      'https://api.example.test/api/tasks/task-1',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({ title: 'Read two books', due_date: '2026-12-20T00:00:00.000Z' }),
      }),
    );
  });
});
