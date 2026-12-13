import React, { useEffect, useState } from 'react';
import { ActivityIndicator, View } from 'react-native';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { useNavigation } from '@react-navigation/native';
import { supabase } from '../services/supabase';
import type { TaskPrefill } from '../types/task';
import { hasPendingRecoveryLink } from '../hooks/useAuthDeepLink';
import { isNetworkAuthError } from '../utils/authErrors';
import {
  resolveInitialAuthState,
  shouldClearSession,
  shouldResetToLogin,
} from '../utils/authGate';
import AuthLogo from '../components/auth/AuthLogo';
import LoginScreen from '../screens/LoginScreen';
import RegisterScreen from '../screens/RegisterScreen';
import HomeScreen from '../screens/HomeScreen';
import CheckInScreen from '../screens/CheckInScreen';
import AIScreen from '../screens/AIScreen';
import BrainDumpScreen from '../screens/BrainDumpScreen';
import ProfileScreen from '../screens/ProfileScreen';
import NotificationSettingsScreen from '../screens/NotificationSettingsScreen';
import VoiceSettingsScreen from '../screens/VoiceSettingsScreen';
import CheckInSettingsScreen from '../screens/CheckInSettingsScreen';
import SecurityPrivacyScreen from '../screens/SecurityPrivacyScreen';
import HelpSupportScreen from '../screens/HelpSupportScreen';
import AboutScreen from '../screens/AboutScreen';
import MoreScreen from '../screens/MoreScreen';
import AppearanceScreen from '../screens/AppearanceScreen';
import ForgotPasswordScreen from '../screens/ForgotPasswordScreen';
import ResetPasswordScreen from '../screens/ResetPasswordScreen';
import ChangePasswordScreen from '../screens/ChangePasswordScreen';
import TaskDetailScreen from '../screens/TaskDetailScreen';
import CalendarScreen from '../screens/CalenderScreen';
import OverdueScreen from '../screens/OverdueScreen';
import CreateTaskScreen from '../screens/CreateTaskScreen';
import WinLogScreen from '../screens/WinLogScreen';
import { Ionicons } from '@expo/vector-icons';
import CountryConfirmScreen from '../screens/CountryConfirmScreen';
import DeleteAccountScreen from '../screens/DeleteAccountScreen';
import { isDesignPreview } from '../utils/designPreview';
import { useColors } from '../theme/colors';

export type RootStackParamList = {
  Login: undefined;
  Register: undefined;
  ForgotPassword: undefined;
  ResetPassword: { error?: string } | undefined;
  CountryConfirm: { current?: string } | undefined;
  ChangePassword: undefined;
  TaskDetail: { taskId: string };
  CreateTask: { taskId?: string; prefilledDate?: string; prefill?: TaskPrefill } | undefined;
  MainTabs: undefined;
  Profile: undefined;
  NotificationSettings: undefined;
  VoiceSettings: undefined;
  CheckInSettings: undefined;
  SecurityPrivacy: undefined;
  DeleteAccount: undefined;
  HelpSupport: undefined;
  About: undefined;
  Appearance: undefined;
  CheckIn: { type: 'morning' | 'evening' };
  Calendar: undefined;
  WinLog: undefined;
  Overdue: undefined;
};

export type MainTabParamList = {
  Home: undefined;
  BrainDump: undefined;
  AI: undefined;
  More: undefined;
};

const Stack = createNativeStackNavigator<RootStackParamList>();
const Tab = createBottomTabNavigator<MainTabParamList>();

function MainTabs() {
  const colors = useColors();

  return (
    <Tab.Navigator
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: colors.primary,
        tabBarInactiveTintColor: colors.textMuted,
        tabBarStyle: { backgroundColor: colors.surface, borderTopColor: colors.border },
        // The tab bar must not crowd the input bar while the keyboard is open.
        tabBarHideOnKeyboard: true,
      }}
    >
      <Tab.Screen
        name="Home"
        component={HomeScreen}
        options={{
          tabBarIcon: ({ color, size }) => <Ionicons name="home" color={color} size={size} />,
        }}
      />
      <Tab.Screen
        name="BrainDump"
        component={BrainDumpScreen}
        options={{
          title: 'Brain Dump',
          tabBarIcon: ({ color, size }) => <Ionicons name="bulb" color={color} size={size} />,
        }}
      />
      <Tab.Screen
        name="AI"
        component={AIScreen}
        options={{
          tabBarIcon: ({ color, size }) => <Ionicons name="sparkles" color={color} size={size} />,
        }}
      />
      <Tab.Screen
        name="More"
        component={MoreScreen}
        options={{
          tabBarIcon: ({ color, size }) => <Ionicons name="ellipsis-horizontal-circle" color={color} size={size} />,
        }}
      />
    </Tab.Navigator>
  );
}

type AuthState = 'loading' | 'authed' | 'unauthed';

