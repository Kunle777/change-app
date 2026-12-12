import { useCallback, useEffect, useState } from 'react';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { useFocusEffect } from '@react-navigation/native';
import { supabase } from '../services/supabase';
import { getMyProfile } from '../services/users';
import { getAuthProfile } from '../services/account';
import { RootStackParamList } from '../navigation/AppNavigator';
import SettingsPage from '../components/settings/SettingsPage';
import { SettingsGroup, SettingsRow } from '../components/settings/SettingsRow';
import { COUNTRIES } from './CountryConfirmScreen';

type Props = NativeStackScreenProps<RootStackParamList, 'Profile'>;

export default function ProfileScreen({ navigation }: Props) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [countryCode, setCountryCode] = useState<string | null>(null);
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Africa/Lagos';

  useEffect(() => {
    supabase.auth.getUser().then(({ data }) => setEmail(data.user?.email ?? ''));
    getMyProfile().then((p) => setName(p.first_name ?? '')).catch(() => {});
  }, []);

  useFocusEffect(
    useCallback(() => {
      getAuthProfile()
        .then((p) => setCountryCode(p.country_code ?? null))
        .catch(() => {});
    }, []),
  );

  const countryName = COUNTRIES.find((c) => c.code === countryCode)?.name;

  return (
    <SettingsPage title="Profile" onBack={() => navigation.goBack()}>
      <SettingsGroup label="Personal information">
        <SettingsRow icon="person-outline" title="Name" subtitle={name || 'Not set'} />
        <SettingsRow icon="mail-outline" title="Email" subtitle={email || '—'} />
        <SettingsRow icon="time-outline" title="Time zone" subtitle={`${timezone} (from your phone)`} />
        <SettingsRow
          icon="globe-outline"
          title="Country"
          subtitle={countryName ?? 'Not set'}
          onPress={() => navigation.navigate('CountryConfirm', { current: countryCode ?? undefined })}
          last
        />
      </SettingsGroup>

      <SettingsGroup label="Account">
        <SettingsRow icon="lock-closed-outline" title="Change password" onPress={() => navigation.navigate('ChangePassword')} last />
      </SettingsGroup>
    </SettingsPage>
  );
}
