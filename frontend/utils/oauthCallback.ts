/**
 * Pure parsing for the Google OAuth callback. Kept dependency-free so the
 * security contract (prefix check, token/code extraction, error decoding)
 * is unit-testable without a browser or network.
 */

/** The only callback origin the app accepts tokens or codes from. */
export const OAUTH_CALLBACK_PREFIX = 'elvyn://auth/callback';

export type OAuthCallbackResult = { kind: 'code'; code: string };

/**
 * Reject callbacks that did not come from our own OAuth redirect.
 * Defense-in-depth: the browser session already binds the redirect to
 * this app, but a token-bearing URL from anywhere else must never be
 * trusted.
 */
export function assertOAuthCallbackPrefix(callbackUrl: string): void {
  if (
    callbackUrl !== OAUTH_CALLBACK_PREFIX
    && !callbackUrl.startsWith(`${OAUTH_CALLBACK_PREFIX}#`)
    && !callbackUrl.startsWith(`${OAUTH_CALLBACK_PREFIX}?`)
  ) {
    throw new Error('Unexpected sign-in response. Please try again.');
  }
}

export function parseOAuthCallback(callbackUrl: string): OAuthCallbackResult {
  const [urlWithoutFragment, fragment] = callbackUrl.split('#');
  const query = urlWithoutFragment.split('?')[1] ?? '';
  const params = new URLSearchParams(fragment || query);
  const callbackError = params.get('error_description') || params.get('error');
  if (callbackError) {
    throw new Error(decodeURIComponent(callbackError.replace(/\+/g, ' ')));
  }
  const code = new URLSearchParams(query).get('code');
  if (code) {
    return { kind: 'code', code };
  }
  if (params.get('access_token') && params.get('refresh_token')) {
    // Implicit fragment tokens are refused outright: accepting them would
    // keep the interception and login-CSRF holes PKCE was adopted to close.
    throw new Error('This sign-in link uses an outdated format. Please try again.');
  }
  throw new Error('No session data returned from Google sign-in');
}
