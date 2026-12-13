const store = new Map<string, string>();

jest.mock('@react-native-async-storage/async-storage', () => ({
  getItem: jest.fn(async (key: string) => (store.has(key) ? store.get(key)! : null)),
  setItem: jest.fn(async (key: string, value: string) => {
    store.set(key, value);
  }),
  removeItem: jest.fn(async (key: string) => {
    store.delete(key);
  }),
  multiGet: jest.fn(async (keys: string[]) => keys.map((key) => [key, store.has(key) ? store.get(key)! : null])),
  multiRemove: jest.fn(async (keys: string[]) => {
    for (const key of keys) store.delete(key);
  }),
  getAllKeys: jest.fn(async () => [...store.keys()]),
}));

const mockPlatform = { OS: 'android' };

jest.mock('react-native', () => ({
  Platform: {
    get OS() {
      return mockPlatform.OS;
    },
  },
}));

jest.mock('expo-calendar', () => ({
  EntityTypes: { EVENT: 'event' },
  getCalendarPermissionsAsync: jest.fn(),
  requestCalendarPermissionsAsync: jest.fn(),
  getCalendarsAsync: jest.fn(),
  getDefaultCalendarAsync: jest.fn(),
  createEventAsync: jest.fn(),
  updateEventAsync: jest.fn(),
  deleteEventAsync: jest.fn(),
}));

jest.mock('../services/tasks', () => ({
  getCalendarSyncTasks: jest.fn(),
  getTaskById: jest.fn(),
}));
jest.mock('../services/users', () => ({ getMasterCalendarSync: jest.fn() }));

import * as Calendar from 'expo-calendar';
import { getCalendarSyncTasks, getTaskById } from '../services/tasks';
import { getMasterCalendarSync } from '../services/users';
import { reconcileCalendarEvents, syncTaskToCalendar } from '../services/calendarSync';
import type { Task } from '../types/task';

const calendar = jest.mocked(Calendar);
const serverListMock = jest.mocked(getCalendarSyncTasks);
const lookupMock = jest.mocked(getTaskById);
const masterMock = jest.mocked(getMasterCalendarSync);

const syncedTask = (id: string, overrides: Partial<Task> = {}): Task => ({
  id,
  title: `Task ${id}`,
  description: null,
  priority: 'medium',
  status: 'pending',
  due_date: new Date(Date.now() + 86400000).toISOString(),
  reminder_time: new Date(Date.now() + 3600000).toISOString(),
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  priority_reminder: false,
  calendar_sync: true,
  ...overrides,
});

let nativeCounter = 0;

