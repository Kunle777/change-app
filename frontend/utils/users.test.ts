jest.mock('../services/supabase', () => ({
  getAuthHeader: jest.fn().mockResolvedValue({ Authorization: 'Bearer [REDACTED]' }),
  supabase: { auth: { getUser: jest.fn() } },
}));
jest.mock('../services/api', () => ({ API_BASE_URL: 'https://api.example.test' }));

import {
  getMasterCalendarSync,
  getMyProfile,
  resetProfileSync,
  setMasterCalendarSync,
} from '../services/users';

const fetchMock = jest.spyOn(globalThis, 'fetch');

const jsonResponse = (body: unknown, ok = true, status = 200) =>
  ({ ok, status, json: async () => body, text: async () => JSON.stringify(body) } as Response);

beforeEach(() => {
  jest.clearAllMocks();
  resetProfileSync();
});

describe('getMasterCalendarSync', () => {
  it('returns the server flag when true and when false', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: true }));
    await expect(getMasterCalendarSync()).resolves.toBe(true);

    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: false }));
    await expect(getMasterCalendarSync()).resolves.toBe(false);
  });

  it('reads fresh, bypassing the profile cache', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: false }));
    await getMyProfile();

    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: true }));
    await expect(getMasterCalendarSync()).resolves.toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('rejects when the server call fails', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({}, false, 500));
    await expect(getMasterCalendarSync()).rejects.toThrow();
  });

  it('rejects when the flag is missing or not a boolean', async () => {
    for (const body of [{ first_name: null }, { calendar_sync_enabled: 'yes' }, { calendar_sync_enabled: 1 }, null]) {
      fetchMock.mockResolvedValueOnce(jsonResponse(body));
      await expect(getMasterCalendarSync()).rejects.toThrow('unavailable');
    }
  });

  it('rejects on network failure', async () => {
    fetchMock.mockRejectedValueOnce(new Error('Network request failed'));
    await expect(getMasterCalendarSync()).rejects.toThrow('Network request failed');
  });
});

describe('setMasterCalendarSync', () => {
  it('saves the choice and returns the server echo', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ calendar_sync_enabled: false }));

    await expect(setMasterCalendarSync(false)).resolves.toBe(false);

    expect(fetchMock).toHaveBeenCalledWith(
      'https://api.example.test/api/auth/me/calendar-sync',
      expect.objectContaining({ method: 'PATCH', body: JSON.stringify({ enabled: false }) }),
    );
  });

  it('invalidates the profile cache on success', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: true }));
    await getMyProfile();

    fetchMock.mockResolvedValueOnce(jsonResponse({ calendar_sync_enabled: false }));
    await setMasterCalendarSync(false);

    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: false }));
    const profile = await getMyProfile();
    expect(profile.calendar_sync_enabled).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('rejects without touching the cache when the server refuses', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ first_name: null, calendar_sync_enabled: true }));
    await getMyProfile();

    fetchMock.mockResolvedValueOnce(jsonResponse({}, false, 500));
    await expect(setMasterCalendarSync(false)).rejects.toThrow();

    const profile = await getMyProfile();
    expect(profile.calendar_sync_enabled).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('rejects a non-boolean echo', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ calendar_sync_enabled: 'no' }));
    await expect(setMasterCalendarSync(false)).rejects.toThrow('unavailable');
  });
});
