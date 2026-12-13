jest.mock('react-native', () => ({
  Platform: { OS: 'android' },
}));

jest.mock('expo-web-browser', () => ({
  maybeCompleteAuthSession: jest.fn(),
  openAuthSessionAsync: jest.fn(),
}));

jest.mock('expo-auth-session', () => ({
  makeRedirectUri: jest.fn(() => 'elvyn://auth/callback'),
}));

const authMock = {
  setSession: jest.fn(),
};
const pkceAuthMock = {
  signInWithOAuth: jest.fn(),
  exchangeCodeForSession: jest.fn(),
};
jest.mock('../services/supabase', () => ({
  supabase: { auth: authMock },
  supabasePkce: { auth: pkceAuthMock },
}));

const assertSecureRandomMock = jest.fn();
jest.mock('../utils/secureRandom', () => ({
  assertSecureRandom: (...args: unknown[]) => assertSecureRandomMock(...args),
}));

import * as WebBrowser from 'expo-web-browser';
import { signInWithGoogle } from '../services/google_auth';

const browserMock = WebBrowser.openAuthSessionAsync as jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  pkceAuthMock.signInWithOAuth.mockResolvedValue({
    data: { url: 'https://project.supabase.co/auth/v1/authorize?x=1' },
    error: null,
  });
});

describe('signInWithGoogle', () => {
  it('refuses to start when secure randomness is unavailable', async () => {
    assertSecureRandomMock.mockImplementationOnce(() => {
      throw new Error('Secure sign-in is unavailable on this device right now.');
    });

    await expect(signInWithGoogle()).rejects.toThrow('Secure sign-in is unavailable');
    expect(pkceAuthMock.signInWithOAuth).not.toHaveBeenCalled();
    expect(browserMock).not.toHaveBeenCalled();
  });

  it('starts authorization through the PKCE client', async () => {
    browserMock.mockResolvedValue({ type: 'cancel' });

    await signInWithGoogle();

    expect(pkceAuthMock.signInWithOAuth).toHaveBeenCalledWith({
      provider: 'google',
      options: { redirectTo: 'elvyn://auth/callback', skipBrowserRedirect: true },
    });
  });

  it('returns null silently when the user backs out of the browser', async () => {
    browserMock.mockResolvedValue({ type: 'cancel' });

    await expect(signInWithGoogle()).resolves.toBeNull();
    expect(pkceAuthMock.exchangeCodeForSession).not.toHaveBeenCalled();
    expect(authMock.setSession).not.toHaveBeenCalled();
  });

  it('returns null when the browser dismisses without a URL', async () => {
    browserMock.mockResolvedValue({ type: 'dismiss' });

    await expect(signInWithGoogle()).resolves.toBeNull();
  });

  it('exchanges the code once and hands the session to the main client', async () => {
    browserMock.mockResolvedValue({
      type: 'success',
      url: 'elvyn://auth/callback?code=pkce-code',
    });
    pkceAuthMock.exchangeCodeForSession.mockResolvedValue({
      data: { session: { id: 's1', access_token: 'at', refresh_token: 'rt' } },
      error: null,
    });
    authMock.setSession.mockResolvedValue({ data: {}, error: null });

    await expect(signInWithGoogle()).resolves.toMatchObject({ id: 's1' });
    expect(pkceAuthMock.exchangeCodeForSession).toHaveBeenCalledTimes(1);
    expect(pkceAuthMock.exchangeCodeForSession).toHaveBeenCalledWith('pkce-code');
    expect(authMock.setSession).toHaveBeenCalledWith({
      access_token: 'at',
      refresh_token: 'rt',
    });
  });

  it('refuses token callbacks instead of adopting their session', async () => {
    browserMock.mockResolvedValue({
      type: 'success',
      url: 'elvyn://auth/callback#access_token=at&refresh_token=rt',
    });

    await expect(signInWithGoogle()).rejects.toThrow('outdated format');
    expect(pkceAuthMock.exchangeCodeForSession).not.toHaveBeenCalled();
    expect(authMock.setSession).not.toHaveBeenCalled();
  });

  it('throws provider errors instead of swallowing them', async () => {
    browserMock.mockResolvedValue({
      type: 'success',
      url: 'elvyn://auth/callback?error=access_denied',
    });

    await expect(signInWithGoogle()).rejects.toThrow('access_denied');
  });

  it('rejects callbacks from unexpected origins', async () => {
    browserMock.mockResolvedValue({
      type: 'success',
      url: 'elvyn://reset-password?code=abc',
    });

    await expect(signInWithGoogle()).rejects.toThrow('Unexpected sign-in response');
    expect(pkceAuthMock.exchangeCodeForSession).not.toHaveBeenCalled();
  });

  it('throws when the OAuth start fails or yields no URL', async () => {
    pkceAuthMock.signInWithOAuth.mockResolvedValue({
      data: {},
      error: { message: 'provider disabled' },
    });

    await expect(signInWithGoogle()).rejects.toThrow('provider disabled');
    expect(browserMock).not.toHaveBeenCalled();
  });

  it('surfaces exchange failures without adopting a session', async () => {
    browserMock.mockResolvedValue({
      type: 'success',
      url: 'elvyn://auth/callback?code=stale-code',
    });
    pkceAuthMock.exchangeCodeForSession.mockResolvedValue({
      data: {},
      error: { message: 'invalid grant' },
    });

    await expect(signInWithGoogle()).rejects.toThrow('invalid grant');
    expect(authMock.setSession).not.toHaveBeenCalled();
  });

  it('surfaces handoff failures', async () => {
    browserMock.mockResolvedValue({
      type: 'success',
      url: 'elvyn://auth/callback?code=pkce-code',
    });
    pkceAuthMock.exchangeCodeForSession.mockResolvedValue({
      data: { session: { id: 's1', access_token: 'at', refresh_token: 'rt' } },
      error: null,
    });
    authMock.setSession.mockResolvedValue({ data: {}, error: { message: 'storage full' } });

    await expect(signInWithGoogle()).rejects.toThrow('storage full');
  });
});
