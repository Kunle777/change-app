/**
 * API base-URL resolution and validation (pure, unit-tested).
 *
 * Source of truth per environment:
 * - local development: frontend/.env (EXPO_PUBLIC_API_URL, usually a LAN http URL)
 * - EAS preview/production builds: eas.json profile env (EXPO_PUBLIC_* inlined at build time)
 *
 * Production must never resolve to a private/LAN or cleartext endpoint. The
 * EAS profile that built the app is exposed via EXPO_PUBLIC_APP_ENV so the
 * production rule applies exactly there; local development keeps working
 * with plain LAN http URLs.
 */

export type AppEnvName = 'development' | 'preview' | 'production';

export type ApiBaseUrlOk = { ok: true; baseURL: string };
export type ApiBaseUrlError = {
  ok: false;
  reason: 'missing' | 'invalid-url' | 'insecure-production';
  message: string;
};
export type ApiBaseUrlResult = ApiBaseUrlOk | ApiBaseUrlError;

function isPrivateHostname(hostname: string): boolean {
  const host = hostname.trim().toLowerCase().replace(/^\[|\]$/g, '');
  if (!host || host === 'localhost' || host === '::1' || host.endsWith('.local')) return true;
  const ipv4 = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (ipv4) {
    const [, a, b] = ipv4.map(Number);
    return (
      a === 10
      || a === 127
      || (a === 172 && b >= 16 && b <= 31)
      || (a === 192 && b === 168)
      || (a === 169 && b === 254)
    );
  }
  return false;
}

export function resolveApiBaseUrl(
  rawValue: string | null | undefined,
  appEnv: string | null | undefined,
): ApiBaseUrlResult {
  const baseURL = (rawValue ?? '').trim();
  const env = (appEnv ?? '').trim().toLowerCase();
  const where = env === 'production' || env === 'preview'
    ? 'the EAS build environment for this profile'
    : 'frontend/.env';
  if (!baseURL) {
    return {
      ok: false,
      reason: 'missing',
      message: `EXPO_PUBLIC_API_URL is not set. Add it to ${where} so the app can reach your API.`,
    };
  }
  let parsed: URL;
  try {
    parsed = new URL(baseURL);
  } catch {
    return {
      ok: false,
      reason: 'invalid-url',
      message: `EXPO_PUBLIC_API_URL is not a valid URL: '${baseURL}'. Fix it in ${where}.`,
    };
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return {
      ok: false,
      reason: 'invalid-url',
      message: `EXPO_PUBLIC_API_URL must use http(s): '${baseURL}'. Fix it in ${where}.`,
    };
  }
  if (env === 'production') {
    if (parsed.protocol !== 'https:' || isPrivateHostname(parsed.hostname)) {
      return {
        ok: false,
        reason: 'insecure-production',
        message:
          'Production API must use a public HTTPS service URL. '
          + `Refusing to use '${baseURL}'. Set a valid EXPO_PUBLIC_API_URL in the production EAS environment.`,
      };
    }
  }
  return { ok: true, baseURL };
}
