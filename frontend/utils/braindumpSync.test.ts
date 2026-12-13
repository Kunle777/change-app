jest.mock('../services/supabase', () => ({
  getAuthHeader: jest.fn().mockResolvedValue({ Authorization: 'Bearer test' }),
}));
jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.example.test',
  fetchWithTimeout: jest.fn(),
}));
jest.mock('../services/notifications', () => ({
  reconcileNotifications: jest.fn().mockResolvedValue(undefined),
}));

import { fetchWithTimeout } from '../services/api';
import { reconcileNotifications } from '../services/notifications';
import { convertBrainDump, convertDumpToTask } from '../services/braindump';

const fetchMock = fetchWithTimeout as jest.Mock;
const reconcileMock = reconcileNotifications as jest.Mock;

const convertedTask = (overrides = {}) => ({
  id: 'task-9',
  title: 'Converted task',
  priority: 'medium',
  status: 'pending',
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  priority_reminder: false,
  reminder_time: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
  ...overrides,
});

beforeEach(() => {
  jest.clearAllMocks();
});

describe('brain dump conversion syncs reminders', () => {
  it('reconciles after a successful convert so server-created tasks schedule locally', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [convertedTask()],
    });

    const tasks = await convertBrainDump('dump-1', [
      { title: 'Converted task', priority: 'medium' } as any,
    ]);

    expect(tasks).toHaveLength(1);
    expect(reconcileMock).toHaveBeenCalledTimes(1);
  });

  it('reconciles after a single-task convert', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [convertedTask()],
    });

    const task = await convertDumpToTask('dump-1', { title: 'Converted task' } as any);

    expect(task?.id).toBe('task-9');
    expect(reconcileMock).toHaveBeenCalledTimes(1);
  });

  it('never reconciles when the convert itself fails', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: false,
      status: 500,
      json: async () => ({ message: 'boom' }),
    });

    await expect(convertBrainDump('dump-1', [])).rejects.toThrow();
    expect(reconcileMock).not.toHaveBeenCalled();
  });

  it('still returns tasks when reconciliation throws', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => [convertedTask()],
    });
    reconcileMock.mockRejectedValueOnce(new Error('offline'));

    const tasks = await convertBrainDump('dump-1', []);

    expect(tasks).toHaveLength(1);
  });
});
