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
let scheduleImpl: ((request: any) => Promise<string>) | null = null;

jest.mock('expo-notifications', () => ({
  AndroidImportance: { NONE: 0, MIN: 1, LOW: 2, DEFAULT: 3, HIGH: 4, MAX: 5 },
  SchedulableTriggerInputTypes: { DATE: 'date' },
  getPermissionsAsync: jest.fn(),
  requestPermissionsAsync: jest.fn(),
  setNotificationHandler: jest.fn(),
  getNotificationChannelAsync: jest.fn(),
  setNotificationChannelAsync: jest.fn().mockResolvedValue(undefined),
  scheduleNotificationAsync: jest.fn((request: any) => {
    if (scheduleImpl) return scheduleImpl(request);
    const identifier = `notif-${scheduled.length + 1}`;
    scheduled.push({ identifier, content: request.content, trigger: request.trigger });
    return Promise.resolve(identifier);
  }),
  getAllScheduledNotificationsAsync: jest.fn(async () => [...scheduled]),
  cancelScheduledNotificationAsync: jest.fn(async (identifier: string) => {
    const index = scheduled.findIndex((entry) => entry.identifier === identifier);
    if (index >= 0) scheduled.splice(index, 1);
  }),
  addNotificationReceivedListener: jest.fn(() => ({ remove: jest.fn() })),
}));

jest.mock('../services/tasks', () => ({ getUpcomingTasks: jest.fn() }));
jest.mock('../services/taskEvents', () => ({ recordTaskEvent: jest.fn() }));

import * as Notifications from 'expo-notifications';
import { getUpcomingTasks } from '../services/tasks';
import { recordTaskEvent } from '../services/taskEvents';
import {
  cancelTaskReminder,
  getNotificationEnvironmentState,
  isDndLimiting,
  reconcileNotifications,
  rescheduleTaskReminder,
  scheduleFailureAlert,
  scheduleTaskReminder,
  verifyTestNotification,
} from '../services/notifications';

const expo = jest.mocked(Notifications);
const upcomingMock = getUpcomingTasks as jest.Mock;
const recordMock = recordTaskEvent as jest.Mock;

const FUTURE = () => new Date(Date.now() + 60 * 60 * 1000);

function grantEverything(channelImportance = 4) {
  expo.getPermissionsAsync.mockResolvedValue({ status: 'granted' } as any);
  expo.requestPermissionsAsync.mockResolvedValue({ status: 'granted' } as any);
  expo.getNotificationChannelAsync.mockResolvedValue({ importance: channelImportance } as any);
}

beforeEach(() => {
  store.clear();
  scheduled.length = 0;
  scheduleImpl = null;
  jest.clearAllMocks();
  mockDeviceState.isDevice = true;
  mockPlatform.OS = 'android';
  grantEverything();
  upcomingMock.mockResolvedValue([]);
});

