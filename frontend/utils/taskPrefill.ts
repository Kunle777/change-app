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
