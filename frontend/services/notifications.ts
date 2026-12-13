import * as Notifications from 'expo-notifications';
import Constants from 'expo-constants';
import * as Device from 'expo-device';
import { Platform } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import type { UpcomingReminderTask } from './tasks';
import { recordTaskEvent } from './taskEvents';
import { localDateString } from '../utils/localDate';
import {
  DAILY_OUTSTANDING_TITLE,
  dailyOutstandingBody,
  decideDailyRefresh,
} from '../utils/dailyOutstandingReminder';

const STORAGE_KEY_PREFIX = 'notif_id_for_task_';
const STORAGE_TIME_PREFIX = 'notif_time_for_task_';
const TASK_REMINDER_TYPE = 'task_reminder';
const TEST_NOTIFICATION_TYPE = 'notification_test';
const DAILY_OUTSTANDING_TYPE = 'daily_outstanding';
const DAILY_OUTSTANDING_CATEGORY = 'daily-outstanding';
const DAILY_ID_KEY = 'daily_outstanding_id';
const DAILY_DATE_KEY = 'daily_outstanding_date';
const DAILY_COUNT_KEY = 'daily_outstanding_count';
const DAILY_DELIVERED_KEY = 'daily_outstanding_delivered';
const DEFAULT_CHANNEL_ID = 'default';
// Android ignores behavior changes (vibration, sound, importance) on an
// existing channel ID, so the distinct priority vibration lives on a new
// versioned channel. The legacy ID is read-only: it seeds the new
// channel's importance/vibration prefs and is never created, scheduled
// to, modified, or deleted (already-scheduled reminders still need it).
const LEGACY_PRIORITY_CHANNEL_ID = 'priority-reminders';
const PRIORITY_CHANNEL_ID = 'priority-reminders-v2';
// Short double buzz (ordinary) vs long double buzz (priority): told apart
// by feel, without reading the notification text.
const ORDINARY_VIBRATION_PATTERN = [0, 250, 250, 250];
const PRIORITY_VIBRATION_PATTERN = [0, 500, 200, 500];
// Android NotificationManager interruption filters. Only ALL (2) lets every
// notification interrupt; the rest mean a Do Not Disturb mode is limiting
// delivery. UNKNOWN (1) is treated as not-limiting (nothing observed).
const DND_LIMITING_FILTERS = new Set([3, 4, 5]);

/** Every way a reminder scheduling attempt can end. Never treat null as success. */
export type ScheduleFailureReason =
  | 'permission-denied'
  | 'channel-unavailable'
  | 'channel-blocked'
  | 'invalid-date'
  | 'past-date'
  | 'unsupported-environment'
  | 'scheduling-error';

export type ScheduleResult =
  | { status: 'scheduled'; notificationId: string }
  | { status: 'not-required' }
  | { status: 'failed'; reason: ScheduleFailureReason; message: string };

/**
 * User-facing alert content for a scheduling failure, or null when no alert
 * is wanted (success, not-required, or expected dev-environment limits).
 * Never includes task content — messages are fixed strings.
 */
export function scheduleFailureAlert(
  result: ScheduleResult | null | undefined,
): { title: string; message: string; showSettings: boolean } | null {
  if (!result || result.status !== 'failed') return null;
  switch (result.reason) {
    case 'unsupported-environment':
      return null;
    case 'permission-denied':
      return {
        title: 'Task saved, reminder is off',
        message: 'Notifications are turned off for Elvyn, so this reminder was not set. Turn them on in system settings and reschedule the task.',
        showSettings: true,
      };
    case 'channel-blocked':
      return {
        title: 'Task saved, reminder is off',
        message: 'The Elvyn reminder channel is disabled in system settings, so this reminder was not set. Re-enable it and reschedule the task.',
        showSettings: true,
      };
    case 'past-date':
      return {
        title: 'Task saved, reminder skipped',
        message: 'The reminder time is already past, so no reminder was set. The task itself is saved — pick a future time to be reminded.',
        showSettings: false,
      };
    case 'channel-unavailable':
    case 'invalid-date':
    case 'scheduling-error':
    default:
      return {
        title: 'Task saved, reminder not set',
        message: 'Something went wrong while setting the reminder. The task itself is saved — please reschedule it to try again.',
        showSettings: false,
      };
  }
}
const isExpoGo = (() => {
  const constants = Constants as typeof Constants & { expoGo?: boolean };
  return (
    constants.appOwnership === 'expo' ||
    constants.executionEnvironment === 'storeClient' ||
    constants.expoGo === true
  );
})();

