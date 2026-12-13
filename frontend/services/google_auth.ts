import * as WebBrowser from 'expo-web-browser';
import * as AuthSession from 'expo-auth-session';
import { Platform } from 'react-native';
import { supabase, supabasePkce } from './supabase';
import { assertOAuthCallbackPrefix, parseOAuthCallback } from '../utils/oauthCallback';
import { assertSecureRandom } from '../utils/secureRandom';

WebBrowser.maybeCompleteAuthSession();

export async function signInWithGoogle() {
  if (Platform.OS === 'web') {
    throw new Error('Google sign-in is available in the Android and iOS app, not the web preview.');
  }
  // Fail closed before the browser opens: without verified randomness the
  // SDK would mint the PKCE verifier from Math.random().
  assertSecureRandom();

  const redirectTo = AuthSession.makeRedirectUri({
    scheme: 'elvyn',
    path: 'auth/callback',
  });

  const { data, error } = await supabasePkce.auth.signInWithOAuth({
    provider: 'google',
    options: {
      redirectTo,
      skipBrowserRedirect: true,
    },
  });

  if (error || !data?.url) {
    throw new Error(error?.message ?? 'Could not start Google sign-in');
  }

  const result = await WebBrowser.openAuthSessionAsync(data.url, redirectTo);

  if (result.type !== 'success' || !result.url) return null;

  return await finishGoogleSignIn(result.url);
}

async function finishGoogleSignIn(callbackUrl: string) {
  assertOAuthCallbackPrefix(callbackUrl);
  const parsed = parseOAuthCallback(callbackUrl);

  const { data, error } = await supabasePkce.auth.exchangeCodeForSession(parsed.code);
  if (error || !data.session) {
    throw new Error(error?.message ?? 'No session data returned from Google sign-in');
  }
  // Hand the exchanged tokens to the main client: it owns the persisted
  // session and notifies the app's auth listeners.
  const { error: adoptError } = await supabase.auth.setSession({
    access_token: data.session.access_token,
    refresh_token: data.session.refresh_token,
  });
  if (adoptError) {
    throw new Error(adoptError.message);
  }

  return data.session;
}
