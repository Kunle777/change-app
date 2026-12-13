import AsyncStorage from '@react-native-async-storage/async-storage';
import { Platform } from 'react-native';
import * as Calendar from 'expo-calendar';

const EVENT_KEY_PREFIX = 'calendar_event_';
const TARGET_CALENDAR_KEY = 'calendar_sync_target_id';

type WritableCalendar = {
  id: string;
  allowsModifications: boolean;
  isPrimary?: boolean;
};

export interface CalendarSyncTask {
  id: string;
  title: string;
  description?: string | null;
  due_date?: string | null;
  reminder_time?: string | null;
  calendar_sync?: boolean;
}

const eventKey = (taskId: string) => `${EVENT_KEY_PREFIX}${taskId}`;

export async function isTaskSyncedToCalendar(taskId: string): Promise<boolean> {
  return Boolean(await AsyncStorage.getItem(eventKey(taskId)));
}

function validDate(value?: string | null): Date | null {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime()) ? date : null;
}

// Invoke only from an explicit calendar-sync action; never at app startup.
export async function requestCalendarPermission(): Promise<boolean> {
  if (Platform.OS === 'web') return false;
  const { status } = await Calendar.requestCalendarPermissionsAsync();
  return status === 'granted';
}

async function getWritableCalendarId(): Promise<string | null> {
  if (Platform.OS === 'web') return null;
  const calendars = await Calendar.getCalendarsAsync(Calendar.EntityTypes.EVENT);
  const storedId = await AsyncStorage.getItem(TARGET_CALENDAR_KEY);
  const stored = calendars.find((item) => item.id === storedId && item.allowsModifications);
  if (stored) return stored.id;

  let calendar: WritableCalendar | undefined;
  if (Platform.OS === 'ios') {
    const defaultCalendar = await Calendar.getDefaultCalendarAsync();
    if (defaultCalendar?.allowsModifications) calendar = defaultCalendar;
  } else {
    calendar = calendars.find((item) => item.allowsModifications && item.isPrimary)
      ?? calendars.find((item) => item.allowsModifications);
  }
  if (!calendar) return null;
  await AsyncStorage.setItem(TARGET_CALENDAR_KEY, calendar.id);
  return calendar.id;
}

function makeEvent(task: CalendarSyncTask, calendarId: string) {
  const reminderDate = validDate(task.reminder_time);
  const dueDate = validDate(task.due_date);
  const startDate = reminderDate ?? dueDate;
  if (!startDate) return null;
  const allDay = !reminderDate && Boolean(dueDate);
  const eventStartDate = allDay
    ? new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate())
    : startDate;
  const eventEndDate = allDay
    ? new Date(eventStartDate.getFullYear(), eventStartDate.getMonth(), eventStartDate.getDate() + 1)
    : new Date(eventStartDate.getTime() + 60 * 60 * 1000);
  return {
    calendarId,
    title: task.title,
    notes: task.description || undefined,
    startDate: eventStartDate,
    endDate: eventEndDate,
    allDay,
  };
}

export type CalendarSyncOptions = {
  /**
   * Already-validated master switch. Absent means "look it up": an explicit
   * false suppresses the write, anything unreadable proceeds so offline
   * saves keep working — reconcile enforces the truth on the next pass.
   */
  master?: boolean;
};

/**
 * Device-calendar write gated by the account-level master switch. An
 * explicit master OFF removes this device's event instead of writing;
 * an unreadable master proceeds so offline saves keep working.
 */
export async function syncTaskToCalendar(
  task: CalendarSyncTask,
  opts?: CalendarSyncOptions,
): Promise<string | null> {
  if (Platform.OS === 'web') return null;

  let master = opts?.master;
  if (master === undefined) {
    try {
      const { getMasterCalendarSync } = await import('./users');
      const fresh = await getMasterCalendarSync();
      master = typeof fresh === 'boolean' ? fresh : undefined;
    } catch {
      master = undefined;
    }
  }
  if (master === undefined) return writeTaskToCalendar(task);
  if (!master) {
    // Suppressed globally: without permission retry later, never orphan.
    const { status } = await Calendar.getCalendarPermissionsAsync();
    if (status !== 'granted') return null;
    await removeTaskFromCalendar(task.id);
    return null;
  }
  return writeTaskToCalendar(task);
}

async function writeTaskToCalendar(task: CalendarSyncTask): Promise<string | null> {
  if (Platform.OS === 'web') return null;

  const key = eventKey(task.id);
  const eventId = await AsyncStorage.getItem(key);
  const calendarId = task.calendar_sync ? await getWritableCalendarId() : null;
  if (task.calendar_sync && !calendarId) {
    throw new Error('No writable calendar is available on this device.');
  }
  const event = calendarId ? makeEvent(task, calendarId) : null;
  if (!event) {
    if (eventId) await removeTaskFromCalendar(task.id);
    return null;
  }
  if (eventId) {
    try {
      await Calendar.updateEventAsync(eventId, event);
      return eventId;
    } catch {
      // Native events can be deleted outside the app; replace a stale mapping.
    }
  }
  const newEventId = await Calendar.createEventAsync(event.calendarId, event);
  await AsyncStorage.setItem(key, newEventId);
  return newEventId;
}

