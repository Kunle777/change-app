import { useCallback, useMemo, useState } from 'react';
import { useFocusEffect } from '@react-navigation/native';
import { Image, RefreshControl, ScrollView, TouchableOpacity, useWindowDimensions, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import ElvynMascot from '../components/ElvynMascot';
import AppText from '../components/ui/AppText';
import ProgressRing from '../components/home/progress_ring';
import TaskActionsHost from '../components/tasks/TaskActionsHost';
import TaskRow from '../components/tasks/TaskRow';
import TopRefreshBar from '../components/ui/TopRefreshBar';
import { createRefreshController, useRefreshActive } from '../utils/refreshController';
import { getMyProfile } from '../services/users';
import { getTodayCheckinStatus } from '../services/checkins';
import { getCalendarDates, getOverdueTasks, getTasksByDate, getUndatedTasks } from '../services/tasks';
import { useTaskCompletion } from '../hooks/useTaskCompletion';
import { localDateString } from '../utils/localDate';
import { excludeById, sortByPriorityThenTime, splitScheduledUnscheduled, splitTodayTasks } from '../utils/homeTasks';
import { getEveningPrompt, getMorningPrompt } from './ElvynContextPrompt';
import { useColors } from '../theme/colors';
import type { Task } from '../types/task';

const getTimeOfDay = (): 'morning' | 'evening' => (new Date().getHours() < 12 ? 'morning' : 'evening');

// Summary only on Home; the small fetch still dedupes midnight-boundary
// tasks out of the Today list. The full list lives on the Overdue screen.
const OVERDUE_SYNC_LIMIT = 5;

// Calendar strip: today plus the next six days.
const CALENDAR_STRIP_DAYS = 7;

function getGreeting() {
  const h = new Date().getHours();
  return h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening';
}

type CheckInStatus = { checkins_enabled: boolean; morning_done: boolean; evening_done: boolean };

function IconTile({
  name,
  color,
  bg,
  size,
}: {
  name: keyof typeof Ionicons.glyphMap;
  color: string;
  bg: string;
  size: number;
}) {
  return (
    <View style={{ width: size, height: size, borderRadius: 14, backgroundColor: bg, alignItems: 'center', justifyContent: 'center' }}>
      <Ionicons name={name} size={size * 0.5} color={color} />
    </View>
  );
}

function Pill({ label, bg, color, scale }: { label: string; bg: string; color: string; scale: number }) {
  return (
    <View style={{ backgroundColor: bg, borderRadius: 999, paddingHorizontal: 10 * scale, paddingVertical: 5 * scale }}>
      <AppText variant="body" style={{ color, fontWeight: '600' }}>{label}</AppText>
    </View>
  );
}

export default function HomeScreen({ navigation }: any) {
  const colors = useColors();
  const insets = useSafeAreaInsets();
  const { width, fontScale } = useWindowDimensions();
  const scale = Math.min(1.1, Math.max(0.9, width / 390));
  const gutter = 20 * scale;
  const tileSize = 44 * scale;
  const mascotSize = Math.min(120, Math.max(84, width * 0.28));
  const stackedHero = width < 360 || fontScale > 1.3;
  const heroMascotSize = stackedHero ? Math.min(mascotSize, Math.max(84, width * 0.24)) : mascotSize;

  const [firstName, setFirstName] = useState('');
  const [tasks, setTasks] = useState<Task[]>([]);
  const [todayLoaded, setTodayLoaded] = useState(false);
  const [overdueTasks, setOverdueTasks] = useState<Task[]>([]);
  const [overdueCount, setOverdueCount] = useState(0);
  const [overdueLoaded, setOverdueLoaded] = useState(false);
  const [overdueError, setOverdueError] = useState(false);
  const [undatedTasks, setUndatedTasks] = useState<Task[]>([]);
  const [undatedLoaded, setUndatedLoaded] = useState(false);
  const [undatedTasksError, setUndatedTasksError] = useState(false);
  const [checkInStatus, setCheckInStatus] = useState<CheckInStatus | null>(null);
  const [dotDates, setDotDates] = useState<string[]>([]);
  const refresh = useMemo(() => createRefreshController(), []);
  const refreshing = useRefreshActive(refresh);
  const [loadFailed, setLoadFailed] = useState(false);
  const [activeTask, setActiveTask] = useState<Task | null>(null);

  const timeOfDay = getTimeOfDay();
  const heroPrompt = timeOfDay === 'morning' ? getMorningPrompt() : getEveningPrompt();
  const alreadyCheckedIn = timeOfDay === 'morning' ? checkInStatus?.morning_done : checkInStatus?.evening_done;

  const loadAll = useCallback(async () => {
    try {
      const [profile, todayTasks, status] = await Promise.all([
        getMyProfile(),
        getTasksByDate(localDateString(new Date()), 'all'),
        getTodayCheckinStatus(),
      ]);
      setFirstName(profile.first_name ?? '');
      setTasks((todayTasks ?? []).filter((t: Task) => t.status !== 'cancelled'));
      setTodayLoaded(true);
      setCheckInStatus(status);
      setUndatedTasksError(false);
      setLoadFailed(false);
      // Secondary sections load independently: one failure must not blank Home.
      void getOverdueTasks(OVERDUE_SYNC_LIMIT)
        .then((result) => {
          setOverdueTasks(result.tasks);
          setOverdueCount(result.count);
          setOverdueError(false);
        })
        .catch((error) => {
          console.log('Home overdue load failed:', error);
          setOverdueError(true);
        })
        .finally(() => setOverdueLoaded(true));
      void getUndatedTasks()
        .then((result) => {
          setUndatedTasks(result);
          setUndatedTasksError(false);
        })
        .catch(() => setUndatedTasksError(true))
        .finally(() => setUndatedLoaded(true));
      const now = new Date();
      void getCalendarDates(now.getFullYear(), now.getMonth() + 1)
        .then(setDotDates)
        .catch((error) => {
          console.log('Home calendar dots load failed:', error);
        });
    } catch (error) {
      console.log('Home load failed:', error);
      setLoadFailed(true);
    }
  }, []);

  useFocusEffect(useCallback(() => { void refresh.run(loadAll); }, [loadAll, refresh]));

  const reload = useCallback(() => {
    void refresh.run(loadAll);
  }, [loadAll, refresh]);
  const completeOptimistically = useTaskCompletion([setTasks, setUndatedTasks, setOverdueTasks], reload);

  function handleRefresh() {
    void refresh.run(loadAll);
  }

  const total = tasks.length;
  const done = tasks.filter((t) => t.status === 'completed').length;
  const remaining = total - done;
  const percent = total > 0 ? Math.round((done / total) * 100) : 0;

  // Overdue wins ties: a task shown there never repeats under Today.
  const { active: activeToday, completed: completedToday } = splitTodayTasks(
    excludeById(tasks, overdueTasks),
  );
  const { scheduled: scheduledToday, unscheduled: timelessToday } =
    splitScheduledUnscheduled(activeToday);
  const orderedScheduled = sortByPriorityThenTime(scheduledToday);
  // Unscheduled stays prominent: timeless tasks due today plus dateless ones.
  const unscheduledList = sortByPriorityThenTime(
    excludeById([...timelessToday, ...undatedTasks], overdueTasks),
  );
  // Never show an empty scheduled section as "no plans" when unscheduled
  // tasks exist; the calm empty state only shows when both are empty.
  const hideScheduled =
    todayLoaded &&
    orderedScheduled.length === 0 &&
    completedToday.length === 0 &&
    unscheduledList.length > 0;

  const stripDays = useMemo(() => {
    const days: { key: string; weekday: string; day: number; hasPlans: boolean; isToday: boolean }[] = [];
    const base = new Date();
    const dots = new Set(dotDates);
    for (let offset = 0; offset < CALENDAR_STRIP_DAYS; offset++) {
      const date = new Date(base.getFullYear(), base.getMonth(), base.getDate() + offset);
      const key = localDateString(date);
      days.push({
        key,
        weekday: date.toLocaleDateString(undefined, { weekday: 'narrow' }),
        day: date.getDate(),
        hasPlans: dots.has(key),
        isToday: offset === 0,
      });
    }
    return days;
  }, [dotDates]);
  const upcomingPlannedDays = stripDays.filter((day) => !day.isToday && day.hasPlans).length;

  // Calmer cards: depth from a soft shadow instead of a hard border.
  const card = {
    backgroundColor: colors.surface,
    marginHorizontal: gutter,
    marginBottom: 12 * scale,
    borderRadius: 20 * scale,
    padding: 16 * scale,
    elevation: 2,
    shadowColor: colors.text,
    shadowOpacity: 0.06,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 2 },
  } as const;

  const scheduledRemaining = orderedScheduled.length;

  const createTaskButton = (
    <TouchableOpacity
      onPress={() => navigation.navigate('CreateTask')}
      accessibilityRole="button"
      accessibilityLabel="Create task"
      style={{
        minHeight: 44,
        backgroundColor: colors.primary,
        borderRadius: 14,
        paddingHorizontal: 15 * scale,
        paddingVertical: 12 * scale,
        alignItems: 'center',
        justifyContent: 'center',
        marginTop: 12 * scale,
      }}
    >
      <AppText variant="body" style={{ color: colors.background, fontWeight: '600' }}>+ Create task</AppText>
    </TouchableOpacity>
  );

  const handlers = (item: Task) => ({
    onPress: () => navigation.navigate('TaskDetail', { taskId: item.id }),
    onToggleComplete: () => completeOptimistically(item),
    onMore: () => setActiveTask(item),
  });

  return (
    <View style={{ flex: 1, backgroundColor: colors.background }}>
      <TopRefreshBar active={refreshing} />
      <ScrollView
        contentContainerStyle={{ paddingBottom: 24 * scale }}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={handleRefresh} tintColor={colors.primary} />}
      >
        {/* Hero */}
        <View
          style={{
            width: '100%',
            overflow: 'hidden',
            backgroundColor: colors.heroBg,
            paddingTop: insets.top + 12 * scale,
            paddingHorizontal: gutter,
            paddingBottom: 42 * scale,
            borderBottomLeftRadius: 28,
            borderBottomRightRadius: 28,
          }}
        >
          <View style={{ flexDirection: 'row', alignItems: 'center', marginTop: 10 * scale }}>
            <Image
              source={require('../assets/branding/04_mark_only_monochrome_dark.png')}
              resizeMode="contain"
              accessibilityLabel="Elvyn"
              style={{ width: 48 * scale, height: 48 * scale, marginRight: 12 * scale }}
            />
            <View style={{ flex: 1, minWidth: 0 }}>
              {firstName.trim() ? (
                <>
                  <AppText variant="greeting" style={{ color: '#C7C4E6' }}>
                    {getGreeting()},
                  </AppText>
                  <AppText
                    variant="display"
                    accessibilityRole="header"
                    numberOfLines={1}
                    ellipsizeMode="tail"
                    style={{ color: '#fff', marginTop: 1 * scale }}
                  >
                    {firstName.trim()}
                  </AppText>
                </>
              ) : (
                <AppText variant="display" accessibilityRole="header" style={{ color: '#fff' }}>
                  {getGreeting()}
                </AppText>
              )}
            </View>
            {checkInStatus?.checkins_enabled && (
              <TouchableOpacity
                onPress={() => navigation.navigate('CheckIn', { type: timeOfDay })}
                accessibilityRole="button"
                accessibilityLabel={alreadyCheckedIn ? 'Check-in done, open check-in' : 'Open check-in'}
                style={{
                  flexDirection: 'row',
                  alignItems: 'center',
                  backgroundColor: 'rgba(255,255,255,0.12)',
                  borderRadius: 999,
                  paddingHorizontal: 12 * scale,
                  paddingVertical: 8 * scale,
                  marginLeft: 8 * scale,
                  flexShrink: 0,
                }}
              >
                <AppText variant="body" style={{ color: '#fff', fontWeight: '600' }}>
                  {timeOfDay === 'morning' ? '☀️ Check-in' : '🌙 Check-in'}
                </AppText>
                {alreadyCheckedIn && (
                  <Ionicons name="checkmark-circle" size={18 * scale} color="#fff" style={{ marginLeft: 4 * scale }} />
                )}
              </TouchableOpacity>
            )}
          </View>

          <View
            style={{
              flexDirection: stackedHero ? 'column' : 'row',
              alignItems: stackedHero ? 'stretch' : 'flex-end',
              marginTop: 18 * scale,
            }}
          >
            <View
              style={{
                flex: 1,
                minWidth: 0,
                marginRight: stackedHero ? 0 : 10 * scale,
                backgroundColor: 'rgba(255,255,255,0.07)',
                borderWidth: 1,
                borderColor: 'rgba(255,255,255,0.14)',
                borderRadius: 16 * scale,
                padding: 12 * scale,
              }}
            >
              <AppText variant="body" style={{ color: '#EDEBFF' }}>
                {heroPrompt}
              </AppText>
              <AppText variant="body" style={{ color: '#9C98C9', marginTop: 8 * scale }}>
                — ELVYN
              </AppText>
            </View>
            <View
              style={{
                alignItems: stackedHero ? 'flex-end' : 'center',
                justifyContent: 'center',
                marginTop: stackedHero ? 8 * scale : 0,
                marginBottom: stackedHero ? -4 * scale : -2 * scale,
              }}
            >
              <ElvynMascot variant="supportive" size={heroMascotSize} />
            </View>
          </View>
        </View>

        {/* Load failure */}
        {loadFailed && (
          <View
            style={{
              ...card,
              marginTop: -24 * scale,
              backgroundColor: colors.lavenderSurface,
              borderWidth: 1,
              borderColor: colors.danger,
              flexDirection: 'row',
              alignItems: 'center',
            }}
          >
            <View style={{ flex: 1, minWidth: 0 }}>
              <AppText variant="title" style={{ color: colors.text }}>Couldn&apos;t load Home</AppText>
              <AppText variant="body" style={{ color: colors.textMuted, marginTop: 2 * scale }}>
                Check your connection and try again.
              </AppText>
            </View>
            <TouchableOpacity
              onPress={() => void refresh.run(loadAll)}
              accessibilityRole="button"
              accessibilityLabel="Retry loading Home"
              style={{
                backgroundColor: colors.primary,
                borderRadius: 12,
                paddingHorizontal: 16 * scale,
                paddingVertical: 10 * scale,
                marginLeft: 12 * scale,
              }}
            >
              <AppText variant="body" style={{ color: '#fff', fontWeight: '700' }}>Retry</AppText>
            </TouchableOpacity>
          </View>
        )}

        {/* Progress */}
        <View
          style={{
            ...card,
            marginTop: loadFailed ? 0 : -24 * scale,
            flexDirection: 'row',
            alignItems: 'center',
            elevation: 4,
            shadowColor: colors.text,
            shadowOpacity: 0.08,
            shadowRadius: 10,
            shadowOffset: { width: 0, height: 3 },
          }}
        >
          {total > 0 ? (
            <>
              <ProgressRing
                percent={percent}
                size={76 * scale}
                color={colors.primary}
                track={colors.primarySoft}
                textColor={colors.text}
              />
              <View style={{ flex: 1, minWidth: 0, marginLeft: 12 * scale }}>
                <AppText variant="title" style={{ color: colors.text }}>Today's Progress</AppText>
                <AppText variant="body" style={{ color: colors.textMuted, marginTop: 2 * scale }}>
                  {done} of {total} tasks completed
                </AppText>
              </View>
              {remaining > 0 && (
                <Pill label={`${remaining} remaining`} bg={colors.primarySoft} color={colors.primary} scale={scale} />
              )}
            </>
          ) : (
            <View>
              <AppText variant="title" style={{ color: colors.text }}>Today's Progress</AppText>
              <AppText variant="body" style={{ color: colors.textMuted, marginTop: 2 * scale }}>
                No tasks today. A clear day is okay.
              </AppText>
            </View>
          )}
        </View>

        {/* Today's Tasks (scheduled) */}
        {!hideScheduled && (
          <View style={card}>
            <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 6 }}>
              <IconTile name="list-outline" color={colors.primary} bg={colors.primarySoft} size={tileSize} />
              <AppText variant="title" style={{ color: colors.text, flex: 1, minWidth: 0, marginLeft: 12 * scale }}>
                Today&apos;s Tasks
              </AppText>
              {scheduledRemaining > 0 && (
                <Pill label={`${scheduledRemaining} left`} bg={colors.primarySoft} color={colors.primary} scale={scale} />
              )}
            </View>

            {!todayLoaded ? (
              <AppText variant="body" style={{ color: colors.textMuted, paddingVertical: 12 * scale }}>
                Loading today&apos;s tasks…
              </AppText>
            ) : orderedScheduled.length === 0 && completedToday.length === 0 ? (
              <AppText variant="body" style={{ color: colors.textMuted, paddingVertical: 12 * scale }}>
                No tasks today.
              </AppText>
            ) : (
              <>
                {orderedScheduled.length === 0 ? (
                  <AppText variant="body" style={{ color: colors.textMuted, paddingVertical: 12 * scale }}>
                    Everything done. Enjoy the clear slate.
                  </AppText>
                ) : (
                  orderedScheduled.map((item) => (
                    <TaskRow key={item.id} task={item} textVariant="body" {...handlers(item)} />
                  ))
                )}
                {completedToday.length > 0 && (
                  <View style={{ marginTop: 10 * scale }}>
                    <AppText
                      variant="body"
                      style={{ color: colors.textMuted, fontWeight: '700', marginBottom: 2 * scale }}
                    >
                      Completed ({completedToday.length})
                    </AppText>
                    {completedToday.map((item) => (
                      <TaskRow key={item.id} task={item} textVariant="body" {...handlers(item)} />
                    ))}
                  </View>
                )}
              </>
            )}

            {createTaskButton}
          </View>
        )}

        {/* Unscheduled Tasks (prominent: timeless plus dateless). Hidden
            entirely when empty — except on load error, where the retry must
            stay reachable. */}
        {(undatedTasksError || unscheduledList.length > 0) && (
        <View style={card}>
          <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 6 }}>
            <IconTile name="time-outline" color={colors.accent} bg={colors.warmSurface} size={tileSize} />
            <AppText variant="title" style={{ color: colors.text, flex: 1, minWidth: 0, marginLeft: 12 * scale }}>
              Unscheduled Tasks
            </AppText>
            {unscheduledList.length > 0 && (
              <Pill label={`${unscheduledList.length}`} bg={colors.warmSurface} color={colors.accent} scale={scale} />
            )}
          </View>
          <AppText variant="body" style={{ color: colors.textMuted, marginBottom: 6 * scale }}>
            No fixed time — still important.
          </AppText>

          {!todayLoaded || !undatedLoaded ? (
            <AppText variant="body" style={{ color: colors.textMuted, paddingVertical: 12 * scale }}>
              Loading unscheduled tasks…
            </AppText>
          ) : undatedTasksError ? (
            <>
              <AppText variant="body" style={{ color: colors.danger, paddingVertical: 12 * scale }}>
                Couldn&apos;t load unscheduled tasks.
              </AppText>
              <TouchableOpacity
                onPress={() => refresh.run(loadAll)}
                accessibilityRole="button"
                accessibilityLabel="Retry unscheduled tasks"
                style={{ alignSelf: 'flex-start', marginBottom: 8 * scale }}
              >
                <AppText variant="body" style={{ color: colors.primary, fontWeight: '600' }}>Retry</AppText>
              </TouchableOpacity>
            </>
          ) : (
            unscheduledList.map((item) => (
              <TaskRow
                key={item.id}
                task={item}
                textVariant="body"
                actionLabel="Schedule"
                onAction={() => navigation.navigate('CreateTask', { taskId: item.id })}
                {...handlers(item)}
              />
            ))
          )}

          {hideScheduled && createTaskButton}
        </View>
        )}

        {/* Overdue summary (compact; the full list lives on its own screen) */}
        {(overdueCount > 0 || overdueError) && overdueLoaded && (
          <View style={card}>
            <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 6 }}>
              <IconTile name="alert-circle-outline" color={colors.danger} bg={colors.primarySoft} size={tileSize} />
              <AppText variant="title" style={{ color: colors.text, flex: 1, minWidth: 0, marginLeft: 12 * scale }}>
                Overdue
              </AppText>
              {overdueCount > 0 && (
                <Pill label={`${overdueCount}`} bg={colors.primarySoft} color={colors.danger} scale={scale} />
              )}
            </View>

            {overdueError ? (
              <TouchableOpacity
                onPress={() => void refresh.run(loadAll)}
                accessibilityRole="button"
                accessibilityLabel="Retry loading overdue tasks"
                style={{ paddingVertical: 8 * scale }}
              >
                <AppText variant="body" style={{ color: colors.textMuted }}>
                  Couldn&apos;t load overdue tasks. Tap to retry.
                </AppText>
              </TouchableOpacity>
            ) : (
              <>
                <AppText variant="body" style={{ color: colors.textMuted, paddingVertical: 6 * scale }}>
                  {overdueCount === 1
                    ? "1 task slipped by. No pressure — review it when you're ready."
                    : `${overdueCount} tasks slipped by. No pressure — review them when you're ready.`}
                </AppText>
                <TouchableOpacity
                  onPress={() => navigation.navigate('Overdue')}
                  accessibilityRole="button"
                  accessibilityLabel="Review overdue tasks"
                  style={{ minHeight: 44, justifyContent: 'center', marginTop: 4 * scale }}
                >
                  <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'flex-end' }}>
                    <AppText variant="body" style={{ color: colors.primary, fontWeight: '600' }}>
                      Review Overdue Tasks
                    </AppText>
                    <Ionicons name="arrow-forward" size={16} color={colors.primary} style={{ marginLeft: 4 * scale }} />
                  </View>
                </TouchableOpacity>
              </>
            )}
          </View>
        )}

        {/* Brain Dump */}
        <TouchableOpacity
          onPress={() => navigation.navigate('BrainDump')}
          accessibilityRole="button"
          accessibilityLabel="Open Brain Dump"
          style={{ ...card, backgroundColor: colors.lavenderSurface, flexDirection: 'row', alignItems: 'center' }}
        >
          <IconTile name="bulb-outline" color={colors.primary} bg={colors.primarySoft} size={tileSize} />
          <View style={{ flex: 1, minWidth: 0, flexShrink: 1, marginLeft: 12 * scale, marginRight: 6 * scale }}>
            <AppText variant="title" style={{ color: colors.text }}>Brain Dump</AppText>
            <AppText variant="body" style={{ color: colors.text, marginTop: 2 * scale }}>
              What's on your mind?
            </AppText>
            <AppText variant="body" style={{ color: colors.textMuted, marginTop: 2 * scale }}>
              Capture ideas, tasks, or anything. Elvyn will help you turn it into action.
            </AppText>
          </View>
          <View
            style={{
              width: 44,
              height: 44,
              flexShrink: 0,
              alignItems: 'center',
              justifyContent: 'center',
              backgroundColor: colors.primarySoft,
              borderRadius: 999,
              marginLeft: 4 * scale,
            }}
          >
            <Ionicons name="mic-outline" size={20} color={colors.primary} />
          </View>
        </TouchableOpacity>

        {/* Calendar preview (single entry point; not a bottom-nav destination) */}
        <TouchableOpacity
          onPress={() => navigation.navigate('Calendar')}
          accessibilityRole="button"
          accessibilityLabel="Open Calendar"
          style={{ ...card, paddingVertical: 12 * scale }}
        >
          <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 10 * scale }}>
            <IconTile name="calendar-outline" color={colors.primary} bg={colors.primarySoft} size={tileSize} />
            <AppText variant="title" style={{ color: colors.text, flex: 1, minWidth: 0, marginLeft: 12 * scale }}>
              Calendar
            </AppText>
            <View style={{ flexDirection: 'row', alignItems: 'center', flexShrink: 0 }}>
              <AppText variant="body" style={{ color: colors.primary, fontWeight: '600' }}>
                View calendar
              </AppText>
              <Ionicons name="arrow-forward" size={16} color={colors.primary} style={{ marginLeft: 4 * scale }} />
            </View>
          </View>
          <View style={{ flexDirection: 'row' }}>
            {stripDays.map((day) => (
              <View key={day.key} style={{ flex: 1, alignItems: 'center' }}>
                <AppText variant="body" style={{ color: colors.textMuted, fontSize: 11 * scale }}>{day.weekday}</AppText>
                <View
                  style={{
                    width: 32 * scale,
                    height: 32 * scale,
                    borderRadius: 16 * scale,
                    marginTop: 2 * scale,
                    alignItems: 'center',
                    justifyContent: 'center',
                    backgroundColor: day.isToday ? colors.primary : 'transparent',
                  }}
                >
                  <AppText
                    variant="body"
                    style={{ color: day.isToday ? colors.background : colors.text, fontWeight: day.isToday ? '700' : '500' }}
                  >
                    {day.day}
                  </AppText>
                </View>
                <View
                  style={{
                    width: 5 * scale,
                    height: 5 * scale,
                    borderRadius: 3 * scale,
                    marginTop: 3 * scale,
                    backgroundColor: day.hasPlans ? colors.primary : 'transparent',
                  }}
                />
              </View>
            ))}
          </View>
          <AppText variant="body" style={{ color: colors.textMuted, marginTop: 8 * scale }}>
            {upcomingPlannedDays === 0
              ? 'A clear week ahead.'
              : `${upcomingPlannedDays} upcoming ${upcomingPlannedDays === 1 ? 'day' : 'days'} with plans.`}
          </AppText>
        </TouchableOpacity>
      </ScrollView>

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