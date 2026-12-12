import AsyncStorage from '@react-native-async-storage/async-storage';
import { getAuthHeader } from './supabase';
import { API_BASE_URL } from './api';
import { clearTaskReminders } from './notifications';
import { removeAllSyncedEvents } from './calendarSync';

export interface DeleteAccountResult {
  status: string;
  already_deleted: boolean;
  provider_identity_removed: boolean;
  tables: Record<string, number>;
}

export async function deleteMyAccount(): Promise<DeleteAccountResult> {
  const headers = await getAuthHeader();
  const response = await fetch(`${API_BASE_URL}/api/auth/me`, {
    method: 'DELETE',
    headers,
  });
  if (!response.ok) {
    throw new Error('Account deletion failed. It is safe to try again.');
  }
  return response.json();
}

export interface AuthProfile {
  id: string;
  country_code: string | null;
}

export async function getAuthProfile(): Promise<AuthProfile> {
  const headers = await getAuthHeader();
  const response = await fetch(`${API_BASE_URL}/api/auth/profile`, { headers });
  if (!response.ok) {
    throw new Error('Could not load profile.');
  }
  return response.json();
}

const AI_CONVERSATION_KEY_PREFIX = 'elvyn_ai_active_conversation:';

export async function clearLocalUserData(): Promise<void> {
  // Device preferences (theme, default priority) are intentionally kept:
  // they identify no user. Everything tied to the account goes.
  const results = await Promise.allSettled([
    clearTaskReminders(),
    removeAllSyncedEvents(),
    (async () => {
      const keys = await AsyncStorage.getAllKeys();
      const aiKeys = keys.filter((key) => key.startsWith(AI_CONVERSATION_KEY_PREFIX));
      if (aiKeys.length) await AsyncStorage.multiRemove(aiKeys);
    })(),
  ]);
  for (const result of results) {
    if (result.status === 'rejected') {
      console.warn('Could not clear local user data', result.reason);
    }
  }
}
