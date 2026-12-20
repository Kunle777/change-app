jest.mock('../services/supabase', () => ({
  getAuthHeader: jest.fn(async () => ({ Authorization: 'Bearer test' })),
}));

jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.test',
}));

import { AIClientError, CHAT_REQUEST_TIMEOUT_MS, sendChatMessage } from '../services/ai';

const fetchMock = jest.fn();
global.fetch = fetchMock as any;

function okResponse(payload: unknown) {
  return {
    ok: true,
    status: 200,
    headers: { get: () => null },
    json: async () => payload,
  } as any;
}

function errorResponse(status: number, payload: unknown) {
  return {
    ok: false,
    status,
    headers: { get: () => null },
    json: async () => payload,
  } as any;
}

beforeEach(() => {
  jest.clearAllMocks();
  fetchMock.mockResolvedValue(okResponse({ message: 'hi' }));
});

describe('chat request timeout', () => {
  it('stays safely above the 60s server generation budget', () => {
    // Contract with backend GEMINI_REQUEST_TIMEOUT_MS: the client must
    // outlast the server, or it aborts turns that would have completed.
    expect(CHAT_REQUEST_TIMEOUT_MS).toBeGreaterThanOrEqual(75000);
  });

  it('sends the idempotency key so retries replay instead of duplicating', async () => {
    await sendChatMessage('hello', 'conv-1', 'key-1');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(init.body)).toMatchObject({
      message: 'hello',
      conversation_id: 'conv-1',
      idempotency_key: 'key-1',
    });
    expect(init.signal).toBeDefined();
  });

  it('omits conversation_id for a brand-new chat', async () => {
    await sendChatMessage('hello', null, 'key-1');

    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(init.body)).not.toHaveProperty('conversation_id');
  });

  it('sends the device timezone so travel never schedules stale', async () => {
    await sendChatMessage('hello', null, 'key-1');

    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(init.body).timezone).toBe(
      Intl.DateTimeFormat().resolvedOptions().timeZone || 'Africa/Lagos',
    );
  });

  it('maps an abort to a retryable request_timeout error', async () => {
    const abort = new Error('aborted');
    abort.name = 'AbortError';
    fetchMock.mockRejectedValue(abort);

    const error = await sendChatMessage('hello', null, 'key-1').catch((e) => e);

    expect(error).toBeInstanceOf(AIClientError);
    expect(error.code).toBe('request_timeout');
    expect(error.message).toContain('took too long');
  });

  it('maps connection failures to network_error without leaking details', async () => {
    fetchMock.mockRejectedValue(new TypeError('Network request failed'));

    const error = await sendChatMessage('hello', null, 'key-1').catch((e) => e);

    expect(error).toBeInstanceOf(AIClientError);
    expect(error.code).toBe('network_error');
    expect(error.message).not.toContain('Network request failed');
  });

  it('maps server failure codes to friendly errors', async () => {
    fetchMock.mockResolvedValue(errorResponse(503, { code: 'provider_outage' }));

    const error = await sendChatMessage('hello', null, 'key-1').catch((e) => e);

    expect(error).toBeInstanceOf(AIClientError);
    expect(error.code).toBe('provider_outage');
  });

  it('prefers actionable server detail when no code matched', async () => {
    fetchMock.mockResolvedValue(errorResponse(400, { detail: 'Message too long.' }));

    const error = await sendChatMessage('hello', null, 'key-1').catch((e) => e);

    expect(error).toBeInstanceOf(AIClientError);
    expect(error.code).toBe('backend_error');
    expect(error.message).toContain('Message too long.');
  });
});