export async function requestNotificationPermissions(): Promise<boolean> {
  if (isExpoGo || Platform.OS === 'web') return false;
  try {
    Notifications.setNotificationHandler({
      handleNotification: async () => ({
        shouldShowAlert: true,
        shouldPlaySound: true,
        shouldSetBadge: false,
        shouldShowBanner: true,
        shouldShowList: true,
      }),
    });
  } catch {}

  if (!Device.isDevice) {
    console.error('Push notifications only work on physical devices');
    return false;
  }

  const { status: existingStatus } = await Notifications.getPermissionsAsync();
  let finalStatus = existingStatus;

  if (existingStatus !== 'granted') {
    const { status } = await Notifications.requestPermissionsAsync();
    finalStatus = status;
  }

  if (finalStatus !== 'granted') {
    console.log('Notification permission denied');
    return false;
  }

  if (Platform.OS === 'android') {
    await Notifications.setNotificationChannelAsync('default', {
      name: 'default',
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: ORDINARY_VIBRATION_PATTERN,
    });
  }

  return true;
}

export async function scheduleTestNotification(): Promise<{
  notificationId: string;
  permissionStatus: string;
  channelImportance: number | null;
}> {
  if (isExpoGo || Platform.OS !== 'android' || !Device.isDevice) {
    throw new Error('The notification test requires the installed Android app on a phone.');
  }

  const permissionGranted = await requestNotificationPermissions();
  const permissions = await Notifications.getPermissionsAsync();
  if (!permissionGranted) {
    throw new Error(`Android notification permission is ${permissions.status}.`);
  }

  const channel = await Notifications.getNotificationChannelAsync(DEFAULT_CHANNEL_ID);
  if (channel?.importance === Notifications.AndroidImportance.NONE) {
    throw new Error('Android has disabled the app notification channel. Enable it in system settings.');
  }

  const notificationId = await Notifications.scheduleNotificationAsync({
    content: {
      title: 'Elvyn notification test',
      body: 'Local notifications are working on this device.',
      sound: true,
      data: { type: TEST_NOTIFICATION_TYPE },
    },
    trigger: {
      type: Notifications.SchedulableTriggerInputTypes.DATE,
      date: new Date(Date.now() + 8000),
    },
  });

  const scheduled = await Notifications.getAllScheduledNotificationsAsync();
  if (!scheduled.some((notification) => notification.identifier === notificationId)) {
    throw new Error('Android did not keep the test notification in its scheduled list.');
  }

  return {
    notificationId,
    permissionStatus: permissions.status,
    channelImportance: channel?.importance ?? null,
  };
}

export type TestVerificationOutcome =
  | { state: 'received'; notificationId: string; receivedAfterMs: number }
  | { state: 'scheduled-unconfirmed'; notificationId: string; waitedMs: number }
  | { state: 'failed'; message: string };

/**
 * Schedules a test notification and watches for its actual receipt.
 * 'received' means the OS delivered it to the app listener; anything else
 * must never be presented as proof of delivery. A backgrounded or
 * terminated app cannot observe receipt, so that case reports
 * 'scheduled-unconfirmed' — never failure.
 */
export async function verifyTestNotification(timeoutMs = 15000): Promise<TestVerificationOutcome> {
  let scheduled: { notificationId: string };
  try {
    scheduled = await scheduleTestNotification();
  } catch (error) {
    return {
      state: 'failed',
      message: error instanceof Error && error.message
        ? error.message
        : 'The test notification could not be scheduled.',
    };
  }
  const startedAt = Date.now();
  return new Promise<TestVerificationOutcome>((resolve) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      subscription.remove();
      resolve({
        state: 'scheduled-unconfirmed',
        notificationId: scheduled.notificationId,
        waitedMs: Date.now() - startedAt,
      });
    }, timeoutMs);
    const subscription = Notifications.addNotificationReceivedListener((notification) => {
      if (settled) return;
      const request = notification.request;
      const matchesId = request.identifier === scheduled.notificationId;
      const matchesTest = request.content.data?.type === TEST_NOTIFICATION_TYPE;
      if (!matchesId && !matchesTest) return;
      settled = true;
      clearTimeout(timer);
      subscription.remove();
      resolve({
        state: 'received',
        notificationId: request.identifier,
        receivedAfterMs: Date.now() - startedAt,
      });
    });
  });
}

