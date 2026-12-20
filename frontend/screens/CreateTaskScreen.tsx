import { useState, useEffect, useRef } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  ScrollView,
  Alert,
  Linking,
  Modal,
  Switch,
  Platform,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { KeyboardAvoidingView } from 'react-native-keyboard-controller';
import DateTimePicker from '@react-native-community/datetimepicker';
import * as Crypto from 'expo-crypto';
import { Ionicons } from '@expo/vector-icons';
import { useColors } from '../theme/colors';
import Button from '../components/ui/Button';
import Field from '../components/ui/Field';
import { createTask, updateTask, getTaskById } from '../services/tasks';
import { scheduleFailureAlert } from '../services/notifications';
import {
  isTaskSyncedToCalendar,
  requestCalendarPermission,
  syncTaskToCalendar,
} from '../services/calendarSync';
import { TaskPrefill, TaskPriority, TaskRecurrence } from '../types/task';
import { getDefaultPriorityReminder } from '../services/preferences';
import { getMasterCalendarSync } from '../services/users';
import { buildRecurrenceRule, validateRecurrenceInput } from '../utils/recurrenceRule';
import VoiceCaptureButton from '../components/VoiceCaptureButton';

const PRIORITIES: TaskPriority[] = ['low', 'medium', 'high'];
const RECURRENCE_OPTIONS: { value: TaskRecurrence; label: string }[] = [
  { value: 'none', label: 'Does not repeat' },
  { value: 'daily', label: 'Every day' },
  { value: 'weekly', label: 'Every week' },
  { value: 'monthly', label: 'Every month' },
];

function parseDate(value?: string): Date | undefined {
  if (!value) return undefined;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date : undefined;
}

function parsePrefillReminder(dueDate?: string, time?: string): Date | undefined {
  if (!time) return undefined;
  const date = parseDate(dueDate);
  const timeOnly = time.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?$/);

  if (timeOnly) {
    const [, hours, minutes, seconds = '0'] = timeOnly;
    const combined = date ?? new Date();
    combined.setHours(Number(hours), Number(minutes), Number(seconds), 0);
    return combined;
  }

  return parseDate(time);
}

function combineReminderDate(dueDate: Date | undefined, reminderTime: Date): Date {
  if (!dueDate) return reminderTime;
  const combined = new Date(dueDate);
  combined.setHours(reminderTime.getHours(), reminderTime.getMinutes(), 0, 0);
  return combined;
}

function isTaskPriority(value?: string): value is TaskPriority {
  return value === 'low' || value === 'medium' || value === 'high';
}

