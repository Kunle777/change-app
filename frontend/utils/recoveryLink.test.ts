import {
  assertRecoveryCallbackPrefix,
  parseRecoveryLink,
  RECOVERY_CALLBACK_PREFIX,
} from './recoveryLink';

describe('assertRecoveryCallbackPrefix', () => {
  it('accepts the recovery callback with query or fragment payloads', () => {
    expect(() =>
      assertRecoveryCallbackPrefix(`${RECOVERY_CALLBACK_PREFIX}?code=abc`),
    ).not.toThrow();
    expect(() =>
      assertRecoveryCallbackPrefix(
        `${RECOVERY_CALLBACK_PREFIX}#access_token=a&refresh_token=r&type=recovery`,
      ),
    ).not.toThrow();
  });

  it('rejects lookalike paths, hosts, and the OAuth callback', () => {
    for (const url of [
      'elvyn://reset-password-evil?code=abc',
      'elvyn://auth/callback?code=abc',
      'https://example.com/reset-password?code=abc',
      '',
    ]) {
      expect(() => assertRecoveryCallbackPrefix(url)).toThrow('Unexpected recovery link');
    }
  });
});

describe('parseRecoveryLink', () => {
  it('extracts a PKCE code from the query', () => {
    expect(parseRecoveryLink(`${RECOVERY_CALLBACK_PREFIX}?code=recovery-code`)).toEqual({
      kind: 'code',
      code: 'recovery-code',
    });
  });

  it('classifies pre-migration implicit links as legacy, never as sessions', () => {
    expect(
      parseRecoveryLink(
        `${RECOVERY_CALLBACK_PREFIX}#access_token=a&refresh_token=r&type=recovery`,
      ),
    ).toEqual({ kind: 'legacy' });
  });

  it('ignores payload-free and non-recovery URLs', () => {
    expect(parseRecoveryLink(RECOVERY_CALLBACK_PREFIX)).toBeNull();
    expect(parseRecoveryLink(`${RECOVERY_CALLBACK_PREFIX}?foo=bar`)).toBeNull();
    expect(
      parseRecoveryLink(`${RECOVERY_CALLBACK_PREFIX}#access_token=a&refresh_token=r&type=signup`),
    ).toBeNull();
    expect(parseRecoveryLink(`${RECOVERY_CALLBACK_PREFIX}#access_token=lonely`)).toBeNull();
  });
});