/** Pure mapping of Android's interruption filter to "DND is limiting". */
export function isDndLimiting(interruptionFilter: unknown): boolean {
  return typeof interruptionFilter === 'number' && DND_LIMITING_FILTERS.has(interruptionFilter);
}

export type NotificationEnvironmentState = {
  supported: boolean;
  permissionGranted: boolean | null;
  defaultChannelBlocked: boolean | null;
  priorityChannelBlocked: boolean | null;
  /** True when a Do Not Disturb mode is currently limiting interruptions. */
  dndLimiting: boolean | null;
};

/**
 * Reads the current notification environment for settings display. Read-only:
 * never requests permission, never creates or modifies channels. All fields
 * are null when they could not be observed (unsupported platform or error).
 */
export async function getNotificationEnvironmentState(): Promise<NotificationEnvironmentState> {
  const unknown: NotificationEnvironmentState = {
    supported: false,
    permissionGranted: null,
    defaultChannelBlocked: null,
    priorityChannelBlocked: null,
    dndLimiting: null,
  };
  if (isExpoGo || Platform.OS !== 'android' || !Device.isDevice) return unknown;
  try {
    const permissions = await Notifications.getPermissionsAsync();
    const permissionGranted = permissions.status === 'granted';
    let defaultChannelBlocked: boolean | null = null;
    let priorityChannelBlocked: boolean | null = null;
    try {
      const [defaultChannel, priorityChannel, legacyPriorityChannel] = await Promise.all([
        Notifications.getNotificationChannelAsync(DEFAULT_CHANNEL_ID),
        Notifications.getNotificationChannelAsync(PRIORITY_CHANNEL_ID),
        Notifications.getNotificationChannelAsync(LEGACY_PRIORITY_CHANNEL_ID),
      ]);
      if (defaultChannel) {
        defaultChannelBlocked = defaultChannel.importance === Notifications.AndroidImportance.NONE;
      }
      const effectivePriority = priorityChannel ?? legacyPriorityChannel;
      if (effectivePriority) {
        priorityChannelBlocked = effectivePriority.importance === Notifications.AndroidImportance.NONE;
      }
    } catch {
      // Channel state stays null; permission state below is still useful.
    }
    const android = (permissions as { android?: { interruptionFilter?: unknown } }).android;
    const filter = android?.interruptionFilter;
    return {
      supported: true,
      permissionGranted,
      defaultChannelBlocked,
      priorityChannelBlocked,
      dndLimiting: typeof filter === 'number' ? isDndLimiting(filter) : null,
    };
  } catch {
    return { ...unknown, supported: true };
  }
}

/**
 * Ensures the Android channel a reminder needs. A never-created channel is
 * created with the app's standard config; an existing channel is never
 * modified, so user preferences (including lower importance) are preserved.
 *
 * Priority uses the versioned channel: a blocked legacy channel blocks
 * creation (never bypassed), and a user-lowered importance or disabled
 * vibration on the legacy channel is inherited by the new channel.
 */
