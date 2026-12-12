import { getAuthHeader } from './supabase';
import { API_BASE_URL } from './api';

export interface PrivacySettings {
  enabled: boolean;
  effective: boolean;
  reason: string;
  ai_processing: boolean;
  ai_effective: boolean;
  ai_reason: string;
}

export async function getPrivacySettings(): Promise<PrivacySettings> {
  const headers = await getAuthHeader();
  const response = await fetch(`${API_BASE_URL}/api/memory/settings`, { headers });
  if (!response.ok) throw new Error('Failed to load privacy settings');
  return response.json();
}

export async function updatePrivacySettings(patch: {
  enabled?: boolean;
  ai_processing?: boolean;
}): Promise<{ enabled: boolean; purged?: number; ai_processing: boolean }> {
  const headers = await getAuthHeader();
  const response = await fetch(`${API_BASE_URL}/api/memory/settings`, {
    method: 'PATCH',
    headers: { ...headers, 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!response.ok) throw new Error('Failed to update privacy settings');
  return response.json();
}

export async function toggleCheckins(enabled: boolean) {
  const headers = await getAuthHeader();
  const response = await fetch(`${API_BASE_URL}/api/auth/me/checkins-toggle`, {
    method: 'PATCH',
    headers,
    body: JSON.stringify({ enabled }),
  });
  if (!response.ok) throw new Error('Failed to update setting');
  return response.json();
}
