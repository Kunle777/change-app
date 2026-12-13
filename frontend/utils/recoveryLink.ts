/**
 * Pure parsing for password-recovery links. Recovery is PKCE: a fresh link
 * carries an authorization code, exchanged with the SecureStore-held
 * verifier. Pre-migration implicit links (fragment tokens) are classified
 * as legacy so the caller can dead-end them with a "request a new link"
 * message instead of honouring tokens from a URL.
 */

export const RECOVERY_CALLBACK_PREFIX = 'elvyn://reset-password';

export type RecoveryLinkResult = { kind: 'code'; code: string } | { kind: 'legacy' };

export function assertRecoveryCallbackPrefix(url: string): void {
  if (
    url !== RECOVERY_CALLBACK_PREFIX
    && !url.startsWith(`${RECOVERY_CALLBACK_PREFIX}#`)
    && !url.startsWith(`${RECOVERY_CALLBACK_PREFIX}?`)
  ) {
    throw new Error('Unexpected recovery link. Please request a new one.');
  }
}

/**
 * Classify a recovery callback. Returns null when the URL carries no
 * payload at all (ignored silently, as before).
 */
export function parseRecoveryLink(url: string): RecoveryLinkResult | null {
  const [urlWithoutFragment, fragment] = url.split('#');
  const query = urlWithoutFragment.split('?')[1] ?? '';
  const code = new URLSearchParams(query).get('code');
  if (code) {
    return { kind: 'code', code };
  }
  const params = new URLSearchParams(fragment || query);
  if (
    params.get('access_token')
    && params.get('refresh_token')
    && params.get('type') === 'recovery'
  ) {
    return { kind: 'legacy' };
  }
  return null;
}
