import { useCallback, useMemo, useState } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import { ActivityIndicator, FlatList, Text, TouchableOpacity, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import TaskRow from '../components/tasks/TaskRow';
import TaskActionsHost from '../components/tasks/TaskActionsHost';
import EmptyState from '../components/ui/EmptyState';
import TopRefreshBar from '../components/ui/TopRefreshBar';
import { createRefreshController, useRefreshActive } from '../utils/refreshController';
import { getOverdueTasks } from '../services/tasks';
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
    </View>
  );
}
