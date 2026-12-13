/**
 * Verified secure randomness for PKCE (and anything else that needs
 * WebCrypto) on Hermes, which ships no global `crypto`.
 *
 * supabase-js reads `globalThis.crypto` directly: `getRandomValues` for the
 * verifier (56 secure words, hex-rendered to 112 chars),
 * `subtle.digest('SHA-256', …)` for an S256 challenge. Without this module
 * it silently degrades to Math.random() and a plain challenge. This module
 * pins both pieces to expo-crypto's native
 * primitives — Android: SecureRandom/MessageDigest, iOS:
 * SecRandomCopyBytes/CommonCrypto — deterministically on every device,
 * instead of trusting whatever the runtime may or may not provide.
 *
 * Deliberately NOT used: expo-crypto's `getRandomBytes`, whose remote-debug
 * path falls back to Math.random. `getRandomValues` has no such fallback.
 */

import * as Crypto from 'expo-crypto';

let secureRandomReady = false;

function asUint8(data: BufferSource): Uint8Array<ArrayBuffer> {
  // Always copy into a fresh plain-ArrayBuffer view: inputs here are tiny,
  // and this keeps SharedArrayBuffer-backed views out of APIs typed for
  // plain ArrayBuffers.
  const view = ArrayBuffer.isView(data)
    ? new DataView(data.buffer, data.byteOffset, data.byteLength)
    : new DataView(data);
  const bytes = new Uint8Array(view.byteLength);
  for (let i = 0; i < view.byteLength; i++) bytes[i] = view.getUint8(i);
  return bytes;
}

/**
 * Install the verified primitives. Never throws: a broken install leaves
 * the module flagged unavailable, and initiation asserts fail closed.
 * Idempotent; call once at startup.
 */
export function installSecureRandom(): boolean {
  if (secureRandomReady) return true;
  try {
    // Probe first: a native module that throws or emits degenerate output
    // must fail the install, never silently serve weak bytes.
    const probe = new Uint8Array(16);
    Crypto.getRandomValues(probe);
    if (!probe.some((byte) => byte !== probe[0])) {
      throw new Error('Degenerate random output');
    }
    const host = globalThis as Record<string, any>;
    host.crypto = host.crypto ?? {};
    host.crypto.getRandomValues = (array: any) => Crypto.getRandomValues(array);
    host.crypto.subtle = host.crypto.subtle ?? {};
    host.crypto.subtle.digest = async (algorithm: string, data: BufferSource) => {
      if (algorithm !== 'SHA-256') {
        throw new Error('Only SHA-256 digests are supported');
      }
      const result = await Crypto.digest(Crypto.CryptoDigestAlgorithm.SHA256, asUint8(data));
      if (result instanceof ArrayBuffer) return result;
      if (ArrayBuffer.isView(result)) {
        const view = asUint8(result);
        return view.buffer.slice(view.byteOffset, view.byteOffset + view.byteLength);
      }
      throw new Error('Unexpected digest output');
    };
    secureRandomReady = true;
    return true;
  } catch (error) {
    if (typeof __DEV__ !== 'undefined' && __DEV__) {
      console.warn('[secure-random] unavailable:', error);
    }
    secureRandomReady = false;
    return false;
  }
}

export function isSecureRandomAvailable(): boolean {
  return secureRandomReady;
}

/** Fail closed: no secure randomness, no OAuth or recovery initiation. */
export function assertSecureRandom(): void {
  if (!secureRandomReady) {
    throw new Error('Secure sign-in is unavailable on this device right now. Please try again later.');
  }
}
