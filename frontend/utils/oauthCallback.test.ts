import {
  assertOAuthCallbackPrefix,
  OAUTH_CALLBACK_PREFIX,
  parseOAuthCallback,
} from './oauthCallback';

describe('assertOAuthCallbackPrefix', () => {
  it('accepts the app callback with fragment or query payloads', () => {
    expect(() =>
      assertOAuthCallbackPrefix(`${OAUTH_CALLBACK_PREFIX}#access_token=a&refresh_token=r`),
    ).not.toThrow();
    expect(() =>
      assertOAuthCallbackPrefix(`${OAUTH_CALLBACK_PREFIX}?code=abc`),
    ).not.toThrow();
  });

  it('rejects anything else without parsing it for tokens', () => {
    for (const url of [
      'elvyn://reset-password#access_token=a&refresh_token=r',
      'elvyn://auth/callback-evil?code=abc',
      'https://example.com/auth/callback?code=abc',
      '',
    ]) {
      expect(() => assertOAuthCallbackPrefix(url)).toThrow('Unexpected sign-in response');
    }
  });
});

describe('parseOAuthCallback', () => {
  it('refuses implicit fragment tokens, even well-formed ones', () => {
    expect(() =>
      parseOAuthCallback(`${OAUTH_CALLBACK_PREFIX}#access_token=at&refresh_token=rt&type=signup`),
    ).toThrow('outdated format');
  });

  it('extracts a query code (PKCE flow)', () => {
    expect(parseOAuthCallback(`${OAUTH_CALLBACK_PREFIX}?code=pkce-code`)).toEqual({
      kind: 'code',
      code: 'pkce-code',
    });
  });

  it('takes the code when a URL carries both a code and fragment tokens', () => {
    expect(
      parseOAuthCallback(
        `${OAUTH_CALLBACK_PREFIX}?code=query-code#access_token=at&refresh_token=rt`,
      ),
    ).toEqual({ kind: 'code', code: 'query-code' });
  });

  it('throws decoded provider errors instead of returning a session', () => {
    expect(() =>
      parseOAuthCallback(`${OAUTH_CALLBACK_PREFIX}?error=access_denied&error_code=denied`),
    ).toThrow('access_denied');
    expect(() =>
      parseOAuthCallback(`${OAUTH_CALLBACK_PREFIX}#error_description=User+denied+access`),
    ).toThrow('User denied access');
  });

  it('throws when neither tokens nor a code are present', () => {
    expect(() => parseOAuthCallback(`${OAUTH_CALLBACK_PREFIX}?foo=bar`)).toThrow(
      'No session data returned from Google sign-in',
    );
    expect(() =>
      parseOAuthCallback(`${OAUTH_CALLBACK_PREFIX}#access_token=lonely`),
    ).toThrow('No session data returned from Google sign-in');
  });
});
