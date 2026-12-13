import {
  resolveInitialAuthState,
  shouldClearSession,
  shouldResetToLogin,
  type SessionCheckInput,
} from './authGate';

const check = (overrides: Partial<SessionCheckInput>): SessionCheckInput => ({
  hasSession: false,
  sessionError: null,
  userError: null,
  userErrorIsNetwork: false,
  ...overrides,
});

describe('resolveInitialAuthState', () => {
  it('routes verified sessions to the app', () => {
    expect(resolveInitialAuthState(check({ hasSession: true }))).toBe('authed');
  });

  it('routes missing or unreadable sessions to Login', () => {
    expect(resolveInitialAuthState(check({}))).toBe('unauthed');
    expect(
      resolveInitialAuthState(check({ hasSession: true, sessionError: new Error('storage') })),
    ).toBe('unauthed');
  });

  it('routes server-rejected sessions to Login', () => {
    expect(
      resolveInitialAuthState(
        check({ hasSession: true, userError: new Error('invalid JWT') }),
      ),
    ).toBe('unauthed');
  });

  it('stays authenticated when verification cannot reach the network', () => {
    expect(
      resolveInitialAuthState(
        check({ hasSession: true, userError: new TypeError('Network request failed'), userErrorIsNetwork: true }),
      ),
    ).toBe('authed');
  });
});

describe('shouldClearSession', () => {
  it('clears only server-rejected cached sessions', () => {
    expect(
      shouldClearSession(check({ hasSession: true, userError: new Error('revoked') })),
    ).toBe(true);
  });

  it('keeps verified, missing, unreadable, and offline-unverified sessions', () => {
    expect(shouldClearSession(check({ hasSession: true }))).toBe(false);
    expect(shouldClearSession(check({}))).toBe(false);
    expect(
      shouldClearSession(check({ hasSession: true, sessionError: new Error('storage') })),
    ).toBe(false);
    expect(
      shouldClearSession(
        check({ hasSession: true, userError: new Error('net'), userErrorIsNetwork: true }),
      ),
    ).toBe(false);
  });
});

describe('shouldResetToLogin', () => {
  it.each([['Login'], ['Register'], ['ForgotPassword'], ['ResetPassword']])(
    'stays put on the auth screen %s',
    (route) => {
      expect(shouldResetToLogin(route)).toBe(false);
    },
  );

  it.each([['MainTabs'], ['Home'], ['Profile'], ['CountryConfirm'], ['TaskDetail']])(
    'routes out from the authenticated screen %s',
    (route) => {
      expect(shouldResetToLogin(route)).toBe(true);
    },
  );

  it('fails closed toward Login when the route is unknown', () => {
    expect(shouldResetToLogin(undefined)).toBe(true);
    expect(shouldResetToLogin('')).toBe(true);
  });
});