describe('scheduleTaskReminder result contract', () => {
  it('reports scheduled and persists the mapping only on success', async () => {
    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result).toEqual({ status: 'scheduled', notificationId: 'notif-1' });
    expect(store.get('notif_id_for_task_t1')).toBe('notif-1');
    expect(store.get('notif_time_for_task_t1')).toBeTruthy();
    expect(recordMock).toHaveBeenCalledWith(
      't1',
      'reminder_scheduled',
      expect.any(String),
      'notif-1',
    );
    // No task content in telemetry: title never recorded.
    expect(JSON.stringify(recordMock.mock.calls)).not.toContain('Title');
  });

  it('reports unsupported-environment outside the installed phone app', async () => {
    mockDeviceState.isDevice = false;
    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);
    expect(result).toMatchObject({ status: 'failed', reason: 'unsupported-environment' });
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
  });

  it('reports invalid-date for malformed reminder times', async () => {
    for (const bad of [new Date(Number.NaN), 'tomorrow' as any, null as any]) {
      const result = await scheduleTaskReminder('t1', 'Title', bad, false);
      expect(result).toMatchObject({ status: 'failed', reason: 'invalid-date' });
    }
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
    expect(store.size).toBe(0);
  });

  it('reports past-date without scheduling or persisting', async () => {
    const result = await scheduleTaskReminder(
      't1',
      'Title',
      new Date(Date.now() - 1000),
      false,
    );
    expect(result).toMatchObject({ status: 'failed', reason: 'past-date' });
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
    expect(store.size).toBe(0);
  });

  it('reports permission-denied when the user refuses permission', async () => {
    expo.getPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);
    expo.requestPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result).toMatchObject({ status: 'failed', reason: 'permission-denied' });
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
    expect(store.size).toBe(0);
  });

  it('reports channel-blocked when the user disabled the channel', async () => {
    expo.getNotificationChannelAsync.mockResolvedValue({ importance: 0 } as any);

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result).toMatchObject({ status: 'failed', reason: 'channel-blocked' });
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
    // The user's existing channel is never modified.
    expect(expo.setNotificationChannelAsync).not.toHaveBeenCalledWith(
      'priority-reminders-v2',
      expect.anything(),
    );
  });

  it('creates a never-existing channel, then schedules', async () => {
    expo.getNotificationChannelAsync
      .mockResolvedValueOnce(null)
      .mockResolvedValue({ importance: 4 } as any);

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result.status).toBe('scheduled');
    expect(expo.setNotificationChannelAsync).toHaveBeenCalledWith(
      'default',
      expect.objectContaining({ importance: 4 }),
    );
  });

  it('respects an existing lower-importance channel without touching it', async () => {
    expo.getNotificationChannelAsync.mockResolvedValue({ importance: 2 } as any);

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result.status).toBe('scheduled');
    expect(expo.setNotificationChannelAsync).not.toHaveBeenCalledWith(
      'priority-reminders-v2',
      expect.anything(),
    );
  });

  it('reports channel-unavailable when channel setup fails', async () => {
    expo.getNotificationChannelAsync.mockRejectedValue(new Error('no channels'));

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result).toMatchObject({ status: 'failed', reason: 'channel-unavailable' });
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
  });

  it('reports scheduling-error when the system rejects the request', async () => {
    scheduleImpl = () => Promise.reject(new Error('rejected'));

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result).toMatchObject({ status: 'failed', reason: 'scheduling-error' });
    expect(store.size).toBe(0);
    expect(recordMock).not.toHaveBeenCalled();
  });

  it('reports scheduling-error when Android drops the notification silently', async () => {
    scheduleImpl = () => Promise.resolve('ghost-id');

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result).toMatchObject({ status: 'failed', reason: 'scheduling-error' });
    expect(store.size).toBe(0);
  });

  it('uses the priority channel for priority reminders', async () => {
    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result.status).toBe('scheduled');
    const request = (expo.scheduleNotificationAsync as jest.Mock).mock.calls[0][0];
    expect(request.trigger.channelId).toBe('priority-reminders-v2');
  });
});

