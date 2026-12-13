/**
 * Proves supabase-js routes PKCE verifier generation through the verified
 * secure source — using the REAL auth-js client, not a mock of it. The only
 * fake is expo-crypto itself (a native module), backed by node:crypto.
 *
 * What this proves headlessly: wiring (SDK calls our source), verifier
 * format, S256 challenge correctness, Math.random avoidance, fail-closed
 * behavior, and verifier single-use cleanup. What it cannot prove: that
 * the on-device native module is SecureRandom/SecRandomCopyBytes — that
 * half rests on source inspection of expo-crypto plus a Hermes device run.
 */
jest.mock('expo-crypto', () => {
  const nodeCrypto = jest.requireActual('crypto');
  return {
    getRandomValues: jest.fn((array: any) => {
      nodeCrypto.randomFillSync(array);
      return array;
    }),
    digest: jest.fn(async (_algorithm: string, data: Uint8Array) => {
      const hash = nodeCrypto.createHash('sha256');
      hash.update(Buffer.from(data.buffer, data.byteOffset, data.byteLength));
      return new Uint8Array(hash.digest()).buffer;
    }),
    CryptoDigestAlgorithm: { SHA256: 'SHA-256' },
  };
});

import nodeCrypto from 'crypto';
import { GoTrueClient } from '@supabase/auth-js';

function memoryStorage() {
  const store = new Map<string, string>();
  return {
    store,
    adapter: {
      getItem: async (key: string) => store.get(key) ?? null,
      setItem: async (key: string, value: string) => {
        store.set(key, value);
      },
      removeItem: async (key: string) => {
        store.delete(key);
      },
    },
  };
}

function pkceClient(storage: any, fetchImpl?: any) {
  return new GoTrueClient({
    url: 'https://project.supabase.co/auth/v1',
    headers: { apikey: 'test-key' },
    storage,
    storageKey: 'test-pkce',
    flowType: 'pkce',
    autoRefreshToken: false,
    // Mirrors the app config: persistSession MUST be true or the SDK keeps
    // the verifier in process memory instead of this storage.
    persistSession: true,
    detectSessionInUrl: false,
    fetch: fetchImpl,
  });
}

