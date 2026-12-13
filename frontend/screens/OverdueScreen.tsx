import { useCallback, useMemo, useState } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import { ActivityIndicator, Alert, FlatList, Text, TouchableOpacity, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import TaskRow from '../components/tasks/TaskRow';
import TaskActionsHost from '../components/tasks/TaskActionsHost';
import EmptyState from '../components/ui/EmptyState';
import TopRefreshBar from '../components/ui/TopRefreshBar';
import ConfirmDialog from '../components/ui/ConfirmDialog';
import { createRefreshController, useRefreshActive } from '../utils/refreshController';
import { shiftTimeOfDay } from '../utils/taskDates';
import { getOverdueTasks, rescheduleTask } from '../services/tasks';
import { useTaskCompletion } from '../hooks/useTaskCompletion';
import { useColors } from '../theme/colors';
import type { Task } from '../types/task';

export default function OverdueScreen({ navigation }: any) {
  const colors = useColors();
  const insets = useSafeAreaInsets();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [count, setCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [activeTask, setActiveTask] = useState<Task | null>(null);
  const [bulkRunning, setBulkRunning] = useState(false);
  const [confirmBulk, setConfirmBulk] = useState<'tomorrow' | 'complete' | null>(null);

  const refreshController = useMemo(() => createRefreshController(), []);
  const refreshing = useRefreshActive(refreshController);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await getOverdueTasks(100);
      setTasks(result.tasks);
      setCount(result.count);
      setFailed(false);
    } catch (error) {
      console.log('Overdue load failed:', error);
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  const reload = useCallback(() => {
    void refreshController.run(load);
  }, [load, refreshController]);

  useFocusEffect(useCallback(() => { reload(); }, [reload]));

  const completeOptimistically = useTaskCompletion([setTasks], reload);

  async function runBulk(kind: 'tomorrow' | 'complete') {
    if (bulkRunning) return;
    setBulkRunning(true);
    setConfirmBulk(null);
    try {
      // Act on every overdue task, not just the rendered page.
      const full = await getOverdueTasks(Math.max(count, tasks.length, 1));
      const targets = full.tasks;
      let failures = 0;
      if (kind === 'tomorrow') {
        const base = new Date();
        const tomorrow = new Date(base.getFullYear(), base.getMonth(), base.getDate() + 1);
        const endOfTomorrow = new Date(
          tomorrow.getFullYear(), tomorrow.getMonth(), tomorrow.getDate(), 23, 59, 59,
        );
        const results = await Promise.allSettled(
          targets.map((task) =>
            // Move the date, keep the time-of-day (timeless tasks stay
            // timeless): the move shifts, never invents or clears, times.
            rescheduleTask(
              task.id,
              endOfTomorrow,
              shiftTimeOfDay(tomorrow, task.reminder_time) ?? undefined,
              task.due_date_is_all_day ?? true,
            ),
          ),
        );
        failures = results.filter((result) => result.status === 'rejected').length;
      } else {
        const results = await Promise.allSettled(
          targets.map((task) => completeOptimistically(task)),
        );
        failures = results.filter((result) => result.status === 'rejected').length;
      }
      if (failures > 0) {
        Alert.alert(
          'Some tasks stayed put',
          `${failures} of ${targets.length} didn't update. Pull to retry.`,
        );
      }
    } catch (error) {
      console.log('Overdue bulk action failed:', error);
      Alert.alert("Couldn't update tasks", 'Check your connection and try again.');
    } finally {
      setBulkRunning(false);
      reload();
    }
  }

  const bulkButton = {
    flex: 1,
    minHeight: 44,
    borderRadius: 14,
    alignItems: 'center' as const,
    justifyContent: 'center' as const,
    paddingHorizontal: 12,
    backgroundColor: colors.primarySoft,
  };

  return (
    <View style={{ flex: 1, backgroundColor: colors.background }}>
      <TopRefreshBar active={refreshing && tasks.length > 0} />
      <View style={{ paddingHorizontal: 20, paddingTop: insets.top + 12, paddingBottom: 8 }}>
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          <TouchableOpacity
            onPress={() => navigation.goBack()}
            hitSlop={12}
            accessibilityRole="button"
            accessibilityLabel="Back"
            style={{ marginRight: 12 }}
          >
            <Ionicons name="arrow-back" size={24} color={colors.text} />
          </TouchableOpacity>
          <View style={{ flex: 1 }}>
            <Text style={{ color: colors.text, fontSize: 26, fontWeight: '800' }}>Overdue</Text>
            <Text style={{ color: colors.textMuted, fontSize: 13, marginTop: 2 }}>
              {loading ? 'Checking…' : count === 0 ? 'Nothing overdue' : `${count} overdue`}
            </Text>
          </View>
        </View>
      </View>

      {!loading && !failed && count > 0 && (
        <View style={{ flexDirection: 'row', paddingHorizontal: 20, paddingBottom: 8, gap: 8 }}>
          <TouchableOpacity
            onPress={() => setConfirmBulk('tomorrow')}
            disabled={bulkRunning}
            accessibilityRole="button"
            accessibilityLabel="Move all overdue tasks to tomorrow"
            style={{ ...bulkButton, opacity: bulkRunning ? 0.6 : 1 }}
          >
            <Text style={{ color: colors.primary, fontWeight: '600' }}>Move all to tomorrow</Text>
          </TouchableOpacity>
          <TouchableOpacity
            onPress={() => setConfirmBulk('complete')}
            disabled={bulkRunning}
            accessibilityRole="button"
            accessibilityLabel="Complete all overdue tasks"
            style={{ ...bulkButton, opacity: bulkRunning ? 0.6 : 1 }}
          >
            <Text style={{ color: colors.primary, fontWeight: '600' }}>Complete all</Text>
          </TouchableOpacity>
        </View>
      )}

      {loading && tasks.length === 0 ? (
        <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
          <ActivityIndicator size="large" color={colors.primary} />
        </View>
      ) : (
        <FlatList
          data={tasks}
          keyExtractor={(task) => task.id}
          contentContainerStyle={{ paddingBottom: 40 }}
          showsVerticalScrollIndicator={false}
          renderItem={({ item }) => (
            <View style={{ paddingHorizontal: 20 }}>
              <TaskRow
                task={item}
                onPress={() => navigation.navigate('TaskDetail', { taskId: item.id })}
                onToggleComplete={() => completeOptimistically(item)}
                onMore={() => setActiveTask(item)}
              />
            </View>
          )}
          ListEmptyComponent={
            failed ? (
              <EmptyState
                icon="cloud-offline-outline"
                title="Couldn't load overdue tasks"
                message="Check your connection and try again."
                actionLabel="Try again"
                onAction={reload}
              />
            ) : (
              <EmptyState
                icon="checkmark-circle-outline"
                title="All caught up"
                message="Nothing is overdue."
              />
            )
          }
        />
      )}

      <TaskActionsHost
        task={activeTask}
        onClose={() => setActiveTask(null)}
        onChanged={reload}
        onMarkDone={completeOptimistically}
        navigation={navigation}
      />

      <ConfirmDialog
        visible={confirmBulk !== null}
        title={confirmBulk === 'complete' ? `Complete all ${count} overdue tasks?` : 'Move all overdue to tomorrow?'}
        message={
          confirmBulk === 'complete'
            ? 'This marks every overdue task complete. Move the ones you still want instead.'
            : `${count} ${count === 1 ? 'task moves' : 'tasks move'} to tomorrow. Times of day stay the same.`
        }
        confirmLabel={confirmBulk === 'complete' ? 'Complete all' : 'Move all'}
        destructive={confirmBulk === 'complete'}
        loading={bulkRunning}
        onConfirm={() => {
          if (confirmBulk) void runBulk(confirmBulk);
        }}
        onCancel={() => {
          if (!bulkRunning) setConfirmBulk(null);
        }}
      />
    </View>
  );
}