async function ensureReminderChannel(
  channelId: string,
): Promise<{ usable: true } | { usable: false; blocked: boolean }> {
  if (Platform.OS !== 'android') return { usable: true };
  try {
    const existing = await Notifications.getNotificationChannelAsync(channelId);
    if (existing) {
      return existing.importance === Notifications.AndroidImportance.NONE
        ? { usable: false, blocked: true }
        : { usable: true };
    }
    if (channelId === PRIORITY_CHANNEL_ID) {
      const legacy = await Notifications.getNotificationChannelAsync(LEGACY_PRIORITY_CHANNEL_ID);
      if (legacy?.importance === Notifications.AndroidImportance.NONE) {
        return { usable: false, blocked: true };
      }
      const legacyImportance = legacy?.importance;
      await Notifications.setNotificationChannelAsync(PRIORITY_CHANNEL_ID, {
        name: 'Priority Reminders',
        importance:
          typeof legacyImportance === 'number' && legacyImportance < Notifications.AndroidImportance.MAX
            ? legacyImportance
            : Notifications.AndroidImportance.MAX,
        bypassDnd: true,
        enableVibrate: legacy?.enableVibrate !== false,
        vibrationPattern: PRIORITY_VIBRATION_PATTERN,
      });
    } else {
      await Notifications.setNotificationChannelAsync(DEFAULT_CHANNEL_ID, {
        name: 'default',
        importance: Notifications.AndroidImportance.HIGH,
        vibrationPattern: ORDINARY_VIBRATION_PATTERN,
      });
    }
    const created = await Notifications.getNotificationChannelAsync(channelId);
    if (!created || created.importance === Notifications.AndroidImportance.NONE) {
      return { usable: false, blocked: created?.importance === Notifications.AndroidImportance.NONE };
    }
    return { usable: true };
  } catch {
    return { usable: false, blocked: false };
  }
}

export async function scheduleTaskReminder(
  taskId: string,
  title: string,
  reminderDate: Date,
  priorityReminder = false,
): Promise<ScheduleResult> {
  if (isExpoGo || Platform.OS === 'web' || !Device.isDevice) {
    return {
      status: 'failed',
      reason: 'unsupported-environment',
      message: 'Local reminders need the installed app on a physical phone.',
    };
  }
  if (!(reminderDate instanceof Date) || !Number.isFinite(reminderDate.getTime())) {
    return {
      status: 'failed',
      reason: 'invalid-date',
      message: 'The reminder time is not a valid date.',
    };
  }
  if (reminderDate.getTime() <= Date.now()) {
    return {
      status: 'failed',
      reason: 'past-date',
      message: 'The reminder time is already past.',
    };
  }

  let permissionGranted = false;
  try {
    permissionGranted = await requestNotificationPermissions();
  } catch {
    permissionGranted = false;
  }
  if (!permissionGranted) {
    return {
      status: 'failed',
      reason: 'permission-denied',
      message: 'Notification permission is not granted.',
    };
  }

  const channelId = priorityReminder ? PRIORITY_CHANNEL_ID : DEFAULT_CHANNEL_ID;
  const channel = await ensureReminderChannel(channelId);
  if (!channel.usable) {
    return {
      status: 'failed',
      reason: channel.blocked ? 'channel-blocked' : 'channel-unavailable',
      message: channel.blocked
        ? 'The reminder notification channel is disabled in system settings.'
        : 'The reminder notification channel is unavailable.',
    };
  }

  let notificationId: string;
  try {
    notificationId = await Notifications.scheduleNotificationAsync({
      content: {
        title: 'Task Reminder',
        body: title,
        sound: true,
        data: {
          type: TASK_REMINDER_TYPE,
          taskId,
          reminderTime: reminderDate.toISOString(),
          priorityReminder,
        },
      },
      trigger: {
        type: Notifications.SchedulableTriggerInputTypes.DATE,
        date: reminderDate,
        ...(Platform.OS === 'android' && { channelId }),
      },
    });
  } catch (error) {
    return {
      status: 'failed',
      reason: 'scheduling-error',
      message: `The system rejected the reminder (${error instanceof Error ? error.name : 'error'}).`,
    };
  }

  try {
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    if (!scheduled.some((notification) => notification.identifier === notificationId)) {
      return {
        status: 'failed',
        reason: 'scheduling-error',
        message: 'Android did not keep the reminder in its scheduled list.',
      };
    }
  } catch {
    return {
      status: 'failed',
      reason: 'scheduling-error',
      message: 'The reminder could not be verified with the system scheduler.',
    };
  }

  await AsyncStorage.multiSet([
    [STORAGE_KEY_PREFIX + taskId, notificationId],
    [STORAGE_TIME_PREFIX + taskId, reminderDate.toISOString()],
  ]);
  void recordTaskEvent(taskId, 'reminder_scheduled', reminderDate.toISOString(), notificationId);
  return { status: 'scheduled', notificationId };
}