function base64url(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/**
 * The SDK JSON-quotes stored values (and unquotes on read); these tests
 * read raw storage, so they unquote the same way. The verifier itself is
 * 112 lowercase hex chars: 56 secure words rendered via dec2hex.
 */
function storedVerifier(store: Map<string, string>): string {
  return JSON.parse(store.get('test-pkce-code-verifier')!);
}

describe('secure randomness for PKCE', () => {
  let secureRandom: typeof import('./secureRandom');
  let expoCrypto: any;
  let randomSpy: jest.SpyInstance;

  beforeEach(() => {
    jest.resetModules();
    delete (globalThis as any).crypto;
    expoCrypto = require('expo-crypto');
    secureRandom = require('./secureRandom');
    randomSpy = jest.spyOn(Math, 'random');
  });

  afterEach(() => {
    randomSpy.mockRestore();
    delete (globalThis as any).crypto;
  });

  it('installs verified primitives and marks itself ready', () => {
    expect(secureRandom.installSecureRandom()).toBe(true);
    expect(secureRandom.isSecureRandomAvailable()).toBe(true);
    expect(typeof (globalThis as any).crypto.getRandomValues).toBe('function');
    expect(typeof (globalThis as any).crypto.subtle.digest).toBe('function');
  });

  it('routes verifier generation through the secure source with the expected format', async () => {
    secureRandom.installSecureRandom();
    const { adapter, store } = memoryStorage();
    await pkceClient(adapter).signInWithOAuth({
      provider: 'google',
      options: { skipBrowserRedirect: true } as any,
    });

    expect(expoCrypto.getRandomValues).toHaveBeenCalled();
    // The install probe (Uint8Array) fires first; the SDK then requests
    // its 56-word verifier buffer.
    const verifierCall = expoCrypto.getRandomValues.mock.calls
      .map((call: unknown[]) => call[0])
      .find((arg: unknown) => arg instanceof Uint32Array);
    expect(verifierCall).toBeDefined();
    expect(verifierCall.length).toBe(56);
    expect(storedVerifier(store)).toMatch(/^[0-9a-f]{112}$/);
  });

  it('produces an S256 challenge provably derived from the stored verifier', async () => {
    secureRandom.installSecureRandom();
    const { adapter, store } = memoryStorage();
    const { data } = await pkceClient(adapter).signInWithOAuth({
      provider: 'google',
      options: { skipBrowserRedirect: true } as any,
    });

    const url = new URL(data.url!);
    expect(url.searchParams.get('code_challenge_method')).toBe('s256');
    const verifier = storedVerifier(store);
    const expected = base64url(
      new Uint8Array(nodeCrypto.createHash('sha256').update(verifier, 'ascii').digest()),
    );
    expect(url.searchParams.get('code_challenge')).toBe(expected);
  });

  it('mints distinct verifiers per initiation', async () => {
    secureRandom.installSecureRandom();
    const { adapter, store } = memoryStorage();
    const client = pkceClient(adapter);
    await client.signInWithOAuth({ provider: 'google', options: { skipBrowserRedirect: true } as any });
    const first = storedVerifier(store);
    await client.signInWithOAuth({ provider: 'google', options: { skipBrowserRedirect: true } as any });
    const second = storedVerifier(store);

    expect(first).toBeDefined();
    expect(second).toBeDefined();
    expect(first).not.toBe(second);
  });

  it('never touches Math.random during install and initiation', async () => {
    secureRandom.installSecureRandom();
    const { adapter } = memoryStorage();
    await pkceClient(adapter).signInWithOAuth({
      provider: 'google',
      options: { skipBrowserRedirect: true } as any,
    });

    expect(randomSpy).not.toHaveBeenCalled();
  });

  it('fails the initiation — never weak randomness — if digest fails', async () => {
    secureRandom.installSecureRandom();
    expoCrypto.digest.mockRejectedValueOnce(new Error('native digest down'));
    const { adapter } = memoryStorage();

    // This SDK version does not catch digest failures: the whole initiation
    // rejects, so no browser session starts on a broken challenge.
    await expect(
      pkceClient(adapter).signInWithOAuth({
        provider: 'google',
        options: { skipBrowserRedirect: true } as any,
      }),
    ).rejects.toThrow('native digest down');
    expect(randomSpy).not.toHaveBeenCalled();
  });

  it('consumes the verifier even when the exchange fails', async () => {
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      secureRandom.installSecureRandom();
      const { adapter, store } = memoryStorage();
      const failingFetch = jest.fn().mockRejectedValue(new Error('offline'));
      const client = pkceClient(adapter, failingFetch);
      await client.signInWithOAuth({ provider: 'google', options: { skipBrowserRedirect: true } as any });
      expect(store.get('test-pkce-code-verifier')).toBeDefined();

      const { error } = await client.exchangeCodeForSession('stale-code');
      expect(error).toBeTruthy();
      expect(store.get('test-pkce-code-verifier')).toBeUndefined();
    } finally {
      errorSpy.mockRestore();
    }
  });

  it('keeps the verifier in shared storage across client instances (process death)', async () => {
    secureRandom.installSecureRandom();
    const { adapter, store } = memoryStorage();
    const first = pkceClient(adapter);
    await first.signInWithOAuth({ provider: 'google', options: { skipBrowserRedirect: true } as any });
    expect(store.get('test-pkce-code-verifier')).toBeDefined();

    // A fresh instance over the same storage — as after a process kill —
    // must still find the verifier. The exchange then fails on the network,
    // never on a missing verifier.
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      const failingFetch = jest.fn().mockRejectedValue(new Error('offline'));
      const second = pkceClient(adapter, failingFetch);
      const { error } = await second.exchangeCodeForSession('late-code');
      expect(error).toBeTruthy();
      expect(error!.name).toBe('AuthRetryableFetchError');
    } finally {
      errorSpy.mockRestore();
    }
  });

  it('fails closed when secure randomness cannot start', () => {
    expoCrypto.getRandomValues.mockImplementationOnce(() => {
      throw new Error('native module missing');
    });

    expect(secureRandom.installSecureRandom()).toBe(false);
    expect(secureRandom.isSecureRandomAvailable()).toBe(false);
    expect((globalThis as any).crypto).toBeUndefined();
    expect(() => secureRandom.assertSecureRandom()).toThrow('Secure sign-in is unavailable');
  });
});
