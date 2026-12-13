import type { TaskPrefill } from '../types/task';

export interface BreakdownSuggestion {
  title: string;
}

/**
 * Map a reviewed breakdown step to Create-Task prefill. Returns null when
 * there is no usable title, so callers can hide the handoff instead of
 * opening an empty form. Never invents dates, times, or priorities: fields
 * the source does not provide are omitted and the form's own defaults
 * apply at review time.
 */
export function suggestionToPrefill(suggestion: BreakdownSuggestion): TaskPrefill | null {
  const title = suggestion.title?.trim() ?? '';
  if (!title) return null;
  return { title };
}

/** Backend title limit (TaskCreate.title max_length); prefill must fit it. */
export const PREFILL_TITLE_MAX_LENGTH = 300;

/**
 * Map brain dump content to Create-Task prefill for manual conversion.
 * Returns null when there is no usable text. Truncates to the backend
 * title limit so the form's own validation always passes; never invents
 * dates, times, or priorities.
 */
export function dumpToPrefill(content: string | null | undefined): TaskPrefill | null {
  const title = (content ?? '').trim();
  if (!title) return null;
  return { title: title.slice(0, PREFILL_TITLE_MAX_LENGTH) };
}
