/**
 * Last line of defense for P0-B: tool-call-shaped model text must never
 * render in chat, live or restored. Mirrors the backend guard in
 * app/ai/service.py so both layers agree on what "tool-shaped" means.
 * User messages are never filtered: echoing the user's own words is honest.
 */

const TOOL_NAME_MENTION = /\b(create_task|update_task|delete_task|select_task|complete_task)\b/i;
const MUTATION_KEY_JSON = /"(task_name|due_date|due_date_is_all_day|priority|task_id)"\s*:/;
const TITLE_KEY_JSON = /"title"\s*:/;
const FENCED_BLOCK = /```[\s\S]*?```/;

export const CHAT_SAFETY_FALLBACK =
  "I couldn't show that response properly. Please ask again in different words.";

export function containsToolShapedContent(text: string): boolean {
  if (!text) return false;
  if (TOOL_NAME_MENTION.test(text)) return true;
  if (!text.includes('{')) return false;
  const fence = FENCED_BLOCK.exec(text);
  if (fence && fence[0].includes('{')) return true;
  if (MUTATION_KEY_JSON.test(text)) return true;
  return TITLE_KEY_JSON.test(text);
}

export function sanitizeChatText(text: string): string {
  return containsToolShapedContent(text) ? CHAT_SAFETY_FALLBACK : text;
}
