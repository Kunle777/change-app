import { useEffect, useState } from 'react';
import { ActivityIndicator, Text, TouchableOpacity, View } from 'react-native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { RootStackParamList } from '../navigation/AppNavigator';
import { useColors } from '../theme/colors';
import SettingsPage from '../components/settings/SettingsPage';
import { SettingsGroup, SettingsRow } from '../components/settings/SettingsRow';
import Button from '../components/ui/Button';
import {
  PrivacySettings,
  getPrivacySettings,
  updatePrivacySettings,
} from '../services/settings';

type Props = NativeStackScreenProps<RootStackParamList, 'SecurityPrivacy'>;
type SaveKey = 'enabled' | 'ai_processing';

export default function SecurityPrivacyScreen({ navigation }: Props) {
  const colors = useColors();
  const [settings, setSettings] = useState<PrivacySettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState<SaveKey | null>(null);
  const [saveError, setSaveError] = useState(false);

  const load = async () => {
    setLoading(true);
    setLoadError(false);
    try {
      setSettings(await getPrivacySettings());
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const toggle = async (key: SaveKey, next: boolean) => {
    if (!settings || saving) return;
    setSaving(key);
    setSaveError(false);
    try {
      const updated = await updatePrivacySettings({ [key]: next });
      setSettings((prev) =>
        prev ? { ...prev, enabled: updated.enabled, ai_processing: updated.ai_processing } : prev,
      );
    } catch {
      // Keep the last server-confirmed values on screen: consent never flips silently.
      setSaveError(true);
    } finally {
      setSaving(null);
    }
  };

  return (
    <SettingsPage title="Security & Privacy" onBack={() => navigation.goBack()}>
      <SettingsGroup label="Security">
        <SettingsRow
          icon="key-outline"
          title="Change password"
          subtitle="Update your account password"
          onPress={() => navigation.navigate('ChangePassword')}
        />
        <SettingsRow
          icon="trash-outline"
          title="Delete account"
          subtitle="Permanently remove your account and data"
          onPress={() => navigation.navigate('DeleteAccount')}
          danger
          last
        />
      </SettingsGroup>

      <SettingsGroup
        label="AI & Memory"
        footer="The two switches are independent. Searchable memory needs both on to work."
      >
        {loading && !settings ? (
          <View style={{ padding: 18, alignItems: 'center' }}>
            <ActivityIndicator size="small" color={colors.primary} />
          </View>
        ) : loadError && !settings ? (
          <View style={{ padding: 16 }}>
            <Text style={{ color: colors.danger, marginBottom: 10 }}>
              Couldn&apos;t load your privacy settings.
            </Text>
            <Button label="Retry" onPress={() => void load()} loading={loading} />
          </View>
        ) : settings ? (
          <>
            <SettingsRow
              icon="bookmark-outline"
              title="Personal memory"
              subtitle="Save searchable notes from Brain Dumps, check-ins and chats. Off by default. Turning off deletes saved memory; your originals stay."
              switchValue={settings.enabled}
              onSwitch={(next) => void toggle('enabled', next)}
              switchDisabled={saving !== null}
              loading={saving === 'enabled'}
            />
            <SettingsRow
              icon="sparkles-outline"
              title="AI processing"
              subtitle="Let Elvyn run AI on your content: chat replies, dump parsing, voice and breakdowns. Gemini TTS sends spoken reply text to Google. Google may use inputs to improve products on its free API tier; paid-tier requests are not used for that, per Google's current terms. Off by default. Turning off never deletes anything."
              switchValue={settings.ai_processing}
              onSwitch={(next) => void toggle('ai_processing', next)}
              switchDisabled={saving !== null}
              loading={saving === 'ai_processing'}
              last
            />
          </>
        ) : null}
      </SettingsGroup>

      {saveError ? (
        <View
          style={{
            marginTop: 16, padding: 14, borderRadius: 14, backgroundColor: colors.lavenderSurface,
            borderWidth: 1, borderColor: colors.danger,
          }}
        >
          <Text style={{ color: colors.danger, fontWeight: '700', marginBottom: 4 }}>
            Couldn&apos;t save that change
          </Text>
          <Text style={{ color: colors.textMuted, lineHeight: 20 }}>
            Your settings on this screen still show the last saved values. Check your connection and
            try again.
          </Text>
          <TouchableOpacity
            onPress={() => void load()}
            accessibilityRole="button"
            style={{ marginTop: 10 }}
          >
            <Text style={{ color: colors.primary, fontWeight: '700' }}>Reload settings</Text>
          </TouchableOpacity>
        </View>
      ) : null}

      <View
        style={{
          marginTop: 22, padding: 16, borderRadius: 16, backgroundColor: colors.lavenderSurface,
          borderWidth: 1, borderColor: colors.border,
        }}
      >
        <Text style={{ color: colors.text, fontWeight: '700', marginBottom: 6 }}>Your data</Text>
        <Text style={{ color: colors.textMuted, lineHeight: 20 }}>
          Your tasks, Brain Dumps and check-ins belong to your account and are visible only to you. AI replies
          are built from the parts of your data needed to answer your question. Searchable AI memory is off by
          default and is only used if you opt in.
        </Text>
      </View>
    </SettingsPage>
  );
}
