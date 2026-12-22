import { chunkSpeakableText, conciseSpokenText, speakableText } from './ttsText';

describe('speakableText', () => {
  it('strips bold markers but keeps the words', () => {
    expect(speakableText('You did **great work** today.')).toBe('You did great work today.');
  });

  it('strips bullet markers', () => {
    expect(speakableText('- First step\n* Second step\n• Third step')).toBe(
      'First step\nSecond step\nThird step',
    );
  });

  it('strips numbered list markers', () => {
    expect(speakableText('1. Wake up\n2) Stretch')).toBe('Wake up\nStretch');
  });

  it('keeps link text and drops URLs', () => {
    expect(speakableText('See [this guide](https://example.com) later.')).toBe(
      'See this guide later.',
    );
  });

  it('removes code blocks but keeps inline code words', () => {
    expect(speakableText('Run `npm test` now.\n```\nsecret()\n```\nDone.')).toBe(
      'Run npm test now.\n\nDone.',
    );
  });

  it('strips headings and quotes', () => {
    expect(speakableText('## Morning\n> Breathe in')).toBe('Morning\nBreathe in');
  });

  it('leaves plain coach replies untouched', () => {
    const plain = "Small steps count. Let's plan tomorrow together.";
    expect(speakableText(plain)).toBe(plain);
  });

  it('returns empty for whitespace only', () => {
    expect(speakableText('   \n  ')).toBe('');
  });

  it('drops memory citation markers but keeps the words', () => {
    expect(speakableText('Your run notes [1] mention it.')).toBe(
      'Your run notes mention it.',
    );
  });
});

describe('chunkSpeakableText', () => {
  it('returns one chunk for short text', () => {
    expect(chunkSpeakableText('Hello there.', 4000)).toEqual(['Hello there.']);
  });

  it('returns no chunks for empty text', () => {
    expect(chunkSpeakableText('   ', 100)).toEqual([]);
  });

  it('packs sentences without exceeding the limit', () => {
    const chunks = chunkSpeakableText('One two. Three four. Five six seven.', 20);
    expect(chunks).toEqual(['One two. Three four.', 'Five six seven.']);
    for (const chunk of chunks) expect(chunk.length).toBeLessThanOrEqual(20);
  });

  it('hard-splits a single overlong sentence', () => {
    const chunks = chunkSpeakableText('abcdefghij', 4);
    expect(chunks).toEqual(['abcd', 'efgh', 'ij']);
  });

  it('keeps every word exactly once', () => {
    const text = 'First sentence here. Second one follows! And a question? Yes.';
    const joined = chunkSpeakableText(text, 25).join(' ');
    expect(joined.split(' ').sort()).toEqual(text.split(' ').sort());
  });
});

