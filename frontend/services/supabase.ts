import { createClient } from '@supabase/supabase-js';
import { Platform } from 'react-native';
import * as SecureStore from 'expo-secure-store';
import { isDesignPreview } from '../utils/designPreview';

const ExpoSecureStoreAdapter = {
  getItem: (key: string) => SecureStore.getItemAsync(key),
  setItem: (key: string, value: string) => SecureStore.setItemAsync(key, value),
  removeItem: (key: string) => SecureStore.deleteItemAsync(key),
};

const LocalStorageAdapter = {
  getItem: async (key: string) => globalThis.localStorage?.getItem(key) ?? null,
  setItem: async (key: string, value: string) => globalThis.localStorage?.setItem(key, value),
  removeItem: async (key: string) => globalThis.localStorage?.removeItem(key),
};

const supabaseUrl = process.env.EXPO_PUBLIC_SUPABASE_URL;
const supabaseAnonKey = process.env.EXPO_PUBLIC_SUPABASE_ANON_KEY;

if (!supabaseUrl || !supabaseAnonKey) {
  throw new Error(
    'Supabase is not configured. Set EXPO_PUBLIC_SUPABASE_URL and '
    + 'EXPO_PUBLIC_SUPABASE_ANON_KEY in frontend/.env (local development) '
    + 'or the EAS build environment (preview/production builds).',
  );
}

export const supabase = createClient(
  supabaseUrl,
  supabaseAnonKey,
  {
    auth: {
      storage: Platform.OS === 'web' ? LocalStorageAdapter : ExpoSecureStoreAdapter,
      autoRefreshToken: true,
      persistSession: true,
      detectSessionInUrl: false,
    },
  },
);

/**
 * PKCE-only client for browser and email-link flows (Google OAuth, password
 * recovery). Callbacks carry an authorization code that is useless without
 * the SecureStore-held verifier, so an intercepted or crafted callback
 * cannot mint a session.
 *
 * persistSession MUST stay true: with false, supabase-js ignores this
 * storage entirely and keeps the verifier in process memory — dead on
 * arrival after any process kill (browser OAuth on low-RAM devices, or any
 * emailed recovery link tapped later). The exchange therefore also writes
 * the session to the shared keys; the handoff setSession right after
 * writes the identical values to the main client, which stays the single
 * notifier. No timers or listeners: autoRefreshToken is false.
 */
export const supabasePkce = createClient(
  supabaseUrl,
  supabaseAnonKey,
  {
    auth: {
      storage: Platform.OS === 'web' ? LocalStorageAdapter : ExpoSecureStoreAdapter,
      autoRefreshToken: false,
      persistSession: true,
      detectSessionInUrl: false,
      flowType: 'pkce',
    },
  },
);

let refreshPromise: ReturnType<typeof supabase.auth.refreshSession> | null = null;

export async function getAuthHeader(
  forceRefresh = false,
): Promise<{ Authorization: string; 'Content-Type': string }> {
  // Design preview serves every API call from local fixtures, so no real
  // session exists or is needed. Web-only by construction.
  if (isDesignPreview()) {
    return { Authorization: 'Bearer design-preview', 'Content-Type': 'application/json' };
  }
  const { data, error } = await supabase.auth.getSession();
  let session = data.session;

  if (error) throw error;

  const expiresAt = session?.expires_at ?? 0;
  const isExpiringSoon = expiresAt <= Math.floor(Date.now() / 1000) + 60;

  if (session && (forceRefresh || isExpiringSoon)) {
    refreshPromise ??= supabase.auth.refreshSession();
    const pendingRefresh = refreshPromise;
    const refreshed = await pendingRefresh.finally(() => {
      if (refreshPromise === pendingRefresh) refreshPromise = null;
    });
    if (refreshed.error) {
      throw refreshed.error;
    }
    session = refreshed.data.session;
  }

  const token = session?.access_token;
  if (!token) throw new Error('No authenticated session available. Please log in again.');
  if (session?.expires_at && session.expires_at <= Math.floor(Date.now() / 1000)) {
    await supabase.auth.signOut();
    throw new Error('Authenticated session expired. Please log in again.');
  }

  return {
    Authorization: `Bearer ${token}`,
    'Content-Type': 'application/json',
  };
}