export async function removeTaskFromCalendar(taskId: string): Promise<void> {
  if (Platform.OS === 'web') return;

  const key = eventKey(taskId);
  const eventId = await AsyncStorage.getItem(key);
  if (!eventId) return;
  try {
    // Removing a sync never prompts the user for permission.
    const { status } = await Calendar.getCalendarPermissionsAsync();
    if (status === 'granted') await Calendar.deleteEventAsync(eventId);
  } finally {
    await AsyncStorage.removeItem(key);
  }
}

export async function removeAllSyncedEvents(): Promise<void> {
  if (Platform.OS === 'web') return;

  const keys = await AsyncStorage.getAllKeys();
  const eventKeys = keys.filter((key) => key.startsWith(EVENT_KEY_PREFIX));
  const pairs = await AsyncStorage.multiGet(eventKeys);
  try {
    // Removing a sync never prompts the user for permission.
    const { status } = await Calendar.getCalendarPermissionsAsync();
    if (status === 'granted') {
      await Promise.allSettled(
        pairs.map(([, eventId]) =>
          eventId ? Calendar.deleteEventAsync(eventId) : Promise.resolve(),
        ),
      );
    }
  } finally {
    await AsyncStorage.multiRemove([...eventKeys, TARGET_CALENDAR_KEY]);
  }
}

const TERMINAL_TASK_STATUSES = new Set(['completed', 'cancelled']);

/**
 * Drop a locally mapped event only when the task is verifiably gone or
 * terminal. Anything else — offline, active, unreadable — keeps its event:
 * reconcile must never delete what it cannot verify.
 */
async function pruneTaskEventIfTerminal(taskId: string): Promise<void> {
  const { getTaskById } = await import('./tasks');
  let task: { status?: string } | null;
  try {
    task = await getTaskById(taskId);
  } catch (error: any) {
    if (error?.response?.status === 404) {
      await removeTaskFromCalendar(taskId);
    }
    return;
  }
  if (!task) {
    await removeTaskFromCalendar(taskId);
    return;
  }
  if (task.status && TERMINAL_TASK_STATUSES.has(task.status)) {
    await removeTaskFromCalendar(taskId);
  }
}

async function reconcileCalendarEventsInner(): Promise<void> {
  try {
    const [{ getCalendarSyncTasks }, { getMasterCalendarSync }] = await Promise.all([
      import('./tasks'),
      import('./users'),
    ]);
    // The master switch gates everything, but only an explicit boolean OFF
    // cleans up. Any failure or malformed answer aborts with events intact:
    // unknown is never OFF.
    const master = await getMasterCalendarSync();
    if (typeof master !== 'boolean') {
      console.warn('Could not reconcile calendar events: master switch unreadable.');
      return;
    }
    // Reconcile never prompts: without permission every event stays as-is.
    const { status } = await Calendar.getCalendarPermissionsAsync();
    if (status !== 'granted') return;
    if (!master) {
      // Account-level OFF: drop only this device's own mapped events. Every
      // other device does the same when it reconciles; nothing here touches
      // events other apps or the user created by hand.
      await removeAllSyncedEvents();
      return;
    }
    const serverTasks = await getCalendarSyncTasks();
    const serverIds = new Set(serverTasks.map((task) => task.id));
    await Promise.allSettled(
      serverTasks.map(async (task) => {
        try {
          // Master already validated ON above; don't refetch it per task.
          await syncTaskToCalendar({ ...task, calendar_sync: true }, { master: true });
        } catch (error) {
          console.warn('Could not sync a task to the calendar during reconcile', error);
        }
      }),
    );
    const keys = await AsyncStorage.getAllKeys();
    const staleIds = keys
      .filter((key) => key.startsWith(EVENT_KEY_PREFIX))
      .map((key) => key.slice(EVENT_KEY_PREFIX.length))
      .filter((taskId) => !serverIds.has(taskId));
    await Promise.allSettled(
      staleIds.map((taskId) =>
        pruneTaskEventIfTerminal(taskId).catch((error) =>
          console.warn('Could not prune a calendar event during reconcile', error),
        ),
      ),
    );
  } catch (error) {
    // Offline or unreachable server: leave every local event untouched.
    console.warn('Could not reconcile calendar events', error);
  }
}

let reconciliation: Promise<void> | null = null;

/**
 * Foreground pass gated by the account-level master switch. When ON, create
 * or refresh one native event per sync-enabled task, and drop local events
 * whose tasks are verifiably deleted, completed, or cancelled. When OFF,
 * remove this device's own mapped events. Idempotent and safe to repeat;
 * never prompts for permission and never deletes on suspicion — an
 * unreachable or unreadable master switch aborts with events intact.
 */
export function reconcileCalendarEvents(): Promise<void> {
  if (Platform.OS === 'web') return Promise.resolve();
  if (reconciliation) return reconciliation;
  reconciliation = reconcileCalendarEventsInner().finally(() => {
    reconciliation = null;
  });
  return reconciliation;
}
