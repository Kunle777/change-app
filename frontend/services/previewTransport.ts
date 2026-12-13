import { api, API_BASE_URL } from './api';
import { isDesignPreview } from '../utils/designPreview';
import { routePreviewRequest } from './previewFixtures';

function splitApiUrl(url: string): { path: string; params: URLSearchParams } | null {
  if (!API_BASE_URL || !url.startsWith(API_BASE_URL)) return null;
  const parsed = new URL(url);
  return { path: parsed.pathname, params: parsed.searchParams };
}

function parseJsonBody(body: unknown): any {
  if (typeof body !== 'string' || !body) return {};
  try {
    return JSON.parse(body);
  } catch {
    return {};
  }
}

/**
 * Install the design-preview transport exactly once. Every backend API
 * request — global fetch (direct or via fetchWithTimeout) and the axios
 * client — is answered from the local fixture store, so preview mode
 * performs zero network I/O. Anything that is not a backend API call
 * passes through untouched, and turning preview off restores pass-through
 * for everything (the wrappers stay installed but inert).
 */
let installed = false;

export function installPreviewTransport(): void {
  if (installed || !isDesignPreview()) return;
  installed = true;

  const originalFetch = globalThis.fetch.bind(globalThis);
  const previewFetch = (async (input: any, init?: any): Promise<Response> => {
    if (isDesignPreview()) {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input?.url;
      const split = typeof url === 'string' ? splitApiUrl(url) : null;
      if (split) {
        const method = init?.method ?? (typeof input === 'object' ? input?.method : null) ?? 'GET';
        const routed = routePreviewRequest(method, split.path, split.params, parseJsonBody(init?.body));
        return new Response(JSON.stringify(routed.json), {
          status: routed.status,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    }
    return originalFetch(input, init);
  }) as typeof fetch;
  globalThis.fetch = previewFetch;

  api.interceptors.request.use((config) => {
    if (!isDesignPreview()) return config;
    const rawUrl = config.url ?? '';
    const absolute = rawUrl.startsWith('http')
      ? rawUrl
      : `${API_BASE_URL}${rawUrl.startsWith('/') ? '' : '/'}${rawUrl}`;
    const split = splitApiUrl(absolute);
    if (!split) return config;
    config.adapter = async () => {
      const routed = routePreviewRequest(
        config.method ?? 'get',
        split.path,
        split.params,
        typeof config.data === 'string' ? parseJsonBody(config.data) : (config.data ?? {}),
      );
      return {
        data: routed.json,
        status: routed.status,
        statusText: routed.status === 200 ? 'OK' : 'Error',
        headers: {},
        config,
      };
    };
    return config;
  });
}