describe('priority vibration migration', () => {
  function fakeChannels(initial: Record<string, unknown>) {
    const channels = new Map<string, unknown>(Object.entries(initial));
    (expo.setNotificationChannelAsync.mockImplementation as any)(
      async (channelId: string, config: any) => {
        channels.set(channelId, {
          importance: config.importance,
          enableVibrate: config.enableVibrate ?? true,
        });
      },
    );
    expo.getNotificationChannelAsync.mockImplementation(
      async (channelId: string) => (channels.get(channelId) ?? null) as any,
    );
  }

  function createdChannelConfig(channelId: string) {
    const call = (expo.setNotificationChannelAsync as jest.Mock).mock.calls.find(
      ([id]) => id === channelId,
    );
    return call?.[1];
  }

  it('creates the versioned priority channel with a distinct vibration pattern', async () => {
    fakeChannels({});

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result.status).toBe('scheduled');
    expect(createdChannelConfig('priority-reminders-v2')).toMatchObject({
      importance: 5,
      enableVibrate: true,
      vibrationPattern: [0, 500, 200, 500],
    });
    const request = (expo.scheduleNotificationAsync as jest.Mock).mock.calls[0][0];
    expect(request.trigger.channelId).toBe('priority-reminders-v2');
  });

  it('keeps the default sound on the versioned priority channel', async () => {
    fakeChannels({});

    await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(createdChannelConfig('priority-reminders-v2')).not.toHaveProperty('sound');
  });

  it('leaves the ordinary channel unchanged and never touches v2 for ordinary reminders', async () => {
    fakeChannels({});

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result.status).toBe('scheduled');
    expect(createdChannelConfig('default')).toMatchObject({
      importance: 4,
      vibrationPattern: [0, 250, 250, 250],
    });
    expect(createdChannelConfig('priority-reminders-v2')).toBeUndefined();
    const request = (expo.scheduleNotificationAsync as jest.Mock).mock.calls[0][0];
    expect(request.trigger.channelId).toBe('default');
  });

  it('never creates the new channel when the legacy channel is blocked', async () => {
    fakeChannels({
      default: { importance: 4 },
      'priority-reminders': { importance: 0 },
    });

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result).toMatchObject({ status: 'failed', reason: 'channel-blocked' });
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
    expect(createdChannelConfig('priority-reminders-v2')).toBeUndefined();
  });

  it('inherits a user-lowered importance onto the new channel', async () => {
    fakeChannels({
      default: { importance: 4 },
      'priority-reminders': { importance: 2, enableVibrate: true },
    });

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result.status).toBe('scheduled');
    expect(createdChannelConfig('priority-reminders-v2')).toMatchObject({
      importance: 2,
      vibrationPattern: [0, 500, 200, 500],
    });
  });

  it('inherits disabled vibration onto the new channel', async () => {
    fakeChannels({
      default: { importance: 4 },
      'priority-reminders': { importance: 5, enableVibrate: false },
    });

    const result = await scheduleTaskReminder('t1', 'Title', FUTURE(), true);

    expect(result.status).toBe('scheduled');
    expect(createdChannelConfig('priority-reminders-v2')).toMatchObject({
      importance: 5,
      enableVibrate: false,
    });
  });

  it('reports a legacy block in settings state until v2 exists', async () => {
    expo.getNotificationChannelAsync.mockImplementation(async (channelId: string) => {
      if (channelId === 'default') return { importance: 4 } as any;
      if (channelId === 'priority-reminders') return { importance: 0 } as any;
      return null;
    });

    const state = await getNotificationEnvironmentState();

    expect(state.priorityChannelBlocked).toBe(true);
    expect(expo.setNotificationChannelAsync).not.toHaveBeenCalled();
  });

  it('prefers the versioned channel once it exists', async () => {
    expo.getNotificationChannelAsync.mockImplementation(async (channelId: string) => {
      if (channelId === 'default') return { importance: 4 } as any;
      if (channelId === 'priority-reminders-v2') return { importance: 4 } as any;
      return { importance: 0 } as any;
    });

    const state = await getNotificationEnvironmentState();

    expect(state.priorityChannelBlocked).toBe(false);
  });

  it('reconcile keeps a valid legacy-channel reminder instead of churning it', async () => {
    const reminderTime = new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString();
    upcomingMock.mockResolvedValue([
      { id: 't1', title: 'Title', reminder_time: reminderTime, priority_reminder: true },
    ]);
    scheduled.push({
      identifier: 'legacy-1',
      content: { data: { type: 'task_reminder', taskId: 't1', reminderTime: reminderTime } },
      trigger: { channelId: 'priority-reminders' },
    });

    await reconcileNotifications();

    expect(scheduled.map((entry) => entry.identifier)).toEqual(['legacy-1']);
    expect(expo.scheduleNotificationAsync).not.toHaveBeenCalled();
    expect(store.get('notif_id_for_task_t1')).toBe('legacy-1');
  });
});