export async function cancelTaskReminder(taskId: string): Promise<void> {
  if (isExpoGo || Platform.OS === 'web') return;
  const notificationId = await AsyncStorage.getItem(STORAGE_KEY_PREFIX + taskId);
  try {
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    const ownedIds = scheduled
      .filter((notification) =>
        notification.content.data?.type === TASK_REMINDER_TYPE &&
        notification.content.data?.taskId === taskId,
      )
      .map((notification) => notification.identifier);
    const ids = new Set([...ownedIds, ...(notificationId ? [notificationId] : [])]);
    await Promise.allSettled([...ids].map((id) => Notifications.cancelScheduledNotificationAsync(id)));
  } finally {
    await AsyncStorage.multiRemove([
      STORAGE_KEY_PREFIX + taskId,
      STORAGE_TIME_PREFIX + taskId,
    ]);
  }
}

export async function rescheduleTaskReminder(
  taskId: string,
  title: string,
  newReminderDate: Date | null | undefined,
  priorityReminder = false,
): Promise<ScheduleResult> {
  await cancelTaskReminder(taskId);
  if (!newReminderDate) return { status: 'not-required' };
  return scheduleTaskReminder(taskId, title, newReminderDate, priorityReminder);
}

let reconciliation: Promise<void> | null = null;

export function reconcileNotifications(): Promise<void> {
  if (isExpoGo || Platform.OS === 'web') return Promise.resolve();
  if (reconciliation) return reconciliation;
  reconciliation = reconcileTaskReminders().finally(() => {
    reconciliation = null;
  });
  return reconciliation;
}

export async function clearTaskReminders(): Promise<void> {
  if (isExpoGo || Platform.OS === 'web') return;
  try {
    const keys = await AsyncStorage.getAllKeys();
    const idKeys = keys.filter((key) => key.startsWith(STORAGE_KEY_PREFIX));
    const timeKeys = keys.filter((key) => key.startsWith(STORAGE_TIME_PREFIX));
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    const scheduledIds = new Set(scheduled.map((notification) => notification.identifier));
    const ownedIds = scheduled
      .filter((notification) => notification.content.data?.type === TASK_REMINDER_TYPE)
      .map((notification) => notification.identifier);
    const ids = await AsyncStorage.multiGet(idKeys);
    const mappedIds = ids
      .map(([, id]) => id)
      .filter((id): id is string => Boolean(id && scheduledIds.has(id)));
    const allTaskReminderIds = new Set([...ownedIds, ...mappedIds]);
    await Promise.allSettled(
      [...allTaskReminderIds].map((id) => Notifications.cancelScheduledNotificationAsync(id)),
    );
    await AsyncStorage.multiRemove([...idKeys, ...timeKeys]);
  } catch (error) {
    console.warn('Could not clear reminders after sign-out', error);
  }
}

/**
 * One shared daily reminder for outstanding tasks (5 PM local, at most one
 * per day, only while incomplete tasks are due today). The pure policy
 * lives in utils/dailyOutstandingReminder; this module only reads state,
 * schedules through the existing channel/permission gates, and persists
 * the outcome. Never assigns times to tasks and never touches per-task
 * reminders.
 */
let dailyRefresh: Promise<void> | null = null;

export function refreshDailyOutstandingReminder(): Promise<void> {
  if (isExpoGo || Platform.OS === 'web') return Promise.resolve();
  if (dailyRefresh) return dailyRefresh;
  dailyRefresh = refreshDailyOutstanding().finally(() => {
    dailyRefresh = null;
  });
  return dailyRefresh;
}

