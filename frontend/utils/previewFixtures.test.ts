import { routePreviewRequest } from '../services/previewFixtures';

function params(entries: Record<string, string>): URLSearchParams {
  return new URLSearchParams(entries);
}

function todayString(): string {
  const now = new Date();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${m}-${d}`;
}

describe('routePreviewRequest reads', () => {
  it('serves the profile', () => {
    const routed = routePreviewRequest('GET', '/api/users/me', params({}), {});
    expect(routed.status).toBe(200);
    expect(routed.json).toMatchObject({ first_name: 'Ada', calendar_sync_enabled: true });
  });

  it('serves by-date tasks including completed ones', () => {
    const routed = routePreviewRequest(
      'GET',
      '/api/tasks/by-date',
      params({ date: todayString(), status: 'all', timezone: 'UTC' }),
      {},
    );
    expect(routed.status).toBe(200);
    const tasks = routed.json as any[];
    expect(tasks.length).toBeGreaterThan(0);
    expect(tasks.every((task) => !task.due_date || task.due_date.startsWith(todayString().slice(0, 7)))).toBe(true);
  });

  it('filters incomplete tasks', () => {
    const routed = routePreviewRequest(
      'GET',
      '/api/tasks/by-date',
      params({ date: todayString(), status: 'incomplete', timezone: 'UTC' }),
      {},
    );
    const tasks = routed.json as any[];
    expect(tasks.length).toBeGreaterThan(0);
    expect(tasks.every((task) => task.status !== 'completed' && task.status !== 'cancelled')).toBe(true);
  });

  it('serves undated and overdue shapes', () => {
    const undated = routePreviewRequest('GET', '/api/tasks/undated', params({}), {});
    expect(undated.status).toBe(200);
    expect((undated.json as any[]).every((task) => !task.due_date)).toBe(true);

    const overdue = routePreviewRequest('GET', '/api/tasks/overdue', params({ limit: '20' }), {});
    expect(overdue.status).toBe(200);
    expect(overdue.json).toMatchObject({ count: expect.any(Number) });
    expect(Array.isArray((overdue.json as any).tasks)).toBe(true);
  });

  it('serves calendar dates, check-ins, dumps, wins, and AI shapes', () => {
    const now = new Date();
    const dates = routePreviewRequest(
      'GET',
      '/api/tasks/calendar-dates',
      params({ year: String(now.getFullYear()), month: String(now.getMonth() + 1), timezone: 'UTC' }),
      {},
    );
    expect(dates.status).toBe(200);
    expect(Array.isArray((dates.json as any).dates)).toBe(true);

    expect(routePreviewRequest('GET', '/api/checkins/today-status', params({}), {}).json)
      .toMatchObject({ checkins_enabled: true });
    expect(Array.isArray(routePreviewRequest('GET', '/api/braindump', params({}), {}).json)).toBe(true);
    expect(Array.isArray(routePreviewRequest('GET', '/api/wins', params({}), {}).json)).toBe(true);
    expect(routePreviewRequest('GET', '/api/wins/streak', params({}), {}).json)
      .toMatchObject({ streak: expect.any(Number) });

    const chat = routePreviewRequest('POST', '/api/ai/chat', params({}), { message: 'hi' });
    expect(chat.status).toBe(200);
    expect(chat.json).toMatchObject({ conversation_id: 'preview-conv' });
  });

  it('answers unknown paths with 404 instead of touching the network', () => {
    const routed = routePreviewRequest('GET', '/api/something-new', params({}), {});
    expect(routed.status).toBe(404);
  });
});

describe('routePreviewRequest mutations', () => {
  it('completes and deletes tasks in the local store', () => {
    const done = routePreviewRequest('POST', '/api/tasks/preview-t2/done', params({}), {});
    expect(done.status).toBe(200);
    expect(done.json).toMatchObject({ id: 'preview-t2', status: 'completed' });

    const removed = routePreviewRequest('DELETE', '/api/tasks/preview-t2', params({}), {});
    expect(removed.status).toBe(200);
    expect(routePreviewRequest('GET', '/api/tasks/preview-t2', params({}), {}).status).toBe(404);
  });

  it('creates tasks and converts dumps', () => {
    const created = routePreviewRequest('POST', '/api/tasks', params({}), { title: '  New task  ' });
    expect(created.status).toBe(200);
    expect(created.json).toMatchObject({ title: 'New task', status: 'pending' });

    const converted = routePreviewRequest(
      'POST',
      '/api/braindump/preview-d1/convert',
      params({}),
      { suggestions: [{ title: 'Converted', priority: 'medium' }] },
    );
    expect(converted.status).toBe(200);
    expect((converted.json as any[])[0]).toMatchObject({ title: 'Converted' });
  });
});
