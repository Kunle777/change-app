/**
 * Pure decisions for the startup session gate. The gate itself lives in
 * the navigator (it owns async Supabase calls and navigation); these
 * helpers hold the branch logic so it is unit-testable.
 */

/** Routes that belong to the unauthenticated stack. */
const AUTH_ROUTES = new Set(['Login', 'Register', 'ForgotPassword', 'ResetPassword']);

/**
 * Whether a SIGNED_OUT event must reset the stack to Login. Already on an
 * auth screen (explicit logout, password recovery) means nothing to do;
 * anywhere else (expired/revoked session, 401 sign-out) means route out.
 * An unknown route resets: failing closed toward authentication.
 */
export function shouldResetToLogin(currentRouteName: string | undefined): boolean {
  if (!currentRouteName) return true;
  return !AUTH_ROUTES.has(currentRouteName);
}

export type SessionCheckInput = {
  hasSession: boolean;
  sessionError: unknown;
  /** Null when getUser() verified the cached token against the server. */
  userError: unknown;
  userErrorIsNetwork: boolean;
};

/**
 * Cold-start destination. A cached session alone is never trusted: the
 * token must verify via getUser(). The one exception is a network failure
 * during verification — starting authenticated is safe because every API
 * call re-verifies the token server-side, while forcing Login would lock
 * out offline users with valid sessions.
 */
export function resolveInitialAuthState(input: SessionCheckInput): 'authed' | 'unauthed' {
  if (input.sessionError || !input.hasSession) return 'unauthed';
  if (input.userError === null || input.userError === undefined) return 'authed';
  return input.userErrorIsNetwork ? 'authed' : 'unauthed';
}

/**
 * Whether the cached session must be discarded: present, but rejected by
 * the server for a non-network reason (expired, revoked, invalid).
 */
export function shouldClearSession(input: SessionCheckInput): boolean {
  const sessionReadOk = input.sessionError === null || input.sessionError === undefined;
  const rejected = input.userError !== null && input.userError !== undefined;
  return input.hasSession && sessionReadOk && rejected && !input.userErrorIsNetwork;
}