async function refreshDailyOutstanding(): Promise<void> {
  try {
    // Lazy like reconcileTaskReminders: tasks.ts imports this module.
    const { getTasksByDate } = await import('./tasks');
    const now = new Date();
    const today = localDateString(now);
    let outstanding = 0;
    try {
      const dueToday = await getTasksByDate(today, 'incomplete');
      outstanding = dueToday.filter(
        (task: { status?: string }) => task.status !== 'completed' && task.status !== 'cancelled',
      ).length;
    } catch {
      // Offline or logged out: leave any existing schedule exactly as is.
      return;
    }

    const stored = await AsyncStorage.multiGet([
      DAILY_ID_KEY,
      DAILY_DATE_KEY,
      DAILY_COUNT_KEY,
      DAILY_DELIVERED_KEY,
    ]);
    const byKey = new Map(stored);
    let scheduledId = byKey.get(DAILY_ID_KEY) ?? null;
    const scheduledForDate = byKey.get(DAILY_DATE_KEY) ?? null;
    const scheduledCountRaw = byKey.get(DAILY_COUNT_KEY);
    const deliveredDate = byKey.get(DAILY_DELIVERED_KEY) ?? null;

    const scheduled = await Notifications.getAllScheduledNotificationsAsync().catch(() => []);
    if (!scheduledId) {
      // Adopt a tagged reminder whose mapping was lost, same as reconcile.
      const tagged = scheduled.find(
        (notification) =>
          notification.content.data?.type === DAILY_OUTSTANDING_TYPE &&
          notification.content.data?.date === today,
      );
      if (tagged) scheduledId = tagged.identifier;
    }
    const scheduledIdPresent = scheduledId
      ? scheduled.some((notification) => notification.identifier === scheduledId)
      : false;

    const decision = decideDailyRefresh({
      now,
      outstandingCount: outstanding,
      scheduledForDate,
      scheduledIdPresent,
      deliveredDate,
      scheduledCount: scheduledCountRaw ? Number(scheduledCountRaw) : null,
    });

    if (decision.action === 'none') return;

    if (decision.action === 'mark-delivered') {
      await AsyncStorage.multiSet([[DAILY_DELIVERED_KEY, today]]);
      await AsyncStorage.multiRemove([DAILY_ID_KEY, DAILY_DATE_KEY, DAILY_COUNT_KEY]);
      return;
    }

    if (scheduledId) {
      await Notifications.cancelScheduledNotificationAsync(scheduledId).catch(() => {});
    }
    await AsyncStorage.multiRemove([DAILY_ID_KEY, DAILY_DATE_KEY, DAILY_COUNT_KEY]);
    if (decision.action === 'cancel') return;

    // Schedule: read-only gates only — a background refresh must never pop
    // a permission prompt. The next pass retries once the user allows.
    const gate = await schedulingGate();
    if (!gate.ordinary) return;
    const channel = await ensureReminderChannel(DEFAULT_CHANNEL_ID);
    if (!channel.usable) return;
    try {
      await Notifications.setNotificationCategoryAsync(DAILY_OUTSTANDING_CATEGORY, [
        {
          identifier: 'review',
          buttonTitle: 'Review Tasks',
          options: { opensAppToForeground: true },
        },
        {
          identifier: 'later',
          buttonTitle: 'Later',
          options: { opensAppToForeground: false },
        },
      ]);
    } catch {
      // Older platforms: the default tap still opens the app.
    }
    let notificationId: string;
    try {
      notificationId = await Notifications.scheduleNotificationAsync({
        content: {
          title: DAILY_OUTSTANDING_TITLE,
          body: dailyOutstandingBody(outstanding),
          sound: true,
          categoryIdentifier: DAILY_OUTSTANDING_CATEGORY,
          data: { type: DAILY_OUTSTANDING_TYPE, date: today, count: outstanding },
        },
        trigger: {
          type: Notifications.SchedulableTriggerInputTypes.DATE,
          date: decision.fireDate,
          ...(Platform.OS === 'android' && { channelId: DEFAULT_CHANNEL_ID }),
        },
      });
    } catch {
      return;
    }
    const kept = await Notifications.getAllScheduledNotificationsAsync().catch(() => []);
    if (!kept.some((notification) => notification.identifier === notificationId)) return;
    await AsyncStorage.multiSet([
      [DAILY_ID_KEY, notificationId],
      [DAILY_DATE_KEY, today],
      [DAILY_COUNT_KEY, String(outstanding)],
    ]);
  } catch (error) {
    console.warn('Daily outstanding reminder refresh failed:', error);
  }
}

/** Cancel the shared daily reminder and forget its state (sign-out). */
export async function clearDailyOutstandingReminder(): Promise<void> {
  if (isExpoGo || Platform.OS === 'web') return;
  try {
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    const tagged = scheduled
      .filter((notification) => notification.content.data?.type === DAILY_OUTSTANDING_TYPE)
      .map((notification) => notification.identifier);
    const mapped = await AsyncStorage.getItem(DAILY_ID_KEY);
    const ids = new Set([...tagged, ...(mapped ? [mapped] : [])]);
    await Promise.allSettled([...ids].map((id) => Notifications.cancelScheduledNotificationAsync(id)));
    await AsyncStorage.multiRemove([DAILY_ID_KEY, DAILY_DATE_KEY, DAILY_COUNT_KEY, DAILY_DELIVERED_KEY]);
  } catch (error) {
    console.warn('Could not clear the daily reminder after sign-out', error);
  }
}

