jest.mock('../services/supabase', () => ({
  getAuthHeader: jest.fn().mockResolvedValue({ Authorization: 'Bearer [REDACTED]' }),
}));
jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.example.test',
  fetchWithTimeout: jest.fn(),
  api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() },
}));
jest.mock('../services/calendarSync', () => ({
  removeTaskFromCalendar: jest.fn(),
  syncTaskToCalendar: jest.fn(),
}));
jest.mock('../services/notifications', () => ({
  cancelTaskReminder: jest.fn(),
  rescheduleTaskReminder: jest.fn(),
  scheduleTaskReminder: jest.fn(),
  scheduleFailureAlert: jest.fn(),
}));
jest.mock('../utils/localDate', () => ({ localTimeZone: () => 'Africa/Lagos' }));

import { getOverdueTasks } from '../services/tasks';

const fetchMock = jest.spyOn(globalThis, 'fetch');

const jsonResponse = (body: unknown, ok = true, status = 200) =>
  ({ ok, status, json: async () => body, text: async () => JSON.stringify(body) } as Response);

beforeEach(() => {
  jest.clearAllMocks();
});

describe('getOverdueTasks', () => {
  it('requests the overdue endpoint with the given limit', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ count: 7, tasks: [] }));

    const result = await getOverdueTasks(5);

    expect(result).toEqual({ count: 7, tasks: [] });
    expect(fetchMock).toHaveBeenCalledWith(
      'https://api.example.test/api/tasks/overdue?limit=5&timezone=Africa%2FLagos',
      expect.objectContaining({ headers: { Authorization: 'Bearer [REDACTED]' } }),
    );
  });

  it('defaults to a limit of 20', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ count: 0, tasks: [] }));

    await getOverdueTasks();

    expect(fetchMock).toHaveBeenCalledWith(
      'https://api.example.test/api/tasks/overdue?limit=20&timezone=Africa%2FLagos',
      expect.anything(),
    );
  });

  it('throws when the server call fails', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({}, false, 500));

    await expect(getOverdueTasks()).rejects.toThrow("Couldn't load overdue tasks.");
  });
});
