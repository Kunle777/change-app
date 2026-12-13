import { useCallback, useEffect, useState } from 'react';
import * as Linking from 'expo-linking';
import { supabase, supabasePkce } from '../services/supabase';
import { assertRecoveryCallbackPrefix, parseRecoveryLink } from '../utils/recoveryLink';

/**
 * Password-recovery deep links (elvyn://reset-password?code=...).
 *
 * Listening starts once at module level, not inside a screen, so a link that
 * arrives before the navigator has mounted is not lost. The result waits in
 * `pending` until the navigator is ready.
 */
export type RecoveryLink = { error?: string };

let pending: RecoveryLink | null = null;
let lastUrl: string | null = null;
let started = false;
const listeners = new Set<() => void>();

const EXPIRED = 'That reset link has expired or was already used. Request a new one.';

function publish(link: RecoveryLink) {
  pending = link;
  listeners.forEach((l) => l());
}

async function handleUrl(url: string | null) {
  if (!url || url === lastUrl) return;
  // Exact callback path: a substring match would also accept lookalike
  // hosts or paths that merely mention recovery.
  try {
    assertRecoveryCallbackPrefix(url);
  } catch {
    return;
  }
  const hashIndex = url.indexOf('#');
  const queryIndex = url.indexOf('?');
  const raw = hashIndex >= 0 ? url.slice(hashIndex + 1) : queryIndex >= 0 ? url.slice(queryIndex + 1) : '';
  if (!raw) return;

  const errorCode = new URLSearchParams(raw).get('error_code') ?? new URLSearchParams(raw).get('error');
  if (errorCode) {
    lastUrl = url;
    publish({ error: EXPIRED });
    return;
  }

  const parsed = parseRecoveryLink(url);
  if (!parsed) return;

  lastUrl = url;
  if (parsed.kind === 'legacy') {
    // Pre-migration implicit links are dead-ended, never honoured: tokens
    // from a URL are exactly what PKCE was adopted to stop trusting.
    publish({ error: EXPIRED });
    return;
  }
  try {
    const { data, error } = await supabasePkce.auth.exchangeCodeForSession(parsed.code);
    if (error || !data.session) {
      publish({ error: EXPIRED });
      return;
    }
    const { error: adoptError } = await supabase.auth.setSession({
      access_token: data.session.access_token,
      refresh_token: data.session.refresh_token,
    });
    publish(adoptError ? { error: EXPIRED } : {});
  } catch {
    publish({ error: EXPIRED });
  }
}

function start() {
  if (started) return;
  started = true;
  Linking.getInitialURL().then(handleUrl).catch(() => {});
  Linking.addEventListener('url', (event) => { void handleUrl(event.url); });
}
start();

/** True while an unhandled recovery link is waiting for the navigator. */
export function hasPendingRecoveryLink(): boolean {
  return pending !== null;
}

export function useAuthDeepLink() {
  const [link, setLink] = useState<RecoveryLink | null>(pending);

  useEffect(() => {
    const update = () => setLink(pending);
    listeners.add(update);
    update();
    return () => { listeners.delete(update); };
  }, []);

  const clear = useCallback(() => {
    pending = null;
    setLink(null);
  }, []);

  return { link, clear };
}