type SchedulingGate = {
  ordinary: boolean;
  priority: boolean;
};

/**
 * Reads (never requests) whether this run is allowed to schedule, per
 * channel. When permission is denied or a channel is explicitly blocked,
 * scheduling to that channel is skipped while cancellation still proceeds,
 * so repeats never hammer a state the user must fix in system settings.
 * A never-created channel stays open: the schedule path creates it.
 */
async function schedulingGate(): Promise<SchedulingGate> {
  const closed: SchedulingGate = { ordinary: false, priority: false };
  try {
    const permissions = await Notifications.getPermissionsAsync();
    if (permissions.status !== 'granted') return closed;
    if (Platform.OS !== 'android') return { ordinary: true, priority: true };
    const [defaultChannel, priorityChannel, legacyPriorityChannel] = await Promise.all([
      Notifications.getNotificationChannelAsync(DEFAULT_CHANNEL_ID),
      Notifications.getNotificationChannelAsync(PRIORITY_CHANNEL_ID),
      Notifications.getNotificationChannelAsync(LEGACY_PRIORITY_CHANNEL_ID),
    ]);
    const open = (importance: number | undefined) =>
      importance === undefined || importance !== Notifications.AndroidImportance.NONE;
    return {
      ordinary: open(defaultChannel?.importance),
      priority: open((priorityChannel ?? legacyPriorityChannel)?.importance),
    };
  } catch {
    return closed;
  }
}

