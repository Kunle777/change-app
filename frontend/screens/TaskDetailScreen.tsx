import { useState, useEffect } from 'react';
import { View, Text, TouchableOpacity, ScrollView, ActivityIndicator, Alert, TextInput } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import { Task } from '../types/task';
import RescheduleSheet from '../components/tasks/RescheduleSheet';
import { getTaskById, breakdownTask, stopTaskSeries, editTaskSeries, createTask, type SeriesEditScope } from '../services/tasks';
import { completeTask, notNowTask, rescheduleTask } from '../services/tasks';
import { useColors } from '../theme/colors';
import type { ThemeColors } from '../theme/colors';
import { isTaskOverdue } from '../utils/taskDates';
import Button from '../components/ui/Button';

type BreakdownStep = { title: string };

function priorityTint(priority: string, colors: ThemeColors): string {
  if (priority === 'high') return colors.danger;
  if (priority === 'medium') return colors.accent;
  return colors.success;
}

export default function TaskDetailScreen({ route, navigation }: any) {
  const { taskId } = route.params;
  const colors = useColors();

  const [task, setTask] = useState<Task | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [breakdownLoading, setBreakdownLoading] = useState(false);
  const [steps, setSteps] = useState<BreakdownStep[] | null>(null);
  const [addingSteps, setAddingSteps] = useState(false);
  const [showNotNowOptions, setShowNotNowOptions] = useState(false);
  const [rescheduleVisible, setRescheduleVisible] = useState(false);
  const [editingSeries, setEditingSeries] = useState(false);
  const [seriesTitle, setSeriesTitle] = useState('');
  const [seriesEditLoading, setSeriesEditLoading] = useState(false);

  useEffect(() => {
    loadTask();
  }, [taskId]);

  async function loadTask() {
    setLoading(true);
    try {
      const t = await getTaskById(taskId);
      setTask(t);
    } catch (err) {
      Alert.alert("Couldn't load task", 'Please try again.');
    } finally {
      setLoading(false);
    }
  }

  async function handleMarkDone() {
    setActionLoading('done');
    try {
      const updated = await completeTask(taskId);
      setTask(updated);
      navigation.goBack();
    } catch (err: any) {
      Alert.alert("Couldn't mark this task as done.", '', [
        { text: 'Try again', onPress: handleMarkDone },
        { text: 'Cancel', style: 'cancel' },
      ]);
    } finally {
      setActionLoading(null);
    }
  }

  async function handleNotNow(option: 'later_today' | 'tomorrow') {
    setActionLoading('not_now');
    try {
      const updated = await notNowTask(taskId, option);
      setTask(updated);
      setShowNotNowOptions(false);
      navigation.goBack();
    } catch (err) {
      Alert.alert("Couldn't postpone this task.", 'Please try again.');
    } finally {
      setActionLoading(null);
    }
  }

  function handleReschedule() {
    setRescheduleVisible(true);
  }

  async function handleSaveReschedule(dueDate: Date, reminderTime?: Date) {
    setActionLoading('reschedule');
    try {
      const updated = await rescheduleTask(taskId, dueDate, reminderTime);
      setTask(updated);
    } catch {
      Alert.alert("Couldn't reschedule this task.", 'Please try again.');
    } finally {
      setActionLoading(null);
    }
  }

  async function handleBreakdown() {
    setBreakdownLoading(true);
    try {
      const result = await breakdownTask(taskId);
      const list = Array.isArray(result) ? result : result.steps ?? [];
      setSteps(list.map((s: any) => ({ title: typeof s === 'string' ? s : s.title })));
    } catch (err: any) {
      // Breakdowns create nothing until steps are explicitly added, so
      // retrying is always safe; the task itself is untouched by failure.
      Alert.alert("Couldn't break this task down.", err?.message ?? 'Please try again.', [
        { text: 'Try again', onPress: handleBreakdown },
        { text: 'Cancel', style: 'cancel' },
      ]);
    } finally {
      setBreakdownLoading(false);
    }
  }

  async function handleAddSteps(firstOnly: boolean) {
    if (!steps?.length || !task || addingSteps) return;
    setAddingSteps(true);
    try {
      const targets = firstOnly ? steps.slice(0, 1) : steps;
      for (const step of targets) {
        await createTask({ title: step.title, priority: task.priority });
      }
      Alert.alert(
        'Steps added',
        firstOnly ? 'The first step is now its own task.' : 'Each step is now its own task.',
      );
    } catch {
      Alert.alert("Couldn't add steps", 'Please try again.');
    } finally {
      setAddingSteps(false);
    }
  }

  if (loading) {
    return (
      <SafeAreaView style={{ flex: 1, justifyContent: 'center', alignItems: 'center', backgroundColor: colors.background }}>
        <ActivityIndicator color={colors.primary} />
      </SafeAreaView>
    );
  }

  if (!task) {
    return (
      <SafeAreaView style={{ flex: 1, backgroundColor: colors.background }}>
        <View style={{ flex: 1, justifyContent: 'center', alignItems: 'center', paddingHorizontal: 32 }}>
          <Ionicons name="cloud-offline-outline" size={40} color={colors.textMuted} />
          <Text style={{ color: colors.text, fontWeight: '700', fontSize: 16, marginTop: 12 }}>
            Couldn&apos;t load this task
          </Text>
          <Text style={{ color: colors.textMuted, fontSize: 13, marginTop: 6, textAlign: 'center' }}>
            Check your connection and try again.
          </Text>
          <View style={{ marginTop: 16, minWidth: 180 }}>
            <Button label="Try again" onPress={() => void loadTask()} variant="secondary" size="sm" />
          </View>
          <TouchableOpacity
            onPress={() => navigation.goBack()}
            hitSlop={8}
            accessibilityRole="button"
            accessibilityLabel="Go back"
            style={{ marginTop: 12, paddingVertical: 8 }}
          >
            <Text style={{ color: colors.primary, fontWeight: '600' }}>Go back</Text>
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  const isOverdue = isTaskOverdue(task.due_date, task.status);

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.background }} edges={['top']}>
    <ScrollView style={{ flex: 1 }} contentContainerStyle={{ padding: 20, paddingBottom: 40 }}>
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
        <Text style={{ color: colors.text, fontSize: 17, fontWeight: '700' }}>Task</Text>
      </View>

      <Text style={{ fontSize: 22, fontWeight: '800', marginTop: 16, color: colors.text }}>{task.title}</Text>

      {task.category && (
        <View
          style={{
            alignSelf: 'flex-start',
            backgroundColor: `${colors.primary}20`,
            borderRadius: 12,
            paddingHorizontal: 10,
            paddingVertical: 4,
            marginTop: 8,
          }}
        >
          <Text style={{ fontSize: 12, color: colors.primary }}>{task.category}</Text>
        </View>
      )}

      <View style={{ marginTop: 12, flexDirection: 'row', flexWrap: 'wrap', gap: 8 }}>
        {task.priority && (
          <View
            style={{
              backgroundColor: `${priorityTint(task.priority, colors)}20`,
              borderRadius: 12,
              paddingHorizontal: 10,
              paddingVertical: 4,
            }}
          >
            <Text style={{ fontSize: 12, fontWeight: '600', color: priorityTint(task.priority, colors), textTransform: 'capitalize' }}>
              {task.priority} priority
            </Text>
          </View>
        )}
        {task.has_series && task.recurrence && (
          <View
            style={{
              backgroundColor: colors.primarySoft,
              borderRadius: 12,
              paddingHorizontal: 10,
              paddingVertical: 4,
            }}
          >
            <Text style={{ fontSize: 12, fontWeight: '600', color: colors.primary }}>
              Repeats {task.recurrence}
            </Text>
          </View>
        )}
      </View>

      <View style={{ marginTop: 12 }}>
        {task.due_date && (
          <View style={{ flexDirection: 'row', alignItems: 'center' }}>
            <Ionicons name="calendar-outline" size={15} color={colors.textMuted} style={{ marginRight: 6 }} />
            <Text style={{ color: colors.textMuted }}>
              Due {new Date(task.due_date).toLocaleDateString()}
            </Text>
          </View>
        )}
        {task.reminder_time && (
          <View style={{ flexDirection: 'row', alignItems: 'center', marginTop: 4 }}>
            <Ionicons name="alarm-outline" size={15} color={colors.textMuted} style={{ marginRight: 6 }} />
            <Text style={{ color: colors.textMuted }}>
              Reminder {new Date(task.reminder_time).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}
            </Text>
          </View>
        )}
        {isOverdue && <Text style={{ color: colors.danger, marginTop: 4, fontSize: 12 }}>Overdue</Text>}
      </View>

      {task.description && (
        <View style={{ marginTop: 20 }}>
          <Text style={{ fontWeight: '600', marginBottom: 4, color: colors.text }}>Description</Text>
          <Text style={{ color: colors.text }}>{task.description}</Text>
        </View>
      )}

      <View
        style={{
          marginTop: 20,
          backgroundColor: colors.lavenderSurface,
          borderWidth: 1,
          borderColor: colors.border,
          borderRadius: 16,
          padding: 16,
        }}
      >
        <TouchableOpacity
          onPress={handleBreakdown}
          disabled={breakdownLoading}
          accessibilityRole="button"
          style={{
            flexDirection: 'row',
            alignItems: 'center',
            opacity: breakdownLoading ? 0.6 : 1,
          }}
        >
          <View
            style={{
              width: 36,
              height: 36,
              borderRadius: 12,
              backgroundColor: colors.primarySoft,
              alignItems: 'center',
              justifyContent: 'center',
              marginRight: 12,
            }}
          >
            {breakdownLoading ? (
              <ActivityIndicator size="small" color={colors.primary} />
            ) : (
              <Ionicons name="sparkles-outline" size={19} color={colors.primary} />
            )}
          </View>
          <View style={{ flex: 1 }}>
            <Text style={{ fontWeight: '700', fontSize: 15, color: colors.text }}>
              {breakdownLoading ? 'Thinking…' : 'Make it easier'}
            </Text>
            <Text style={{ color: colors.textMuted, fontSize: 12, marginTop: 2 }}>
              Break this task into smaller steps if it feels overwhelming.
            </Text>
          </View>
        </TouchableOpacity>

        {steps && (
          <View style={{ marginTop: 12 }}>
            {steps.map((s, i) => (
              <Text key={i} style={{ marginBottom: 6, color: colors.text }}>
                ○ {s.title}
              </Text>
            ))}
            <View style={{ flexDirection: 'row', gap: 12, marginTop: 8 }}>
              <TouchableOpacity
                onPress={() => void handleAddSteps(false)}
                disabled={addingSteps}
                accessibilityRole="button"
                style={{ opacity: addingSteps ? 0.5 : 1 }}
              >
                <Text style={{ color: colors.primary, fontWeight: '600' }}>
                  {addingSteps ? 'Adding…' : 'Add all steps'}
                </Text>
              </TouchableOpacity>
              <TouchableOpacity
                onPress={() => void handleAddSteps(true)}
                disabled={addingSteps}
                accessibilityRole="button"
                style={{ opacity: addingSteps ? 0.5 : 1 }}
              >
                <Text style={{ color: colors.primary }}>Add first step</Text>
              </TouchableOpacity>
            </View>
          </View>
        )}
      </View>

      <View style={{ marginTop: 24, borderTopWidth: 1, borderTopColor: colors.border, paddingTop: 16 }}>
        <View style={{ marginBottom: 10 }}>
          <Button
            label="Mark as done"
            icon="checkmark"
            onPress={handleMarkDone}
            loading={actionLoading === 'done'}
          />
        </View>

        {!showNotNowOptions ? (
          <TouchableOpacity
            onPress={() => setShowNotNowOptions(true)}
            accessibilityRole="button"
            style={{
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'center',
              minHeight: 48,
              borderRadius: 12,
              borderWidth: 1,
              borderColor: colors.border,
              backgroundColor: colors.surface,
              marginBottom: 10,
            }}
          >
            <Ionicons name="time-outline" size={18} color={colors.primary} />
            <Text style={{ color: colors.primary, fontWeight: '600', marginLeft: 8 }}>Not now</Text>
          </TouchableOpacity>
        ) : (
          <View
            style={{
              marginBottom: 10,
              gap: 8,
              borderWidth: 1,
              borderColor: colors.border,
              backgroundColor: colors.surface,
              borderRadius: 12,
              padding: 12,
            }}
          >
            <Text style={{ color: colors.textMuted, fontSize: 12 }}>When should we try again?</Text>
            <TouchableOpacity
              onPress={() => handleNotNow('later_today')}
              disabled={actionLoading === 'not_now'}
              accessibilityRole="button"
              style={{ paddingVertical: 10, opacity: actionLoading === 'not_now' ? 0.5 : 1 }}
            >
              <Text style={{ color: colors.text, fontWeight: '600' }}>Later today</Text>
            </TouchableOpacity>
            <TouchableOpacity
              onPress={() => handleNotNow('tomorrow')}
              disabled={actionLoading === 'not_now'}
              accessibilityRole="button"
              style={{ paddingVertical: 10, opacity: actionLoading === 'not_now' ? 0.5 : 1 }}
            >
              <Text style={{ color: colors.text, fontWeight: '600' }}>Tomorrow</Text>
            </TouchableOpacity>
          </View>
        )}

        <TouchableOpacity
          onPress={handleReschedule}
          disabled={actionLoading === 'reschedule'}
          accessibilityRole="button"
          style={{
            flexDirection: 'row',
            alignItems: 'center',
            justifyContent: 'center',
            minHeight: 48,
            borderRadius: 12,
            borderWidth: 1,
            borderColor: colors.border,
            backgroundColor: colors.surface,
            opacity: actionLoading === 'reschedule' ? 0.6 : 1,
          }}
        >
          <Ionicons name="calendar-outline" size={18} color={colors.primary} />
          <Text style={{ color: colors.primary, fontWeight: '600', marginLeft: 8 }}>
            {actionLoading === 'reschedule' ? 'Rescheduling…' : 'Reschedule'}
          </Text>
        </TouchableOpacity>
        {task.has_series && (
          <View style={{ marginTop: 18, borderTopWidth: 1, borderTopColor: colors.border, paddingTop: 14 }}>
            {!editingSeries ? (
              <TouchableOpacity onPress={() => { setSeriesTitle(task.title); setEditingSeries(true); }}>
                <Text style={{ color: colors.primary, fontWeight: '600' }}>Edit recurring task</Text>
              </TouchableOpacity>
            ) : (
              <View>
                <Text style={{ color: colors.text, fontWeight: '600', marginBottom: 8 }}>Change title</Text>
                <TextInput
                  value={seriesTitle}
                  onChangeText={setSeriesTitle}
                  maxLength={300}
                  placeholder="Task title"
                  placeholderTextColor={colors.textMuted}
                  style={{ color: colors.text, borderColor: colors.border, borderWidth: 1, borderRadius: 8, padding: 10, marginBottom: 8 }}
                />
                <Text style={{ color: colors.textMuted, fontSize: 12, marginBottom: 8 }}>Apply this change to:</Text>
                {([
                  ['occurrence', 'Only this occurrence'],
                  ['this_and_future', 'This and future occurrences'],
                  ['entire_series', 'Entire series'],
                ] as [SeriesEditScope, string][]).map(([scope, label]) => (
                  <TouchableOpacity
                    key={scope}
                    disabled={seriesEditLoading || !seriesTitle.trim()}
                    onPress={async () => {
                      setSeriesEditLoading(true);
                      try {
                        const updated = await editTaskSeries(task.id, scope, {
                          title: seriesTitle.trim(), description: task.description, priority: task.priority,
                        });
                        setTask(updated);
                        setEditingSeries(false);
                      } catch {
                        Alert.alert("Couldn't update this recurring task", 'Please try again.');
                      } finally {
                        setSeriesEditLoading(false);
                      }
                    }}
                    style={{ paddingVertical: 12, minHeight: 44, justifyContent: 'center', opacity: seriesEditLoading || !seriesTitle.trim() ? 0.5 : 1 }}
                  >
                    <Text style={{ color: colors.primary }}>{label}</Text>
                  </TouchableOpacity>
                ))}
                <TouchableOpacity onPress={() => setEditingSeries(false)}>
                  <Text style={{ color: colors.textMuted, paddingVertical: 8 }}>Cancel</Text>
                </TouchableOpacity>
              </View>
            )}
            <TouchableOpacity
            style={{ marginTop: 14 }}
            onPress={() => Alert.alert(
              'Stop recurring task?',
              'Future occurrences will be cancelled. This occurrence and its history will remain.',
              [
                { text: 'Keep series', style: 'cancel' },
                {
                  text: 'Stop series',
                  style: 'destructive',
                  onPress: async () => {
                    try {
                      await stopTaskSeries(task.id);
                      navigation.goBack();
                    } catch {
                      Alert.alert("Couldn't stop the series", 'Please try again.');
                    }
                  },
                },
              ],
            )}
          >
            <Text style={{ color: colors.danger }}>Stop entire series</Text>
            </TouchableOpacity>
          </View>
        )}
      </View>
    </ScrollView>
    <RescheduleSheet
      visible={rescheduleVisible}
      task={task}
      onClose={() => setRescheduleVisible(false)}
      onSave={handleSaveReschedule}
    />
    </SafeAreaView>
  );
}
