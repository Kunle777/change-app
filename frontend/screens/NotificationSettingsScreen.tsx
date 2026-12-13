import { useCallback, useState } from 'react';
import { Alert, Linking } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import * as Notifications from 'expo-notifications';
import { RootStackParamList } from '../navigation/AppNavigator';
import {
  getNotificationEnvironmentState,
  verifyTestNotification,
  type NotificationEnvironmentState,
} from '../services/notifications';
import { getDefaultPriorityReminder, setDefaultPriorityReminder } from '../services/preferences';
import SettingsPage from '../components/settings/SettingsPage';
import { SettingsGroup, SettingsRow } from '../components/settings/SettingsRow';

type Props = NativeStackScreenProps<RootStackParamList, 'NotificationSettings'>;

export default function NotificationSettingsScreen({ navigation }: Props) {
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [defaultPriority, setDefaultPriority] = useState(false);
  const [testing, setTesting] = useState(false);
  const [env, setEnv] = useState<NotificationEnvironmentState | null>(null);

  // Re-check on focus: the person may have just changed it in system settings.
  useFocusEffect(
    useCallback(() => {
      Notifications.getPermissionsAsync()
        .then((p) => setAllowed(p.granted))
        .catch(() => setAllowed(null));
      getDefaultPriorityReminder().then(setDefaultPriority);
      getNotificationEnvironmentState()
        .then(setEnv)
        .catch(() => setEnv(null));
    }, []),
  );

  function toggleDefaultPriority(next: boolean) {
    setDefaultPriority(next);
    setDefaultPriorityReminder(next).catch(() => setDefaultPriority(!next));
  }

  async function handleTest() {
    setTesting(true);
    try {
      const outcome = await verifyTestNotification();
      if (outcome.state === 'received') {
        const seconds = Math.max(1, Math.round(outcome.receivedAfterMs / 1000));
        Alert.alert(
          'Test received',
          `Your phone delivered the test in about ${seconds} second${seconds === 1 ? '' : 's'}. Reminders can reach you.`,
        );
      } else if (outcome.state === 'scheduled-unconfirmed') {
        Alert.alert(
          'Test scheduled, not observed',
          'The test was scheduled but this app did not observe it arrive. Keep the app open during the test — Do Not Disturb or deep sleep can delay it.',
        );
      } else {
        Alert.alert("Couldn't send a test", outcome.message);
      }
    } finally {
      setTesting(false);
    }
  }

  const channelValue = (blocked: boolean | null | undefined) =>
    blocked === null || blocked === undefined ? '' : blocked ? 'Blocked' : 'On';

  return (
    <SettingsPage title="Notifications" onBack={() => navigation.goBack()}>
      <SettingsGroup
        label="Task reminders"
        footer="Priority reminders use a more prominent Android channel with sound and their own vibration pattern, when your phone allows it. They do not override Do Not Disturb. You can still set this per task."
      >
        <SettingsRow
          icon="flash-outline"
          title="Priority reminders by default"
          subtitle="Turn on priority for every new task"
          switchValue={defaultPriority}
          onSwitch={toggleDefaultPriority}
          last
        />
      </SettingsGroup>

      <SettingsGroup
        label="On this phone"
        footer={
          allowed === false
            ? 'Reminders can’t reach you while notifications are off for Elvyn.'
            : env?.dndLimiting
              ? 'A Do Not Disturb mode is currently limiting interruptions on this phone.'
              : 'Reminders may arrive a few minutes late while the phone is in deep sleep.'
        }
      >
        <SettingsRow
          icon="notifications-outline"
          title="Allow notifications"
          subtitle="Manage in your device settings"
          value={allowed === null ? '' : allowed ? 'On' : 'Off'}
          onPress={() => Linking.openSettings()}
        />
        <SettingsRow
          icon="volume-high-outline"
          title="Reminder channel"
          subtitle="Ordinary task reminders"
          value={channelValue(env?.defaultChannelBlocked)}
          onPress={() => Linking.openSettings()}
        />
        <SettingsRow
          icon="flash-outline"
          title="Priority channel"
          subtitle="Priority task reminders"
          value={channelValue(env?.priorityChannelBlocked)}
          onPress={() => Linking.openSettings()}
        />
        <SettingsRow
          icon="moon-outline"
          title="Do Not Disturb"
          subtitle="Elvyn cannot override it"
          value={env?.dndLimiting === null || env?.dndLimiting === undefined ? '' : env.dndLimiting ? 'Limiting' : 'Off'}
          onPress={() => Linking.openSettings()}
        />
        <SettingsRow
          icon="paper-plane-outline"
          title="Send a test notification"
          subtitle={testing ? 'Waiting for delivery…' : 'Verifies a test actually arrives'}
          onPress={handleTest}
          loading={testing}
          last
        />
      </SettingsGroup>
    </SettingsPage>
  );
}
