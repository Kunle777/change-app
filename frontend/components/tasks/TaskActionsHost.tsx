import { useEffect, useState } from 'react';
import { Alert, Linking } from 'react-native';
import TaskActionSheet, { TaskActionKey } from './TaskActionSheet';
import RescheduleSheet from './RescheduleSheet';
import ConfirmDialog from '../ui/ConfirmDialog';
import { cancelTask, notNowTask, rescheduleTask } from '../../services/tasks';
import { scheduleFailureAlert, type ScheduleResult } from '../../services/notifications';
import type { Task } from '../../types/task';

function alertReminderFailure(reminder: ScheduleResult | null | undefined) {
  const failure = scheduleFailureAlert(reminder ?? null);
  if (!failure) return;
  Alert.alert(failure.title, failure.message, [
    ...(failure.showSettings ? [{ text: 'Open settings', onPress: () => Linking.openSettings() }] : []),
    { text: 'OK' },
  ]);
}

interface Props {
  task: Task | null;
  onClose: () => void;
  onChanged: () => void;
  onMarkDone: (task: Task) => void;
  navigation: any;
}

const MODAL_GAP_MS = 300;
const FRIENDLY_ERROR = "That didn't go through. Please try again in a moment.";

export default function TaskActionsHost({ task, onClose, onChanged, onMarkDone, navigation }: Props) {
  const [current, setCurrent] = useState<Task | null>(null);
  const [sheet, setSheet] = useState<'actions' | 'reschedule' | null>(null);
  const [confirmingCancel, setConfirmingCancel] = useState(false);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    if (task) {
      setCurrent(task);
      setSheet('actions');
    }
  }, [task]);

  function finish() {
    setSheet(null);
    onClose();
  }

  async function run(action: () => Promise<unknown>) {
    try {
      const outcome = await action() as { reminder?: ScheduleResult | null } | null | undefined;
      onChanged();
      if (outcome && typeof outcome === 'object' && 'reminder' in outcome) {
        alertReminderFailure(outcome.reminder);
      }
    } catch (error) {
      console.log('Task action failed:', error);
      Alert.alert('Something went wrong', FRIENDLY_ERROR);
    }
  }

  function handleSelect(key: TaskActionKey) {
    const selectedTask = current;
    if (!selectedTask) {
      finish();
      return;
    }
    setSheet(null);

    if (key === 'done') {
      onMarkDone(selectedTask);
      onClose();
      return;
    }

    if (key === 'reschedule') {
      setTimeout(() => setSheet('reschedule'), MODAL_GAP_MS);
      return;
    }

    setTimeout(() => {
      if (key === 'edit') {
        onClose();
        navigation.navigate('CreateTask', { taskId: selectedTask.id });
      } else if (key === 'not_now') {
        Alert.alert(
          'Not now',
          'When would you like to see this again?',
          [
            {
              text: 'Later today',
              onPress: () => {
                onClose();
                void run(() => notNowTask(selectedTask.id, 'later_today'));
              },
            },
            {
              text: 'Tomorrow morning',
              onPress: () => {
                onClose();
                void run(() => notNowTask(selectedTask.id, 'tomorrow'));
              },
            },
            { text: 'Never mind', style: 'cancel', onPress: onClose },
          ],
          { cancelable: true, onDismiss: onClose },
        );
      } else if (key === 'cancel') {
        setConfirmingCancel(true);
      }
    }, MODAL_GAP_MS);
  }

  async function confirmCancelTask() {
    const selectedTask = current;
    if (!selectedTask || cancelling) return;
    setCancelling(true);
    try {
      await run(() => cancelTask(selectedTask.id));
    } finally {
      setCancelling(false);
      setConfirmingCancel(false);
      onClose();
    }
  }

  function dismissCancelConfirm() {
    if (cancelling) return;
    setConfirmingCancel(false);
    onClose();
  }

  return (
    <>
      <TaskActionSheet visible={sheet === 'actions'} onDismiss={finish} onSelect={handleSelect} />
      <ConfirmDialog
        visible={confirmingCancel}
        title="Cancel this task?"
        message={
          current?.has_series
            ? 'Only this occurrence is cancelled. The repeat continues.'
            : 'It stays in your history.'
        }
        confirmLabel="Cancel task"
        cancelLabel="Keep it"
        destructive
        loading={cancelling}
        onConfirm={() => void confirmCancelTask()}
        onCancel={dismissCancelConfirm}
      />
      <RescheduleSheet
        visible={sheet === 'reschedule'}
        task={current}
        onClose={finish}
        onSave={async (dueDate, reminderTime) => {
          if (!current) return;
          const { reminder } = await rescheduleTask(current.id, dueDate, reminderTime);
          onChanged();
          alertReminderFailure(reminder);
        }}
      />
    </>
  );
}