describe('conciseSpokenText', () => {
  const LONG_REPLY = [
    'Hello there, welcome back to your evening check-in session with your personal coach.',
    'You completed three of your five planned tasks today, which is genuinely solid progress.',
    'Your portfolio task is due tomorrow at 4 PM, so I suggest blocking the first morning hour for it.',
    'I have staged that schedule change in the card below for your review and confirmation.',
    'Remember that your reminder will fire thirty minutes before the deadline automatically.',
    'Let me know if you would like me to adjust anything else about your plan tonight.',
  ].join(' ');

  it('returns empty for empty or whitespace-only input', () => {
    expect(conciseSpokenText('')).toBe('');
    expect(conciseSpokenText('   \n  ')).toBe('');
  });

  it('leaves short replies byte-identical', () => {
    const short = 'Done. Your task is saved for tomorrow at 4 PM.';
    expect(conciseSpokenText(short)).toBe(short);
  });

  it('leaves four short sentences below the length gate untouched', () => {
    const brief = 'Noted. Saved. Anything else? I am here.';
    expect(conciseSpokenText(brief)).toBe(brief);
  });

  it('drops only filler and keeps every detail sentence in order', () => {
    const concise = conciseSpokenText(LONG_REPLY);
    expect(concise).not.toContain('Hello there');
    expect(concise).not.toContain('card below');
    expect(concise).not.toContain('Let me know');
    expect(concise).toContain('three of your five planned tasks');
    expect(concise).toContain('due tomorrow at 4 PM');
    expect(concise).toContain('thirty minutes before the deadline');
    // Order preserved: progress before deadline before reminder.
    expect(concise.indexOf('planned tasks')).toBeLessThan(concise.indexOf('4 PM'));
    expect(concise.indexOf('4 PM')).toBeLessThan(concise.indexOf('thirty minutes'));
    expect(concise.length).toBeLessThan(LONG_REPLY.length);
  });

  it('never invents: every concise sentence appears verbatim in the original', () => {
    const concise = conciseSpokenText(LONG_REPLY);
    const sentences = concise.match(/[^.!?]+[.!?]+|\S[^.!?]*$/g) ?? [];
    expect(sentences.length).toBeGreaterThan(0);
    for (const sentence of sentences) {
      expect(LONG_REPLY).toContain(sentence.trim());
    }
  });

  it('protects sentences containing digits even when they look like filler', () => {
    const reply = [
      'Your week in review covers quite a lot of ground across tasks and habits and daily reflections.',
      'You finished twelve tasks and logged four separate brain dumps during the last seven busy days.',
      'Let me know if 4 PM still works for the portfolio review with your waiting mentor tomorrow.',
      'We should keep this steady rhythm going into next week with the same calm morning routine.',
      'Small wins like these will compound quietly into lasting momentum over the coming month.',
    ].join(' ');
    const concise = conciseSpokenText(reply);
    expect(concise).toContain('4 PM still works');
  });

  it('keeps warnings and commitments in long replies', () => {
    const reply = [
      'I could not complete that update because the task no longer exists anywhere in your workspace.',
      'Your request mentioned rescheduling the website launch to December 13 in the early morning.',
      'Nothing was changed, and no duplicate was created during this failed confirmation attempt.',
      'Please open the task list and tell me which task you meant so I can retry this safely now.',
      'Feel free to ask me anything else about your schedule whenever you are ready to do so today.',
    ].join(' ');
    const concise = conciseSpokenText(reply);
    expect(concise).toContain('could not complete');
    expect(concise).toContain('December 13');
    expect(concise).toContain('Nothing was changed');
    expect(concise).not.toContain('Feel free');
  });

  it('returns the original when nothing qualifies as filler', () => {
    const dense = [
      'Meditation builds focus when you practice it every single morning without ever skipping days.',
      'Start with five quiet minutes before breakfast and extend the session a little each following week.',
      'Track your streak on the calendar and review your progress every single Sunday evening instead.',
      'Small consistent sessions will compound into a noticeably calmer and clearer mind very soon.',
      'Pair the habit with slow breathing and your attention will steady faster than you might expect.',
    ].join(' ');
    expect(conciseSpokenText(dense)).toBe(dense);
  });

  it('returns the original when every sentence would be dropped', () => {
    const allFiller = [
      'Hello there, and welcome back to another lovely coaching session with your favorite personal guide.',
      'Let me know if there is anything at all I can possibly do for you today or tomorrow morning.',
      'Feel free to reach out at any point during the day whenever something comes to mind for you.',
      'Hope this helps you feel supported as you move through the rest of your very busy week.',
      'Just ask whenever you need a hand with anything else that might come up later today.',
    ].join(' ');
    expect(conciseSpokenText(allFiller)).toBe(allFiller);
  });

  it('shortens markdown replies through the real speakable pipeline', () => {
    const raw = [
      '## Evening review',
      '',
      'Hello there, welcome back to your evening check-in session with your personal coach.',
      '',
      '- You completed **three tasks** today, which is genuinely solid progress overall tonight.',
      '- Your portfolio task is due tomorrow at 4 PM sharp in the Lagos timezone, so plan ahead.',
      '- Your morning routine streak just reached seven days, which deserves real recognition.',
      '- Drink a glass of water now and stretch your shoulders before you settle in for the night.',
      '',
      'Let me know if you would like me to adjust anything else about your plan tonight at all.',
    ].join('\n');
    const speakable = speakableText(raw);
    const concise = conciseSpokenText(speakable);
    expect(concise).not.toContain('**');
    expect(concise).not.toContain('##');
    expect(concise).not.toContain('Let me know');
    expect(concise).toContain('three tasks');
    expect(concise).toContain('4 PM');
    expect(concise.length).toBeLessThan(speakable.length);
    // The written reply is untouched by the spoken shortening.
    expect(raw).toContain('## Evening review');
    expect(raw).toContain('**three tasks**');
  });
});