beforeEach(() => {
  store.clear();
  nativeCounter = 0;
  jest.clearAllMocks();
  jest.spyOn(console, 'warn').mockImplementation(() => {});
  mockPlatform.OS = 'android';
  calendar.getCalendarPermissionsAsync.mockResolvedValue({ status: 'granted' } as any);
  calendar.getCalendarsAsync.mockResolvedValue([
    { id: 'cal-1', allowsModifications: true, isPrimary: true },
  ] as any);
  calendar.createEventAsync.mockImplementation(async () => `native-${++nativeCounter}`);
  calendar.updateEventAsync.mockResolvedValue(undefined as any);
  calendar.deleteEventAsync.mockResolvedValue(undefined as any);
  serverListMock.mockResolvedValue([]);
  masterMock.mockResolvedValue(true);
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe('reconcileCalendarEvents', () => {
  it('creates one native event per server task and records the mapping', async () => {
    serverListMock.mockResolvedValue([syncedTask('task-1'), syncedTask('task-2')]);

    await reconcileCalendarEvents();

    expect(calendar.createEventAsync).toHaveBeenCalledTimes(2);
    expect(store.get('calendar_event_task-1')).toBe('native-1');
    expect(store.get('calendar_event_task-2')).toBe('native-2');
    expect(lookupMock).not.toHaveBeenCalled();
  });

  it('updates the existing event instead of duplicating it', async () => {
    store.set('calendar_event_task-1', 'native-9');
    serverListMock.mockResolvedValue([syncedTask('task-1')]);

    await reconcileCalendarEvents();

    expect(calendar.updateEventAsync).toHaveBeenCalledWith(
      'native-9',
      expect.objectContaining({ title: 'Task task-1' }),
    );
    expect(calendar.createEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_task-1')).toBe('native-9');
  });

  it('repeated runs do not duplicate events', async () => {
    serverListMock.mockResolvedValue([syncedTask('task-1')]);

    await reconcileCalendarEvents();
    await reconcileCalendarEvents();

    expect(calendar.createEventAsync).toHaveBeenCalledTimes(1);
    expect(calendar.updateEventAsync).toHaveBeenCalledTimes(1);
  });

  it('prunes a mapped event whose task was deleted', async () => {
    store.set('calendar_event_gone', 'native-9');
    lookupMock.mockRejectedValue({ response: { status: 404 } });

    await reconcileCalendarEvents();

    expect(lookupMock).toHaveBeenCalledWith('gone');
    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('native-9');
    expect(store.has('calendar_event_gone')).toBe(false);
  });

  it('prunes a mapped event whose task is completed or cancelled', async () => {
    store.set('calendar_event_done', 'native-1');
    store.set('calendar_event_cancelled', 'native-2');
    lookupMock.mockImplementation(async (taskId: string) =>
      syncedTask(taskId, { status: taskId === 'done' ? 'completed' : 'cancelled', calendar_sync: false }),
    );

    await reconcileCalendarEvents();

    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('native-1');
    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('native-2');
    expect(store.has('calendar_event_done')).toBe(false);
    expect(store.has('calendar_event_cancelled')).toBe(false);
  });

  it('leaves the event for an active task the server no longer flags', async () => {
    store.set('calendar_event_task-1', 'native-1');
    store.set('calendar_event_legacy', 'native-2');
    serverListMock.mockResolvedValue([syncedTask('task-1')]);
    lookupMock.mockResolvedValue(syncedTask('legacy', { calendar_sync: false }));

    await reconcileCalendarEvents();

    expect(lookupMock).toHaveBeenCalledWith('legacy');
    expect(lookupMock).not.toHaveBeenCalledWith('task-1');
    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_legacy')).toBe('native-2');
  });

  it('leaves the event when the task lookup fails without proof of deletion', async () => {
    store.set('calendar_event_task-1', 'native-1');
    lookupMock.mockRejectedValue(new Error('Network request failed'));

    await reconcileCalendarEvents();

    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_task-1')).toBe('native-1');
  });

  it('leaves everything untouched when calendar permission is denied', async () => {
    store.set('calendar_event_gone', 'native-9');
    serverListMock.mockResolvedValue([syncedTask('task-1')]);
    calendar.getCalendarPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);

    await reconcileCalendarEvents();

    expect(calendar.createEventAsync).not.toHaveBeenCalled();
    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(lookupMock).not.toHaveBeenCalled();
    expect(store.get('calendar_event_gone')).toBe('native-9');
  });

  it('leaves everything untouched when the server list is unreachable', async () => {
    store.set('calendar_event_task-1', 'native-1');
    serverListMock.mockRejectedValue(new Error('Network request failed'));

    await reconcileCalendarEvents();

    expect(console.warn).toHaveBeenCalled();
    expect(calendar.createEventAsync).not.toHaveBeenCalled();
    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_task-1')).toBe('native-1');
  });

  it('returns immediately on web without contacting the server', async () => {
    mockPlatform.OS = 'web';

    await reconcileCalendarEvents();

    expect(serverListMock).not.toHaveBeenCalled();
    expect(calendar.getCalendarPermissionsAsync).not.toHaveBeenCalled();
  });

  it('shares one in-flight pass across concurrent calls', async () => {
    serverListMock.mockResolvedValue([syncedTask('task-1')]);

    await Promise.all([reconcileCalendarEvents(), reconcileCalendarEvents()]);

    expect(serverListMock).toHaveBeenCalledTimes(1);
    expect(calendar.createEventAsync).toHaveBeenCalledTimes(1);
  });

  it('one failing task does not abort the pass', async () => {
    serverListMock.mockResolvedValue([syncedTask('bad'), syncedTask('good')]);
    calendar.createEventAsync.mockRejectedValueOnce(new Error('native store unavailable'));

    await reconcileCalendarEvents();

    expect(calendar.createEventAsync).toHaveBeenCalledTimes(2);
    expect(console.warn).toHaveBeenCalled();
    expect(store.get('calendar_event_good')).toBe('native-1');
    expect(store.has('calendar_event_bad')).toBe(false);
  });
});

describe('master switch gating', () => {
  it("master OFF removes this device's own mapped events without reading the task list", async () => {
    // Second-device view: same account, this phone's own native IDs.
    store.set('calendar_event_task-1', 'phone-b-native-1');
    store.set('calendar_event_task-2', 'phone-b-native-2');
    masterMock.mockResolvedValue(false);
    serverListMock.mockRejectedValue(new Error('must not be called'));

    await reconcileCalendarEvents();

    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('phone-b-native-1');
    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('phone-b-native-2');
    expect(store.has('calendar_event_task-1')).toBe(false);
    expect(store.has('calendar_event_task-2')).toBe(false);
    expect(serverListMock).not.toHaveBeenCalled();
    expect(calendar.createEventAsync).not.toHaveBeenCalled();
  });

  it('master OFF cleanup is idempotent', async () => {
    store.set('calendar_event_task-1', 'native-1');
    masterMock.mockResolvedValue(false);

    await reconcileCalendarEvents();
    await reconcileCalendarEvents();

    expect(calendar.deleteEventAsync).toHaveBeenCalledTimes(1);
  });

  it('master OFF keeps mappings when permission is denied, for a later retry', async () => {
    store.set('calendar_event_task-1', 'native-1');
    masterMock.mockResolvedValue(false);
    calendar.getCalendarPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);

    await reconcileCalendarEvents();

    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_task-1')).toBe('native-1');
  });

  it('an unreadable master switch deletes nothing', async () => {
    store.set('calendar_event_task-1', 'native-1');
    masterMock.mockRejectedValue(new Error('Network request failed'));

    await reconcileCalendarEvents();

    expect(console.warn).toHaveBeenCalled();
    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(calendar.createEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_task-1')).toBe('native-1');
  });

  it('a malformed master answer deletes nothing', async () => {
    store.set('calendar_event_task-1', 'native-1');
    masterMock.mockResolvedValue('yes' as any);

    await reconcileCalendarEvents();

    expect(console.warn).toHaveBeenCalled();
    expect(calendar.deleteEventAsync).not.toHaveBeenCalled();
    expect(store.get('calendar_event_task-1')).toBe('native-1');
  });

  it('master ON restores eligible events after an OFF pass', async () => {
    store.set('calendar_event_task-1', 'phone-b-native-1');
    masterMock.mockResolvedValue(false);
    await reconcileCalendarEvents();
    expect(store.has('calendar_event_task-1')).toBe(false);

    masterMock.mockResolvedValue(true);
    serverListMock.mockResolvedValue([syncedTask('task-1')]);
    await reconcileCalendarEvents();

    expect(calendar.createEventAsync).toHaveBeenCalledTimes(1);
    expect(store.get('calendar_event_task-1')).toBe('native-1');
  });

  it('syncTaskToCalendar with explicit master OFF removes instead of writing', async () => {
    store.set('calendar_event_task-1', 'native-9');

    const result = await syncTaskToCalendar(syncedTask('task-1'), { master: false });

    expect(result).toBeNull();
    expect(masterMock).not.toHaveBeenCalled();
    expect(calendar.createEventAsync).not.toHaveBeenCalled();
    expect(calendar.updateEventAsync).not.toHaveBeenCalled();
    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('native-9');
    expect(store.has('calendar_event_task-1')).toBe(false);
  });

  it('syncTaskToCalendar looks the master switch up when not provided', async () => {
    masterMock.mockResolvedValue(false);
    store.set('calendar_event_task-1', 'native-9');

    await syncTaskToCalendar(syncedTask('task-1'));

    expect(masterMock).toHaveBeenCalled();
    expect(calendar.deleteEventAsync).toHaveBeenCalledWith('native-9');
  });

  it('syncTaskToCalendar proceeds when the master switch is unreadable', async () => {
    masterMock.mockRejectedValue(new Error('Network request failed'));

    const result = await syncTaskToCalendar(syncedTask('task-1'));

    expect(result).toBe('native-1');
    expect(calendar.createEventAsync).toHaveBeenCalledTimes(1);
  });
});