async function reconcileTaskReminders() {
  try {
    const { getUpcomingTasks } = await import('./tasks');
    const upcoming = await getUpcomingTasks(14);
    const gate = await schedulingGate();
    if (!gate.ordinary || !gate.priority) {
      console.warn('Skipping some reminder scheduling during reconcile: notifications unavailable.');
    }
    const tasksById = new Map(upcoming.map((task: UpcomingReminderTask) => [task.id, task]));
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    const scheduledIds = new Set(scheduled.map((notification) => notification.identifier));
    const taggedByTaskId = new Map<string, typeof scheduled>();
    for (const notification of scheduled) {
      const data = notification.content.data;
      if (data?.type !== TASK_REMINDER_TYPE || typeof data.taskId !== 'string') continue;
      const taskNotifications = taggedByTaskId.get(data.taskId) ?? [];
      taskNotifications.push(notification);
      taggedByTaskId.set(data.taskId, taskNotifications);
    }
    const keys = await AsyncStorage.getAllKeys();
    const reminderKeys = keys.filter((key) => key.startsWith(STORAGE_KEY_PREFIX));
    const now = Date.now();
    const horizon = now + 14 * 24 * 60 * 60 * 1000;
    const localTaskIds = new Set(reminderKeys.map((key) => key.slice(STORAGE_KEY_PREFIX.length)));

    const cancelKnownTaskNotifications = async (ids: string[]) => {
      await Promise.allSettled(
        [...new Set(ids)].filter((id) => scheduledIds.has(id))
          .map((id) => Notifications.cancelScheduledNotificationAsync(id)),
      );
    };

    for (const task of upcoming) {
      if (!task.reminder_time) {
        const storedId = await AsyncStorage.getItem(STORAGE_KEY_PREFIX + task.id);
        await cancelKnownTaskNotifications([
          ...(taggedByTaskId.get(task.id) ?? []).map((notification) => notification.identifier),
          ...(storedId ? [storedId] : []),
        ]);
        await AsyncStorage.multiRemove([
          STORAGE_KEY_PREFIX + task.id,
          STORAGE_TIME_PREFIX + task.id,
        ]);
        continue;
      }
      const currentTimestamp = Date.parse(task.reminder_time);
      if (!Number.isFinite(currentTimestamp)) continue;

      const key = STORAGE_KEY_PREFIX + task.id;
      const timeKey = STORAGE_TIME_PREFIX + task.id;
      const [storedId, savedTime] = await Promise.all([
        AsyncStorage.getItem(key),
        AsyncStorage.getItem(timeKey),
      ]);
      const savedTimestamp = savedTime ? Date.parse(savedTime) : Number.NaN;
      const taskNotifications = taggedByTaskId.get(task.id) ?? [];
      const matchingNotification = taskNotifications.find((notification) => {
        const scheduledTime = notification.content.data?.reminderTime;
        return typeof scheduledTime === 'string' && Date.parse(scheduledTime) === currentTimestamp;
      }) ?? taskNotifications.find((notification) =>
        notification.identifier === storedId && savedTimestamp === currentTimestamp,
      );

      if (matchingNotification) {
        const duplicates = taskNotifications
          .filter((notification) => notification.identifier !== matchingNotification.identifier)
          .map((notification) => notification.identifier);
        await cancelKnownTaskNotifications(duplicates);
        await AsyncStorage.multiSet([
          [key, matchingNotification.identifier],
          [timeKey, task.reminder_time],
        ]);
        continue;
      }

      await cancelKnownTaskNotifications([
        ...taskNotifications.map((notification) => notification.identifier),
        ...(storedId ? [storedId] : []),
      ]);
      await AsyncStorage.multiRemove([key, timeKey]);
      if (task.priority_reminder ? !gate.priority : !gate.ordinary) continue;
      const scheduled = await scheduleTaskReminder(
        task.id,
        task.title,
        new Date(currentTimestamp),
        task.priority_reminder,
      );
      // Only failures are logged, with the reason — never task content.
      if (scheduled.status === 'failed') {
        console.warn(`Reconcile could not schedule a reminder: ${scheduled.reason}.`);
      }
    }

    for (const key of reminderKeys) {
      const taskId = key.slice(STORAGE_KEY_PREFIX.length);
      if (tasksById.has(taskId)) continue;

      const timeKey = STORAGE_TIME_PREFIX + taskId;
      const [storedId, savedTime] = await Promise.all([
        AsyncStorage.getItem(key),
        AsyncStorage.getItem(timeKey),
      ]);
      const taskNotifications = taggedByTaskId.get(taskId) ?? [];
      const storedTimestamp = savedTime ? Date.parse(savedTime) : Number.NaN;
      const taggedTimestamp = taskNotifications
        .map(getTaskReminderTimestamp)
        .find((timestamp) => Number.isFinite(timestamp));
      const reminderTimestamp = Number.isFinite(storedTimestamp) ? storedTimestamp : taggedTimestamp;

      // Leave far-future reminders intact; stale/in-window task reminders for
      // tasks the API no longer returns are removed during this sync.
      if (!Number.isFinite(reminderTimestamp) || reminderTimestamp! <= horizon) {
        await cancelKnownTaskNotifications([
          ...taskNotifications.map((notification) => notification.identifier),
          ...(storedId ? [storedId] : []),
        ]);
        await AsyncStorage.multiRemove([key, timeKey]);
      }
    }

    // Also catch tagged reminders whose AsyncStorage mapping was lost. A
    // notification without our explicit type tag is never canceled here.
    for (const [taskId, taskNotifications] of taggedByTaskId) {
      if (tasksById.has(taskId) || localTaskIds.has(taskId)) continue;
      const timestamps = taskNotifications.map(getTaskReminderTimestamp);
      if (timestamps.some((timestamp) => Number.isFinite(timestamp) && timestamp > horizon)) continue;
      await cancelKnownTaskNotifications(taskNotifications.map((notification) => notification.identifier));
    }

    // The shared daily reminder rides the same pass; it never throws.
    await refreshDailyOutstanding();
  } catch (error) {
    console.warn('Notification reconciliation failed:', error);
  }
}

function getTaskReminderTimestamp(notification: Notifications.NotificationRequest): number {
  const reminderTime = notification.content.data?.reminderTime;
  if (typeof reminderTime === 'string') return Date.parse(reminderTime);

  const trigger = notification.trigger as unknown as { date?: string | number | Date; value?: string | number | Date };
  const value = trigger.date ?? trigger.value;
  if (value instanceof Date) return value.getTime();
  if (typeof value === 'number') return value;
  if (typeof value === 'string') return Date.parse(value);
  return Number.NaN;
}
