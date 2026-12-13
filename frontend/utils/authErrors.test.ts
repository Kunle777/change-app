import { friendlyAuthError, isNetworkAuthError, isValidEmail } from './authErrors';

describe('friendlyAuthError', () => {
  let logSpy: jest.SpyInstance;

  beforeEach(() => {
    logSpy = jest.spyOn(console, 'log').mockImplementation(() => {});
  });

  afterEach(() => {
    logSpy.mockRestore();
  });

  it.each([
    [{ code: 'invalid_credentials' }, 'Email or password is incorrect.'],
    [{ code: 'email_not_confirmed' }, 'Please confirm your email first. Check your inbox.'],
    [{ code: 'over_request_rate_limit' }, 'Too many attempts. Try again in a few minutes.'],
    [{ code: 'over_email_send_rate_limit' }, 'Too many attempts. Try again in a few minutes.'],
    [{ code: 'user_already_exists' }, 'An account with this email already exists. Try logging in.'],
    [{ code: 'same_password' }, 'Your new password must be different from your current one.'],
    [{ code: 'otp_expired' }, 'That link has expired. Request a new one.'],
    [{ code: 'reauthentication_needed' }, 'Please log in again, then try changing your password.'],
    [{ code: 'validation_failed' }, 'Please check what you entered and try again.'],
    [{ code: 'weak_password' }, 'Choose a stronger password (at least 8 characters).'],
  ])('maps code %s to a friendly message', (error, expected) => {
    expect(friendlyAuthError(error)).toBe(expected);
  });

  it('maps network failures without echoing internals', () => {
    expect(friendlyAuthError({ name: 'AuthRetryableFetchError' })).toContain("Can't connect");
    expect(friendlyAuthError(new TypeError('Network request failed'))).toContain("Can't connect");
    expect(friendlyAuthError(new Error('failed to fetch'))).toContain("Can't connect");
  });

  it('maps legacy invalid-credential messages', () => {
    expect(friendlyAuthError(new Error('Invalid login credentials'))).toBe(
      'Email or password is incorrect.',
    );
  });

  it('falls back generically for unknown errors', () => {
    expect(friendlyAuthError(new Error('Something odd'))).toBe('Something went wrong. Please try again.');
    expect(friendlyAuthError(null)).toBe('Something went wrong. Please try again.');
    expect(friendlyAuthError(undefined)).toBe('Something went wrong. Please try again.');
  });

  it('never logs raw error objects, emails, or tokens', () => {
    friendlyAuthError({
      code: 'invalid_credentials',
      message: 'user jane@example.com presented token eyJhbGciOiJIUzI1NiJ9.payload',
    });

    expect(logSpy).toHaveBeenCalledTimes(1);
    const logged = JSON.stringify(logSpy.mock.calls[0]);
    expect(logged).not.toContain('jane@example.com');
    expect(logged).not.toContain('eyJhbGciOiJIUzI1NiJ9');
    expect(logged).toContain('invalid_credentials');
  });
});

describe('isNetworkAuthError', () => {
  it.each([
    [{ name: 'AuthRetryableFetchError' }, true],
    [new TypeError('Network request failed'), true],
    [new Error('failed to fetch'), true],
    [new Error('Failed to Fetch data'), true],
    [{ code: 'invalid_credentials' }, false],
    [new Error('invalid JWT'), false],
    [null, false],
    [undefined, false],
  ])('classifies %s as %s', (error, expected) => {
    expect(isNetworkAuthError(error)).toBe(expected);
  });
});

describe('isValidEmail', () => {
  it('accepts normal addresses and rejects malformed ones', () => {
    expect(isValidEmail('jane@example.com')).toBe(true);
    expect(isValidEmail('  jane@example.com  ')).toBe(true);
    expect(isValidEmail('not-an-email')).toBe(false);
    expect(isValidEmail('jane@')).toBe(false);
    expect(isValidEmail('')).toBe(false);
  });
});
