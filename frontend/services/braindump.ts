import { getAuthHeader } from './supabase';
import { API_BASE_URL, fetchWithTimeout } from './api';
import { reconcileNotifications } from './notifications';
import type { BrainDump, ParsedTaskSuggestion } from '../types/brainDump';
import type { Task } from '../types/task';
export type { ParsedTaskSuggestion } from '../types/brainDump';

async function requestJson(path: string, init?: RequestInit) {
  const headers = await getAuthHeader();
  const response = await fetchWithTimeout(`${API_BASE_URL}${path}`, {
    ...init,
    headers: { ...headers, ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 503) {
      throw new Error(body?.message ?? "Elvyn's AI is temporarily unavailable. Please try again shortly.");
    }
    throw new Error(body?.message ?? body?.detail ?? 'Brain dump request failed');
  }
  return response.json();
}

export async function createBrainDump(
  content: string,
  source: 'text' | 'voice' = 'text',
): Promise<BrainDump> {
  return requestJson('/api/braindump', {
    method: 'POST',
    body: JSON.stringify({ content, source }),
    headers: { 'Content-Type': 'application/json' },
  });
}

export async function updateBrainDump(id: string, content: string): Promise<BrainDump> {
  return requestJson(`/api/braindump/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ content }),
    headers: { 'Content-Type': 'application/json' },
  });
}

export async function deleteBrainDump(id: string): Promise<void> {
  await requestJson(`/api/braindump/${id}`, { method: 'DELETE' });
}

export async function getBrainDumps(): Promise<BrainDump[]> {
  return requestJson('/api/braindump');
}

export async function getRecentDumps(): Promise<BrainDump[]> {
  return getBrainDumps();
}

export async function parseBrainDump(id: string): Promise<ParsedTaskSuggestion[]> {
  const result = await requestJson(`/api/braindump/${id}/parse`, { method: 'POST' });
  return result.suggestions;
}

export async function convertBrainDump(
  id: string,
  suggestions: ParsedTaskSuggestion[],
): Promise<Task[]> {
  const tasks: Task[] = await requestJson(`/api/braindump/${id}/convert`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ suggestions }),
  });
  // Converted tasks are created server-side, so no local schedule ran for
  // them. Reconcile against authoritative state (deduplicated); failures are
  // logged inside reconcile and retried on the next foreground sync. This
  // never blocks the convert result.
  void reconcileNotifications().catch(() => {});
  return tasks;
}

export async function parseDump(id: string): Promise<ParsedTaskSuggestion | null> {
  const suggestions = await parseBrainDump(id);
  return suggestions[0] ?? null;
}

export async function convertDumpToTask(
  id: string,
  suggestion: ParsedTaskSuggestion,
): Promise<Task | null> {
  const tasks = await convertBrainDump(id, [suggestion]);
  return tasks[0] ?? null;
}
