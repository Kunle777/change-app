import { resolveApiBaseUrl } from './apiEnv';

describe('resolveApiBaseUrl', () => {
  it('accepts the local-development LAN workflow', () => {
    expect(resolveApiBaseUrl('http://10.72.191.153:8000', 'development')).toEqual({
      ok: true,
      baseURL: 'http://10.72.191.153:8000',
    });
  });

  it('accepts LAN http when no app env is set (local .env default)', () => {
    const result = resolveApiBaseUrl('http://192.168.1.5:8000', undefined);
    expect(result.ok).toBe(true);
  });

  it('keeps preview LAN builds working while naming EAS as the source on errors', () => {
    expect(resolveApiBaseUrl('http://10.72.191.153:8000', 'preview')).toEqual({
      ok: true,
      baseURL: 'http://10.72.191.153:8000',
    });
    const missing = resolveApiBaseUrl('', 'preview');
    expect(missing.ok).toBe(false);
    if (!missing.ok) expect(missing.message).toContain('EAS build environment');
  });

  it('fails clearly when the URL is missing', () => {
    for (const raw of ['', '   ', null, undefined]) {
      const result = resolveApiBaseUrl(raw, 'development');
      expect(result).toMatchObject({ ok: false, reason: 'missing' });
      if (!result.ok) expect(result.message).toContain('frontend/.env');
    }
  });

  it('rejects malformed and non-http(s) URLs', () => {
    for (const raw of ['not-a-url', 'ftp://example.com/api', '://missing-scheme']) {
      const result = resolveApiBaseUrl(raw, 'development');
      expect(result.ok).toBe(false);
      if (!result.ok) expect(result.reason).toBe('invalid-url');
    }
  });

  it('rejects LAN, localhost, and cleartext URLs in production', () => {
    const bad = [
      'http://10.72.191.153:8000',
      'http://192.168.1.5:8000',
      'http://172.16.0.9:8000',
      'http://localhost:8000',
      'http://127.0.0.1:8000',
      'https://10.0.0.8:8000',
      'http://api.example.com',
    ];
    for (const raw of bad) {
      const result = resolveApiBaseUrl(raw, 'production');
      expect(result).toMatchObject({ ok: false, reason: 'insecure-production' });
    }
  });

  it('accepts a public HTTPS URL in production', () => {
    expect(resolveApiBaseUrl('https://api.example.com', 'production')).toEqual({
      ok: true,
      baseURL: 'https://api.example.com',
    });
  });

  it('trims surrounding whitespace', () => {
    expect(resolveApiBaseUrl('  https://api.example.com  ', 'production')).toEqual({
      ok: true,
      baseURL: 'https://api.example.com',
    });
  });
});
