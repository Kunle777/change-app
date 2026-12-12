import { getAuthHeader, supabase } from './supabase';
import { API_BASE_URL } from './api';

export async function updateCountry(countryCode: string) {
  const res = await fetch(`${API_BASE_URL}/api/users/country`, {
    method: 'PATCH',
    headers: await getAuthHeader(),
    body: JSON.stringify({ country_code: countryCode }),
  });
  if (!res.ok) throw new Error('Failed to update country');
  invalidateProfileCache();
  return res.json();
}

export async function getEntitlements() {
  const res = await fetch(`${API_BASE_URL}/api/users/entitlements`, {
    headers: await getAuthHeader(),
  });
  if (!res.ok) throw new Error('Failed to fetch entitlements');
  return res.json();
}

let cachedProfile: any = null;
let cachedProfileAt = 0;
let profileInflight: Promise<any> | null = null;
const PROFILE_TTL_MS = 60_000;

export function invalidateProfileCache() {
  cachedProfile = null;
  cachedProfileAt = 0;
}

export async function getMyProfile() {
  // Every tab screen needs the profile; share one short-lived copy and one
  // in-flight request instead of refetching per screen and per focus.
  if (cachedProfile && Date.now() - cachedProfileAt < PROFILE_TTL_MS) return cachedProfile;
  if (profileInflight) return profileInflight;
  profileInflight = (async () => {
    const res = await fetch(`${API_BASE_URL}/api/users/me`, {
      headers: await getAuthHeader(),
    });
    if (!res.ok) throw new Error('Failed to fetch profile');
    cachedProfile = await res.json();
    cachedProfileAt = Date.now();
    return cachedProfile;
  })();
  try {
    return await profileInflight;
  } finally {
    profileInflight = null;
  }
}

let ensuredUserId: string | null = null;

export function resetProfileSync() {
  ensuredUserId = null;
  invalidateProfileCache();
  profileInflight = null;
}

export async function ensureProfile(): Promise<void> {
  const { data } = await supabase.auth.getUser();
  const user = data.user;
  if (!user || ensuredUserId === user.id) return;
  const meta = (user.user_metadata ?? {}) as Record<string, unknown>;
  const firstName = typeof meta.first_name === 'string'
    ? meta.first_name
    : typeof meta.full_name === 'string'
      ? meta.full_name.split(/\s+/)[0]
      : undefined;
  const res = await fetch(`${API_BASE_URL}/api/users/ensure`, {
    method: 'POST',
    headers: await getAuthHeader(),
    body: JSON.stringify(firstName ? { first_name: firstName } : {}),
  });
  if (!res.ok) throw new Error('Failed to sync profile');
  ensuredUserId = user.id;
  invalidateProfileCache();
}