export default function CreateTaskScreen({ route, navigation }: any) {
  const colors = useColors();
  const taskId: string | undefined = route.params?.taskId;
  const prefill: TaskPrefill | undefined = !taskId ? route.params?.prefill : undefined;
  const prefilledDate: Date | undefined = route.params?.prefilledDate
    ? new Date(route.params.prefilledDate)
    : undefined;
  const isEdit = !!taskId;

  const [title, setTitle] = useState(prefill?.title ?? '');
  const [description, setDescription] = useState('');
  const [priority, setPriority] = useState<TaskPriority>(
    isTaskPriority(prefill?.priority) ? prefill.priority : 'medium',
  );
  const [dueDate, setDueDate] = useState<Date | undefined>(
    prefill ? parseDate(prefill.due_date) : prefilledDate,
  );
  const [reminderTime, setReminderTime] = useState<Date | undefined>(
    prefill ? parsePrefillReminder(prefill.due_date, prefill.time) : undefined,
  );
  const [recurrence, setRecurrence] = useState<TaskRecurrence>('none');

  // New features: Priority Reminder & Calendar Sync
  const [priorityReminder, setPriorityReminder] = useState(false);
  const [calendarSync, setCalendarSync] = useState(false);

  const [showDatePicker, setShowDatePicker] = useState(false);
  const [showTimePicker, setShowTimePicker] = useState(false);
  const [showRecurrenceModal, setShowRecurrenceModal] = useState(false);
  const [saving, setSaving] = useState(false);
  // Button disables on re-render, but two taps in the same frame would both
  // fire: the ref is the actual duplicate-submission guard.
  const saveInFlight = useRef(false);
  // Server-side duplicate guard for creates: one key per unsaved form, so a
  // retry after a network failure replays the original row instead of
  // creating a twin. Reset only once the save fully succeeds.
  const createKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (isEdit) loadExistingTask();
    else getDefaultPriorityReminder().then(setPriorityReminder);
  }, [taskId]);

  async function loadExistingTask() {
    try {
      const task = await getTaskById(taskId!);
      setTitle(task.title);
      setDescription(task.description ?? '');
      setPriority(task.priority);
      setDueDate(task.due_date ? new Date(task.due_date) : undefined);
      setReminderTime(task.reminder_time ? new Date(task.reminder_time) : undefined);
      setRecurrence((task.recurrence as TaskRecurrence) ?? 'none');
      setPriorityReminder(task.priority_reminder ?? false);
      // The server flag is the source of truth; the local mapping is only a
      // fallback for tasks saved before the flag existed.
      setCalendarSync(task.calendar_sync ?? (await isTaskSyncedToCalendar(task.id)));
    } catch {
      Alert.alert("Couldn't load task", 'Please try again.');
    }
  }

  function onDateChange(_: any, selected?: Date) {
    setShowDatePicker(false);
    if (selected instanceof Date) setDueDate(selected);
  }

  function onTimeChange(_: any, selected?: Date) {
    setShowTimePicker(false);
    if (selected instanceof Date) setReminderTime(selected);
  }

  async function handleSave() {
    if (saveInFlight.current) return;
    if (!title.trim()) {
      Alert.alert('Title required', 'Give the task a title before saving.');
      return;
    }
    const recurrenceError = validateRecurrenceInput(recurrence, dueDate);
    if (recurrenceError) {
      Alert.alert('Due date required', recurrenceError);
      return;
    }
    // Engaged before the first await so a second tap mid-permission-prompt
    // cannot start a duplicate save.
    saveInFlight.current = true;
    let calendarSyncForSave = calendarSync;
    try {
      if (calendarSyncForSave && !(await requestCalendarPermission())) {
        calendarSyncForSave = false;
        setCalendarSync(false);
        Alert.alert(
          'Calendar access needed',
          'Allow calendar access to add and keep this task updated in your device calendar.',
        );
      }
    } catch (permissionError) {
      saveInFlight.current = false;
      throw permissionError;
    }

    setSaving(true);
    let taskWasSaved = false;
    try {
      const dueDateEndOfDay = dueDate
        ? new Date(
            dueDate.getFullYear(),
            dueDate.getMonth(),
            dueDate.getDate(),
            23,
            59,
            59,
            999,
          )
        : undefined;
      const reminderDateForSave = reminderTime
        ? combineReminderDate(dueDate, reminderTime)
        : undefined;
      const payload = {
        title: title.trim(),
        description: description.trim() || undefined,
        priority,
        due_date: dueDateEndOfDay?.toISOString(),
        due_date_is_all_day: Boolean(dueDateEndOfDay),
        reminder_time: reminderDateForSave?.toISOString(),
        recurrence: recurrence === 'none' ? undefined : recurrence,
        recurrence_rule:
          recurrence === 'none' || !dueDate
            ? undefined
            : buildRecurrenceRule({
                frequency: recurrence,
                dueDate,
                reminderTime: reminderDateForSave,
              }),
        priority_reminder: priorityReminder,
        calendar_sync: calendarSyncForSave,
      };

      let savedTask;
      let reminderResult;
      if (isEdit) {
        ({ task: savedTask, reminder: reminderResult } = await updateTask(taskId!, payload));
      } else {
        if (!createKeyRef.current) createKeyRef.current = Crypto.randomUUID();
        ({ task: savedTask, reminder: reminderResult } = await createTask(
          payload,
          createKeyRef.current,
        ));
      }
      taskWasSaved = true;

      const activeTaskId = taskId || savedTask?.id;

      if (activeTaskId) {
        // Unreadable (offline) behaves like ON here; reconcile enforces the
        // truth on the next pass.
        const master = await getMasterCalendarSync().catch(() => true);
        if (calendarSyncForSave && !master) {
          Alert.alert(
            'Task saved, calendar sync is off',
            'Turn on Calendar Sync in More to add this task to your calendar.',
          );
        } else {
          const calendarEventId = await syncTaskToCalendar(
            {
              ...savedTask,
              id: activeTaskId,
              calendar_sync: calendarSyncForSave,
            },
            { master },
          );
          if (calendarSyncForSave && !calendarEventId) {
            Alert.alert(
              'Task saved, not added to calendar',
              'Add a due date or reminder time to place this task on your device calendar.',
            );
          }
        }
      }

      const reminderAlert = scheduleFailureAlert(reminderResult);
      if (reminderAlert) {
        Alert.alert(reminderAlert.title, reminderAlert.message, [
          ...(reminderAlert.showSettings
            ? [{ text: 'Open settings', onPress: () => Linking.openSettings() }]
            : []),
          { text: 'OK' },
        ]);
      }

      createKeyRef.current = null;
      navigation.goBack();
    } catch (err: any) {
      Alert.alert(
        taskWasSaved ? 'Task saved, but calendar sync failed' : "Couldn't save task",
        err.message ?? 'Please try again.',
      );
    } finally {
      saveInFlight.current = false;
      setSaving(false);
    }
  }

  async function handleCalendarSyncChange(enabled: boolean) {
    if (!enabled) {
      setCalendarSync(false);
      return;
    }

    if (!(await requestCalendarPermission())) {
      setCalendarSync(false);
      Alert.alert(
        'Calendar access needed',
        'Allow calendar access to add and keep this task updated in your device calendar.',
      );
      return;
    }
    setCalendarSync(true);
  }

  const recurrenceLabel =
    RECURRENCE_OPTIONS.find((r) => r.value === recurrence)?.label ?? 'Does not repeat';

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.background }} edges={['top']}>
    <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
    <ScrollView
      style={{ flex: 1 }}
      contentContainerStyle={{ padding: 20, paddingBottom: 40 }}
      keyboardShouldPersistTaps="handled"
    >
      <TouchableOpacity
        onPress={() => navigation.goBack()}
        hitSlop={12}
        accessibilityRole="button"
        accessibilityLabel="Cancel"
      >
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          <Ionicons name="chevron-back" size={20} color={colors.primary} />
          <Text style={{ color: colors.primary, fontWeight: '600', fontSize: 15 }}>Cancel</Text>
        </View>
      </TouchableOpacity>

      <Text style={{ fontSize: 22, fontWeight: '800', marginTop: 16, marginBottom: 20, color: colors.text }}>
        {isEdit ? 'Edit Task' : 'Create Task'}
      </Text>

      {/* Task Title */}
      <View style={{ marginBottom: 16 }}>
        <Field
          label="Task title *"
          value={title}
          onChangeText={setTitle}
          placeholder="e.g. Finish portfolio website"
        />
      </View>
      <View style={{ alignSelf: 'flex-start', marginTop: -8, marginBottom: 16 }}>
        <VoiceCaptureButton onTranscript={setTitle} />
      </View>

      {/* Description */}
      <View style={{ marginBottom: 16 }}>
        <Field
          label="Description (optional)"
          value={description}
          onChangeText={setDescription}
          placeholder="Add more details..."
          multiline
          style={{ minHeight: 70, textAlignVertical: 'top' }}
        />
      </View>
      <View style={{ alignSelf: 'flex-start', marginTop: -8, marginBottom: 16 }}>
        <VoiceCaptureButton onTranscript={setDescription} />
      </View>

      {/* Priority Selector */}
      <Text style={{ fontSize: 12, color: colors.textMuted, marginBottom: 6 }}>Priority</Text>
      <View style={{ flexDirection: 'row', gap: 8, marginBottom: 16 }}>
        {PRIORITIES.map((p) => (
          <TouchableOpacity
            key={p}
            onPress={() => setPriority(p)}
            accessibilityRole="radio"
            accessibilityState={{ selected: priority === p }}
            style={{
              flex: 1,
              paddingVertical: 10,
              borderRadius: 10,
              borderWidth: 1,
              borderColor: priority === p ? colors.primary : colors.border,
              backgroundColor: priority === p ? colors.primarySoft : colors.surface,
              alignItems: 'center',
            }}
          >
            <Text style={{ textTransform: 'capitalize', color: colors.text }}>{p}</Text>
          </TouchableOpacity>
        ))}
      </View>

      {/* Due Date */}
      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
        <Text style={{ fontSize: 12, color: colors.textMuted }}>Due date (optional)</Text>
        {dueDate ? (
          <TouchableOpacity onPress={() => setDueDate(undefined)} hitSlop={8} accessibilityRole="button" accessibilityLabel="Clear due date">
            <Text style={{ fontSize: 12, color: colors.primary, fontWeight: '600' }}>Clear</Text>
          </TouchableOpacity>
        ) : null}
      </View>
      <TouchableOpacity
        onPress={() => setShowDatePicker(true)}
        accessibilityRole="button"
        style={{
          borderWidth: 1,
          borderColor: colors.border,
          backgroundColor: colors.surface,
          borderRadius: 10,
          padding: 12,
          marginBottom: 16,
        }}
      >
        <Text style={{ color: dueDate ? colors.text : colors.textMuted }}>
          {dueDate ? dueDate.toLocaleDateString() : 'Select date'}
        </Text>
      </TouchableOpacity>
      {showDatePicker && (
        <DateTimePicker value={dueDate ?? new Date()} mode="date" onChange={onDateChange} />
      )}

      {/* Reminder Time */}
      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
        <Text style={{ fontSize: 12, color: colors.textMuted }}>Reminder (optional)</Text>
        {reminderTime ? (
          <TouchableOpacity onPress={() => setReminderTime(undefined)} hitSlop={8} accessibilityRole="button" accessibilityLabel="Clear reminder">
            <Text style={{ fontSize: 12, color: colors.primary, fontWeight: '600' }}>Clear</Text>
          </TouchableOpacity>
        ) : null}
      </View>
      <TouchableOpacity
        onPress={() => setShowTimePicker(true)}
        accessibilityRole="button"
        style={{
          borderWidth: 1,
          borderColor: colors.border,
          backgroundColor: colors.surface,
          borderRadius: 10,
          padding: 12,
          marginBottom: 16,
        }}
      >
        <Text style={{ color: reminderTime ? colors.text : colors.textMuted }}>
          {reminderTime
            ? reminderTime.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
            : 'Select time'}
        </Text>
      </TouchableOpacity>
      {showTimePicker && (
        <DateTimePicker value={reminderTime ?? new Date()} mode="time" onChange={onTimeChange} />
      )}
      <Text style={{ fontSize: 12, color: colors.textMuted, marginBottom: 16 }}>
        Tasks without a scheduled time will appear under Unscheduled Tasks. You can still receive reminders for them.
      </Text>

      {/* Priority Reminder Toggle */}
      <View
        style={{
          flexDirection: 'row',
          alignItems: 'center',
          justifyContent: 'space-between',
          borderWidth: 1,
          borderColor: colors.border,
          backgroundColor: colors.surface,
          borderRadius: 10,
          padding: 12,
          marginBottom: 16,
        }}
      >
        <View style={{ flex: 1, paddingRight: 8 }}>
          <View style={{ flexDirection: 'row', alignItems: 'center' }}>
            <Ionicons name="notifications-outline" size={17} color={colors.text} style={{ marginRight: 6 }} />
            <Text style={{ fontSize: 14, fontWeight: '600', color: colors.text }}>
              Priority Reminder
            </Text>
          </View>
          <Text style={{ fontSize: 12, color: colors.textMuted, marginTop: 2 }}>
            More prominent channel with sound and its own vibration pattern. Does not override Do Not Disturb
          </Text>
        </View>
        <Switch
          value={priorityReminder}
          onValueChange={setPriorityReminder}
          trackColor={{ false: colors.border, true: colors.primary }}
          thumbColor="#FFFFFF"
        />
      </View>

      {/* Calendar Sync Toggle */}
      <View
        style={{
          flexDirection: 'row',
          alignItems: 'center',
          justifyContent: 'space-between',
          borderWidth: 1,
          borderColor: colors.border,
          backgroundColor: colors.surface,
          borderRadius: 10,
          padding: 12,
          marginBottom: 16,
        }}
      >
        <View style={{ flex: 1, paddingRight: 8 }}>
          <View style={{ flexDirection: 'row', alignItems: 'center' }}>
            <Ionicons name="calendar-outline" size={17} color={colors.text} style={{ marginRight: 6 }} />
            <Text style={{ fontSize: 14, fontWeight: '600', color: colors.text }}>
              Sync to Calendar
            </Text>
          </View>
          <Text style={{ fontSize: 12, color: colors.textMuted, marginTop: 2 }}>
            Automatically add this task to your device calendar
          </Text>
        </View>
        <Switch
          value={calendarSync}
          onValueChange={handleCalendarSyncChange}
          trackColor={{ false: colors.border, true: colors.primary }}
          thumbColor="#FFFFFF"
        />
      </View>

      {/* Recurrence Selection */}
      <Text style={{ fontSize: 12, color: colors.textMuted, marginBottom: 4 }}>Repeat (optional)</Text>
      <TouchableOpacity
        onPress={() => setShowRecurrenceModal(true)}
        accessibilityRole="button"
        style={{
          borderWidth: 1,
          borderColor: colors.border,
          backgroundColor: colors.surface,
          borderRadius: 10,
          padding: 12,
          marginBottom: 24,
        }}
      >
        <Text style={{ color: colors.text }}>{recurrenceLabel}</Text>
      </TouchableOpacity>

      {/* Recurrence Modal */}
      <Modal
        visible={showRecurrenceModal}
        transparent
        animationType="slide"
        onRequestClose={() => setShowRecurrenceModal(false)}
      >
        <TouchableOpacity
          style={{ flex: 1, backgroundColor: colors.overlay }}
          onPress={() => setShowRecurrenceModal(false)}
        >
          <View
            style={{
              marginTop: 'auto',
              backgroundColor: colors.surface,
              borderTopLeftRadius: 20,
              borderTopRightRadius: 20,
              paddingBottom: 24,
            }}
          >
            {RECURRENCE_OPTIONS.map((opt, index) => (
              <TouchableOpacity
                key={opt.value}
                onPress={() => {
                  setRecurrence(opt.value);
                  setShowRecurrenceModal(false);
                }}
                accessibilityRole="radio"
                accessibilityState={{ selected: opt.value === recurrence }}
                style={{ padding: 16, borderTopWidth: index === 0 ? 0 : 1, borderTopColor: colors.border }}
              >
                <Text style={{ fontWeight: opt.value === recurrence ? '700' : '400', color: colors.text }}>
                  {opt.label}
                </Text>
              </TouchableOpacity>
            ))}
          </View>
        </TouchableOpacity>
      </Modal>

      {/* Save Button */}
      <View style={{ marginBottom: 40 }}>
        <Button label="Save task" onPress={handleSave} loading={saving} />
      </View>
    </ScrollView>
    </KeyboardAvoidingView>
    </SafeAreaView>
  );
}