describe('rescheduleTaskReminder', () => {
  it('returns not-required and cancels when no new date is given', async () => {
    await scheduleTaskReminder('t1', 'Title', FUTURE(), false);
    expect(scheduled).toHaveLength(1);

    const result = await rescheduleTaskReminder('t1', 'Title', null, false);

    expect(result).toEqual({ status: 'not-required' });
    expect(scheduled).toHaveLength(0);
    expect(store.size).toBe(0);
  });

  it('replaces the old notification when a new date is given', async () => {
    await scheduleTaskReminder('t1', 'Title', FUTURE(), false);

    const result = await rescheduleTaskReminder('t1', 'Title', FUTURE(), false);

    expect(result.status).toBe('scheduled');
    expect(scheduled).toHaveLength(1);
  });
});

describe('scheduleFailureAlert', () => {
  it('returns null for success, not-required, null, and expected environments', () => {
    expect(scheduleFailureAlert({ status: 'scheduled', notificationId: 'n1' })).toBeNull();
    expect(scheduleFailureAlert({ status: 'not-required' })).toBeNull();
    expect(scheduleFailureAlert(null)).toBeNull();
    expect(
      scheduleFailureAlert({ status: 'failed', reason: 'unsupported-environment', message: 'x' }),
    ).toBeNull();
  });

  it('offers system settings for permission and channel blocks', () => {
    for (const reason of ['permission-denied', 'channel-blocked'] as const) {
      const alert = scheduleFailureAlert({ status: 'failed', reason, message: 'x' });
      expect(alert?.showSettings).toBe(true);
      expect(alert?.title).toContain('Task saved');
    }
  });

  it('explains past dates without a settings action', () => {
    const alert = scheduleFailureAlert({ status: 'failed', reason: 'past-date', message: 'x' });
    expect(alert?.showSettings).toBe(false);
    expect(alert?.message).toContain('already past');
  });
});

describe('reconcileNotifications', () => {
  const task = (overrides = {}) => ({
    id: 't1',
    title: 'Title',
    reminder_time: new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString(),
    priority_reminder: false,
    ...overrides,
  });

  it('schedules missing reminders and never duplicates on repeat runs', async () => {
    upcomingMock.mockResolvedValue([task()]);

    await reconcileNotifications();
    await reconcileNotifications();

    expect(scheduled).toHaveLength(1);
    expect(store.get('notif_id_for_task_t1')).toBe('notif-1');
  });

  it('keeps a valid scheduled notification and removes only its duplicates', async () => {
    upcomingMock.mockResolvedValue([task()]);
    await reconcileNotifications();
    // A stale duplicate with a wrong time for the same task.
    scheduled.push({
      identifier: 'stale-dup',
      content: { data: { type: 'task_reminder', taskId: 't1', reminderTime: new Date().toISOString() } },
      trigger: {},
    });

    await reconcileNotifications();

    expect(scheduled.map((entry) => entry.identifier)).toEqual(['notif-1']);
  });

  it('cancels notifications whose task genuinely lost its reminder', async () => {
    upcomingMock.mockResolvedValue([task()]);
    await reconcileNotifications();
    expect(scheduled).toHaveLength(1);

    upcomingMock.mockResolvedValue([task({ reminder_time: null })]);
    await reconcileNotifications();

    expect(scheduled).toHaveLength(0);
    expect(store.size).toBe(0);
  });

  it('cancels reminders for tasks the API no longer returns', async () => {
    upcomingMock.mockResolvedValue([task()]);
    await reconcileNotifications();
    upcomingMock.mockResolvedValue([]);

    await reconcileNotifications();

    expect(scheduled).toHaveLength(0);
    expect(store.size).toBe(0);
  });

  it('skips scheduling when permission is denied but still cancels obsolete entries', async () => {
    upcomingMock.mockResolvedValue([task()]);
    await reconcileNotifications();
    expect(scheduled).toHaveLength(1);

    expo.getPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);
    upcomingMock.mockResolvedValue([
      task({ id: 't2', reminder_time: new Date(Date.now() + 3 * 60 * 60 * 1000).toISOString() }),
    ]);
    await reconcileNotifications();

    // t1's obsolete notification was cancelled; t2 was never attempted.
    expect(scheduled).toHaveLength(0);
    expect(expo.scheduleNotificationAsync).toHaveBeenCalledTimes(1);
  });

  it('leaves the mapping empty when scheduling fails mid-reconcile', async () => {
    upcomingMock.mockResolvedValue([task()]);
    scheduleImpl = () => Promise.resolve('ghost-id');

    await reconcileNotifications();

    expect(store.size).toBe(0);
    expect(scheduled).toHaveLength(0);
  });

  it('does not touch notifications without the task-reminder tag', async () => {
    scheduled.push({ identifier: 'other', content: { data: { type: 'notification_test' } }, trigger: {} });
    upcomingMock.mockResolvedValue([]);

    await reconcileNotifications();

    expect(scheduled.map((entry) => entry.identifier)).toEqual(['other']);
  });
});

