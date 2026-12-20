import {
  CHAT_SAFETY_FALLBACK,
  containsToolShapedContent,
  sanitizeChatText,
} from './chatSafety';

describe('chatSafety', () => {
  it('blocks bare and fenced payload JSON', () => {
    const payload = '{"title": "read on C Sharp", "due_date": "2026-12-13T16:00:00"}';
    for (const text of [
      payload,
      `Proposed task:\n\`\`\`json\n${payload}\n\`\`\``,
      '```\n{"task_name": "X",\n```',
    ]) {
      expect(containsToolShapedContent(text)).toBe(true);
      expect(sanitizeChatText(text)).toBe(CHAT_SAFETY_FALLBACK);
    }
  });

  it('blocks text-form calls and tool-name mentions', () => {
    for (const text of [
      'I will call update_task({"task_name": "X"}) for you.',
      'update_task payload: title=X. Confirm?',
      'Calling create_task now.',
      'Calling complete_task now.',
      'I will call delete_task({"task_name": "X"}) for you.',
      'select_task payload: title=X. Confirm?',
    ]) {
      expect(containsToolShapedContent(text)).toBe(true);
      expect(sanitizeChatText(text)).toBe(CHAT_SAFETY_FALLBACK);
    }
  });

  it('leaves ordinary coaching prose untouched', () => {
    for (const text of [
      'Done — I added "Buy milk".',
      "I haven't changed anything yet. What date, time, or other details should I use?",
      'You have 3 tasks due today. Want to start with the website one?',
      '',
    ]) {
      expect(containsToolShapedContent(text)).toBe(false);
      expect(sanitizeChatText(text)).toBe(text);
    }
  });
});
