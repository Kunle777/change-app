import AppNavigator from "./navigation/AppNavigator";
import { DarkTheme, DefaultTheme, NavigationContainer, useNavigation } from "@react-navigation/native";
import { useAuthDeepLink } from "./hooks/useAuthDeepLink";
import { AppState, AppStateStatus, Platform } from 'react-native';
import { useState, useRef, useEffect } from 'react';
import { ThemeProvider, useTheme } from './contexts/ThemeContext';
import { useColors } from './theme/colors';
import { supabase } from './services/supabase';
import { clearDailyOutstandingReminder, clearTaskReminders, reconcileNotifications } from './services/notifications';
import { reconcileCalendarEvents } from './services/calendarSync';
import * as Notifications from 'expo-notifications';
import { recordTaskEvent } from './services/taskEvents';
import { recordDailyActivity } from './services/activity';
import { ensureProfile, resetProfileSync } from './services/users';
import { KeyboardProvider } from 'react-native-keyboard-controller';
import { StatusBar } from 'expo-status-bar';
import { installSecureRandom } from './utils/secureRandom';
import { installPreviewTransport } from './services/previewTransport';

// Verified randomness for PKCE before anything can initiate auth.
installSecureRandom();

// Web-only design preview: route backend calls to local fixtures when the
// preview flag is set. No-op everywhere else.
installPreviewTransport();


function DeepLinkHandler() {
  const navigation = useNavigation<any>();
  const { link, clear } = useAuthDeepLink();

  useEffect(() => {
    if (!link) return;
    // Wait a tick so the navigator has mounted if the app was just unlocked.
    const timer = setTimeout(() => {
      navigation.navigate('ResetPassword', { error: link.error });
      clear();
    }, 0);
    return () => clearTimeout(timer);
  }, [link]);

  return null;
}

function DailyReminderTapHandler() {
  const navigation = useNavigation<any>();

  useEffect(() => {
    if (Platform.OS === 'web') return;
    const subscription = Notifications.addNotificationResponseReceivedListener((response) => {
      if (response.notification.request.content.data?.type !== 'daily_outstanding') return;
      if (response.actionIdentifier === 'later') return;
      navigation.navigate('MainTabs', { screen: 'Home' });
    });
    return () => subscription.remove();
  }, [navigation]);

  return null;
}

function AppContent() {
  const appState = useRef<AppStateStatus>(AppState.currentState);
  const { resolvedTheme } = useTheme();
  const colors = useColors();

  useEffect(() => {
    if (Platform.OS === 'web') return;

    const handledResponseIds = new Set<string>();
    const recordOpenedReminder = (response: Notifications.NotificationResponse) => {
      const request = response.notification.request;
      const data = request.content.data;
      if (
        response.actionIdentifier !== Notifications.DEFAULT_ACTION_IDENTIFIER ||
        data?.type !== 'task_reminder' ||
        typeof data.taskId !== 'string' ||
        handledResponseIds.has(request.identifier)
      ) return;

      handledResponseIds.add(request.identifier);
      void recordTaskEvent(data.taskId, 'reminder_opened', undefined, request.identifier);
    };

    const subscription = Notifications.addNotificationResponseReceivedListener(recordOpenedReminder);
    void Notifications.getLastNotificationResponseAsync()
      .then(async (response) => {
        if (response) recordOpenedReminder(response);
        await Notifications.clearLastNotificationResponseAsync();
      })
      .catch((error) => console.warn('Could not read the last notification response', error));

    return () => subscription.remove();
  }, []);

  useEffect(() => {
    const reconcileIfAuthenticated = async () => {
      const { data, error } = await supabase.auth.getSession();
      if (!error && data.session) {
        void ensureProfile().catch((syncError) =>
          console.warn('Could not sync profile', syncError),
        );
      }
      if (Platform.OS !== 'web' && !error && data.session) {
        await reconcileNotifications();
        await reconcileCalendarEvents();
        void recordDailyActivity().catch((activityError) =>
          console.warn('Could not record daily activity', activityError),
        );
      }
    };

    void reconcileIfAuthenticated();
    const { data: authListener } = supabase.auth.onAuthStateChange((event, session) => {
      if (event === 'SIGNED_IN' && session) {
        // Supabase recommends deferring other auth calls until its callback returns.
        setTimeout(() => void reconcileIfAuthenticated(), 0);
      } else if (event === 'SIGNED_OUT') {
        resetProfileSync();
        if (Platform.OS !== 'web') {
          setTimeout(() => void clearTaskReminders(), 0);
          setTimeout(() => void clearDailyOutstandingReminder(), 0);
        }
      }
    });

    const subscription = AppState.addEventListener('change', (nextState) => {
      if (appState.current.match(/inactive|background/) && nextState === 'active') {
        void reconcileIfAuthenticated();
      }
      appState.current = nextState;
    });

    return () => {
      subscription.remove();
      authListener.subscription.unsubscribe();
    };
  }, []);

  const navigationTheme = resolvedTheme === 'dark' ? DarkTheme : DefaultTheme;
  const themedNavigation = {
    ...navigationTheme,
    dark: resolvedTheme === 'dark',
    colors: {
      ...navigationTheme.colors,
      primary: colors.primary,
      background: colors.background,
      card: colors.surface,
      text: colors.text,
      border: colors.border,
      notification: colors.accent,
    },
  };

  return (
    <NavigationContainer theme={themedNavigation}>
      <AppNavigator />
      <DeepLinkHandler />
      <DailyReminderTapHandler />
    </NavigationContainer>
  );
}

export default function App() {
  return (
    <KeyboardProvider>
      <ThemeProvider>
        <AppContent />
      </ThemeProvider>
    </KeyboardProvider>
  );
}