export default function AppNavigator() {
  const colors = useColors();
  const navigation = useNavigation<any>();
  const [authState, setAuthState] = useState<AuthState>('loading');

  useEffect(() => {
    let active = true;
    // One listener for navigation only (App.tsx owns a separate one for
    // notification/profile sync). Sign-in navigation stays with the auth
    // screens; this listener only routes *out* on session death, and only
    // when the current screen is outside the auth stack.
    const { data: authListener } = supabase.auth.onAuthStateChange((event) => {
      if (!active || event !== 'SIGNED_OUT') return;
      if (shouldResetToLogin(navigation.getCurrentRoute()?.name)) {
        navigation.reset({ index: 0, routes: [{ name: 'Login' }] });
      }
    });
    (async () => {
      // Web-only design preview skips Supabase entirely and opens the app.
      if (isDesignPreview()) {
        if (!active) return;
        setAuthState('authed');
        navigation.reset({ index: 0, routes: [{ name: 'MainTabs' }] });
        return;
      }
      try {
        const { data, error } = await supabase.auth.getSession();
        let userError: unknown = null;
        let userErrorIsNetwork = false;
        if (!error && data.session) {
          try {
            // A cached session is never trusted without server verification.
            await supabase.auth.getUser();
          } catch (verificationError) {
            userError = verificationError;
            userErrorIsNetwork = isNetworkAuthError(verificationError);
          }
        }
        const check = {
          hasSession: !!data.session,
          sessionError: error,
          userError,
          userErrorIsNetwork,
        };
        if (shouldClearSession(check)) {
          try {
            await supabase.auth.signOut();
          } catch {
            // Best effort: the tokens are rejected either way.
          }
        }
        if (!active) return;
        const resolved = resolveInitialAuthState(check);
        setAuthState(resolved);
        if (resolved === 'authed' && !hasPendingRecoveryLink()) {
          // A waiting recovery link owns the first navigation instead.
          navigation.reset({ index: 0, routes: [{ name: 'MainTabs' }] });
        }
      } catch {
        if (active) setAuthState('unauthed');
      }
    })();
    return () => {
      active = false;
      authListener.subscription.unsubscribe();
    };
  }, [navigation]);

  return (
    <View style={{ flex: 1 }}>
    <Stack.Navigator screenOptions={{ headerShown: false }}>
      <Stack.Screen name="Login" component={LoginScreen} />
      <Stack.Screen name="Register" component={RegisterScreen} />
      <Stack.Screen name="ForgotPassword" component={ForgotPasswordScreen} />
      <Stack.Screen
        name="CountryConfirm"
        component={CountryConfirmScreen}
        options={{ headerShown: false, gestureEnabled: false }}
      />
      <Stack.Screen
        name="ResetPassword"
        options={{ presentation: 'modal', gestureEnabled: false }}
        component={ResetPasswordScreen}
      />
      <Stack.Screen
        name="ChangePassword"
        component={ChangePasswordScreen}
      />
      <Stack.Screen
        name="MainTabs"
        component={MainTabs}
        // Paints the layer directly behind the tab scenes. The tab scene
        // container and stack content container are both transparent, so on
        // Android the white Activity window showed through during lazy tab
        // mounts and detach/reattach frames. This changes only those gaps;
        // every painted screen already uses this same color.
        options={{ contentStyle: { backgroundColor: colors.background } }}
      />
      <Stack.Screen name="WinLog" component={WinLogScreen} />
      <Stack.Screen name="Profile" component={ProfileScreen} />
      <Stack.Screen name="NotificationSettings" component={NotificationSettingsScreen} />
      <Stack.Screen name="VoiceSettings" component={VoiceSettingsScreen} />
      <Stack.Screen name="CheckInSettings" component={CheckInSettingsScreen} />
      <Stack.Screen name="SecurityPrivacy" component={SecurityPrivacyScreen} />
      <Stack.Screen name="DeleteAccount" component={DeleteAccountScreen} />
      <Stack.Screen name="HelpSupport" component={HelpSupportScreen} />
      <Stack.Screen name="About" component={AboutScreen} />
      <Stack.Screen name="Appearance" component={AppearanceScreen} />
      <Stack.Screen
        name="TaskDetail"
        component={TaskDetailScreen}
      />
      <Stack.Screen
        name="CreateTask"
        component={CreateTaskScreen}
      />
      <Stack.Screen
        name="CheckIn"
        component={CheckInScreen}
        options={{ presentation: 'modal', headerShown: false, gestureEnabled: true }}
      />
      <Stack.Screen
        name="Calendar"
        component={CalendarScreen}
        options={{ headerShown: false }}
      />
      <Stack.Screen
        name="Overdue"
        component={OverdueScreen}
        options={{ headerShown: false }}
      />
    </Stack.Navigator>
    {authState === 'loading' && (
      <View
        style={{
          position: 'absolute',
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          backgroundColor: colors.background,
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        <AuthLogo />
        <ActivityIndicator color={colors.primary} style={{ marginTop: 24 }} />
      </View>
    )}
    </View>
  );
}