describe('cancelTaskReminder', () => {
  it('cancels tagged notifications and clears the mapping', async () => {
    await scheduleTaskReminder('t1', 'Title', FUTURE(), false);
    expect(scheduled).toHaveLength(1);

    await cancelTaskReminder('t1');

    expect(scheduled).toHaveLength(0);
    expect(store.size).toBe(0);
  });
});

describe('reconcile channel gate', () => {
  const task = (overrides = {}) => ({
    id: 't1',
    title: 'Title',
    reminder_time: new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString(),
    priority_reminder: false,
    ...overrides,
  });

  it('schedules ordinary reminders while the priority channel is blocked', async () => {
    expo.getNotificationChannelAsync.mockImplementation(async (channelId: string) =>
      channelId === 'default' ? ({ importance: 4 } as any) : ({ importance: 0 } as any),
    );
    upcomingMock.mockResolvedValue([
      task({ id: 'ordinary' }),
      task({ id: 'priority', priority_reminder: true }),
    ]);

    await reconcileNotifications();

    expect(scheduled).toHaveLength(1);
    expect(store.get('notif_id_for_task_ordinary')).toBe('notif-1');
    expect(store.has('notif_id_for_task_priority')).toBe(false);
  });

  it('still cancels obsolete entries when every channel is blocked', async () => {
    upcomingMock.mockResolvedValue([task()]);
    await reconcileNotifications();
    expect(scheduled).toHaveLength(1);

    expo.getNotificationChannelAsync.mockResolvedValue({ importance: 0 } as any);
    upcomingMock.mockResolvedValue([]);

    await reconcileNotifications();

    expect(scheduled).toHaveLength(0);
    expect(store.size).toBe(0);
  });

  it('treats a never-created channel as open', async () => {
    // Gate reads (default, priority, legacy), then the schedule path reads,
    // creates, and re-reads the default channel.
    expo.getNotificationChannelAsync
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(null)
      .mockResolvedValue({ importance: 4 } as any);
    upcomingMock.mockResolvedValue([task()]);

    await reconcileNotifications();

    expect(scheduled).toHaveLength(1);
  });
});

describe('isDndLimiting', () => {
  it.each([
    [1, false],
    [2, false],
    [3, true],
    [4, true],
    [5, true],
  ])('maps interruption filter %s to %s', (filter, expected) => {
    expect(isDndLimiting(filter)).toBe(expected);
  });

  it('returns false for missing or malformed values', () => {
    for (const bad of [null, undefined, 'none', {}, 99]) {
      expect(isDndLimiting(bad)).toBe(false);
    }
  });
});

