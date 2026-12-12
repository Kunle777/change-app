import { useState } from 'react';
import { Text, View } from 'react-native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { RootStackParamList } from '../navigation/AppNavigator';
import { useColors } from '../theme/colors';
import SettingsPage from '../components/settings/SettingsPage';
import Button from '../components/ui/Button';
import Field from '../components/ui/Field';
import { supabase } from '../services/supabase';
import { clearLocalUserData, deleteMyAccount } from '../services/account';

type Props = NativeStackScreenProps<RootStackParamList, 'DeleteAccount'>;
type Phase = 'confirm' | 'deleting' | 'success' | 'error';

const CONFIRM_PHRASE = 'DELETE';

export default function DeleteAccountScreen({ navigation }: Props) {
  const colors = useColors();
  const [phrase, setPhrase] = useState('');
  const [phase, setPhase] = useState<Phase>('confirm');

  const confirmed = phrase.trim() === CONFIRM_PHRASE;

  const runDeletion = async () => {
    if (!confirmed || phase === 'deleting') return;
    setPhase('deleting');
    try {
      await deleteMyAccount();
      setPhase('success');
    } catch {
      setPhase('error');
    }
  };

  const signOutToLogin = async () => {
    try {
      await clearLocalUserData();
    } catch {
      // Best effort: device data is local and the account is already gone.
    }
    try {
      await supabase.auth.signOut();
    } catch {
      // The access token is useless without the profile row; still leave.
    }
    navigation.reset({ index: 0, routes: [{ name: 'Login' }] });
  };

  if (phase === 'success') {
    return (
      <SettingsPage title="Delete account" onBack={() => {}}>
        <View style={{ marginTop: 24, alignItems: 'center', paddingHorizontal: 8 }}>
          <Text style={{ color: colors.text, fontSize: 18, fontWeight: '700', marginBottom: 8 }}>
            Your account was deleted
          </Text>
          <Text
            style={{ color: colors.textMuted, lineHeight: 21, textAlign: 'center', marginBottom: 20 }}
          >
            Your tasks, Brain Dumps, check-ins, conversations, and saved memory were permanently
            removed from ELVYN. Sign out to finish.
          </Text>
          <View style={{ minWidth: 200 }}>
            <Button label="Sign out" onPress={() => void signOutToLogin()} />
          </View>
        </View>
      </SettingsPage>
    );
  }

  return (
    <SettingsPage title="Delete account" onBack={() => navigation.goBack()}>
      <View
        style={{
          marginTop: 22, padding: 16, borderRadius: 16, backgroundColor: colors.lavenderSurface,
          borderWidth: 1, borderColor: colors.danger,
        }}
      >
        <Text style={{ color: colors.danger, fontWeight: '700', marginBottom: 6 }}>
          This permanently deletes your account
        </Text>
        <Text style={{ color: colors.textMuted, lineHeight: 20 }}>
          Tasks, task history, Brain Dumps, check-ins, conversations, pending actions, and saved
          memory will be removed and cannot be recovered. Your sign-in will stop working.
        </Text>
      </View>

      {phase === 'error' ? (
        <View
          style={{
            marginTop: 16, padding: 14, borderRadius: 14, backgroundColor: colors.lavenderSurface,
            borderWidth: 1, borderColor: colors.danger,
          }}
        >
          <Text style={{ color: colors.danger, fontWeight: '700', marginBottom: 4 }}>
            Deletion failed — nothing was deleted
          </Text>
          <Text style={{ color: colors.textMuted, lineHeight: 20 }}>
            Check your connection and try again. It is safe to retry.
          </Text>
        </View>
      ) : null}

      <View style={{ marginTop: 20 }}>
        <Field
          label="Type DELETE to confirm"
          value={phrase}
          onChangeText={setPhrase}
          autoCapitalize="characters"
          editable={phase !== 'deleting'}
          placeholder={CONFIRM_PHRASE}
        />
      </View>

      <View style={{ marginTop: 16 }}>
        <Button
          label="Delete my account"
          onPress={() => void runDeletion()}
          variant="danger"
          loading={phase === 'deleting'}
          disabled={!confirmed}
        />
      </View>
    </SettingsPage>
  );
}
