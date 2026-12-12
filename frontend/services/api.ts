import axios from 'axios';
import { getAuthHeader, supabase } from './supabase';
import { resolveApiBaseUrl } from '../utils/apiEnv';

const resolvedApi = resolveApiBaseUrl(
  process.env.EXPO_PUBLIC_API_URL,
  process.env.EXPO_PUBLIC_APP_ENV,
);
const baseURL = resolvedApi.ok ? resolvedApi.baseURL : '';

if (!resolvedApi.ok && __DEV__) {
  console.warn(resolvedApi.message);
}

export const API_BASE_URL = baseURL;

/** Non-null configuration error message when the API URL is unusable. */
export const API_CONFIG_ERROR = resolvedApi.ok ? null : resolvedApi.message;

/**
 * fetch with a hard timeout. Plain fetch hangs indefinitely on a stalled
 * connection; AI endpoints get 60s to match the server's provider budget.
 */
export async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs = 60000,
): Promise<Response> {
  if (!baseURL) {
    throw new Error(
      API_CONFIG_ERROR ?? 'API request blocked: set EXPO_PUBLIC_API_URL in frontend/.env.',
    );
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } catch (error: any) {
    if (error?.name === 'AbortError') {
      throw new Error('Elvyn took too long to respond. Please try again.');
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export const api = axios.create({
  baseURL,
  timeout: 10000,
  headers: {
    'Content-Type': 'application/json',
  },
});

api.interceptors.request.use((config) => {
  if (!baseURL) {
    throw new Error(
      API_CONFIG_ERROR ?? 'API request blocked: set EXPO_PUBLIC_API_URL in frontend/.env.',
    );
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const config = error.config as (typeof error.config & { _authRetry?: boolean }) | undefined;
    if (error.response?.status !== 401 || !config || config._authRetry) throw error;

    config._authRetry = true;
    config.headers = await getAuthHeader(true);
    try {
      return await api.request(config);
    } catch (retryError: any) {
      if (retryError.response?.status === 401) {
        await supabase.auth.signOut();
      }
      throw retryError;
    }
  },
);