describe('getNotificationEnvironmentState', () => {
  it('reports permission, channels, and DND state without side effects', async () => {
    expo.getPermissionsAsync.mockResolvedValue({
      status: 'granted',
      android: { interruptionFilter: 4 },
    } as any);
    expo.getNotificationChannelAsync.mockImplementation(async (channelId: string) =>
      channelId === 'default' ? ({ importance: 4 } as any) : ({ importance: 0 } as any),
    );

    const state = await getNotificationEnvironmentState();

    expect(state).toEqual({
      supported: true,
      permissionGranted: true,
      defaultChannelBlocked: false,
      priorityChannelBlocked: true,
      dndLimiting: true,
    });
    expect(expo.requestPermissionsAsync).not.toHaveBeenCalled();
    expect(expo.setNotificationChannelAsync).not.toHaveBeenCalled();
  });

  it('reports unsupported platforms without touching native APIs', async () => {
    mockPlatform.OS = 'ios';

    const state = await getNotificationEnvironmentState();

    expect(state.supported).toBe(false);
    expect(state.permissionGranted).toBeNull();
    expect(expo.getPermissionsAsync).not.toHaveBeenCalled();
  });

  it('degrades to nulls when state cannot be observed', async () => {
    expo.getPermissionsAsync.mockRejectedValue(new Error('unavailable'));

    const state = await getNotificationEnvironmentState();

    expect(state).toEqual({
      supported: true,
      permissionGranted: null,
      defaultChannelBlocked: null,
      priorityChannelBlocked: null,
      dndLimiting: null,
    });
  });

  it('leaves channel fields null when channels do not exist yet', async () => {
    expo.getPermissionsAsync.mockResolvedValue({
      status: 'granted',
      android: { interruptionFilter: 2 },
    } as any);
    expo.getNotificationChannelAsync.mockResolvedValue(null);

    const state = await getNotificationEnvironmentState();

    expect(state.defaultChannelBlocked).toBeNull();
    expect(state.priorityChannelBlocked).toBeNull();
    expect(state.dndLimiting).toBe(false);
  });
});

describe('verifyTestNotification', () => {
  const receivedListener = () =>
    (expo.addNotificationReceivedListener as jest.Mock).mock.calls[0][0];

  function testReceipt(identifier: string) {
    return {
      request: {
        identifier,
        content: { data: { type: 'notification_test' } },
      },
    } as any;
  }

  it('reports received when the OS delivers the test', async () => {
    const pending = verifyTestNotification(1000);
    // Let the schedule half finish so the listener is registered.
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    receivedListener()(testReceipt('notif-1'));

    const outcome = await pending;
    expect(outcome.state).toBe('received');
    if (outcome.state === 'received') {
      expect(outcome.notificationId).toBe('notif-1');
      expect(outcome.receivedAfterMs).toBeGreaterThanOrEqual(0);
    }
  });

  it('ignores unrelated notifications while waiting', async () => {
    const pending = verifyTestNotification(60);
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    receivedListener()({
      request: { identifier: 'other', content: { data: { type: 'task_reminder' } } },
    } as any);

    const outcome = await pending;
    expect(outcome).toMatchObject({ state: 'scheduled-unconfirmed' });
  });

  it('reports scheduled-unconfirmed when nothing arrives in time', async () => {
    const outcome = await verifyTestNotification(20);

    expect(outcome).toMatchObject({ state: 'scheduled-unconfirmed', notificationId: 'notif-1' });
    if (outcome.state === 'scheduled-unconfirmed') {
      expect(outcome.waitedMs).toBeGreaterThanOrEqual(0);
    }
    // The state never claims delivery or failure.
    expect(outcome.state).not.toBe('received');
  });

  it('reports failed with the specific reason when scheduling fails', async () => {
    expo.getPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);
    expo.requestPermissionsAsync.mockResolvedValue({ status: 'denied' } as any);

    const outcome = await verifyTestNotification(20);

    expect(outcome.state).toBe('failed');
    if (outcome.state === 'failed') {
      expect(outcome.message).toContain('denied');
    }
    expect(expo.addNotificationReceivedListener).not.toHaveBeenCalled();
  });
});
