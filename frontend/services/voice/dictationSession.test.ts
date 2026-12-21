import { DictationSession } from './dictationSession';

async function tick(ms = 0): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

function setup(collectMs = 20) {
  const texts: string[] = [];
  const finals: string[] = [];
  const settled: string[] = [];
  const session = new DictationSession(
    {
      onText: (text) => texts.push(text),
      onFinalSegment: (segment) => finals.push(segment),
      onSettled: (text) => settled.push(text),
    },
    collectMs,
  );
  return { texts, finals, settled, session };
}

describe('DictationSession', () => {
  it('streams interim text and accumulates multiple finals in order', () => {
    const { texts, finals, session } = setup();
    session.handleEvent({ kind: 'transcript', text: 'hel', isFinal: false });
    session.handleEvent({ kind: 'transcript', text: 'Hello there.', isFinal: true });
    session.handleEvent({ kind: 'transcript', text: 'how are', isFinal: false });
    session.handleEvent({ kind: 'transcript', text: 'How are you?', isFinal: true });
    expect(texts).toEqual([
      'hel',
      'Hello there.',
      'Hello there. how are',
      'Hello there. How are you?',
    ]);
    expect(finals).toEqual(['Hello there.', 'How are you?']);
    expect(session.getText()).toBe('Hello there. How are you?');
    session.dispose();
  });

  it('dedupes duplicate final deliveries', () => {
    const { finals, settled, session } = setup();
    session.handleEvent({ kind: 'transcript', text: 'Once.', isFinal: true });
    session.handleEvent({ kind: 'transcript', text: 'Once.', isFinal: true });
    expect(finals).toEqual(['Once.']);
    session.handleEvent({ kind: 'ended' });
    expect(settled).toEqual(['Once.']);
    session.dispose();
  });

  it('collects a late final after stop, then settles once', async () => {
    const { texts, settled, session } = setup(50);
    session.handleEvent({ kind: 'transcript', text: 'First.', isFinal: true });
    session.stop();
    session.handleEvent({ kind: 'transcript', text: 'Tail.', isFinal: true });
    await tick(80);
    expect(texts[texts.length - 1]).toBe('First. Tail.');
    expect(settled).toEqual(['First. Tail.']);
    session.dispose();
  });

  it('settles with accumulated text when no final arrives in time', async () => {
    const { settled, session } = setup(20);
    session.handleEvent({ kind: 'transcript', text: 'Partial thought', isFinal: false });
    session.stop();
    await tick(40);
    expect(settled).toEqual(['Partial thought']);
    session.dispose();
  });

  it('settles immediately on engine end', () => {
    const { settled, session } = setup();
    session.handleEvent({ kind: 'transcript', text: 'Kept.', isFinal: true });
    session.handleEvent({ kind: 'ended' });
    expect(settled).toEqual(['Kept.']);
    session.dispose();
  });

  it('ignores everything after settle and after dispose', async () => {
    const { texts, settled, session } = setup(10);
    session.handleEvent({ kind: 'transcript', text: 'Done.', isFinal: true });
    session.handleEvent({ kind: 'ended' });
    session.handleEvent({ kind: 'transcript', text: 'Ghost.', isFinal: true });
    session.stop();
    await tick(30);
    expect(texts).toEqual(['Done.']);
    expect(settled).toEqual(['Done.']);
    session.dispose();
    session.handleEvent({ kind: 'transcript', text: 'After dispose.', isFinal: false });
    expect(texts).toEqual(['Done.']);
  });

  it('stop is idempotent and never settles twice', async () => {
    const { settled, session } = setup(10);
    session.stop();
    session.stop();
    await tick(30);
    expect(settled).toEqual(['']);
    session.dispose();
  });

  it('never rewrites a tasks/tax mishearing; the user edits it', () => {
    // Remediation §7A: the transcript stays exactly as recognized, so an
    // OS "tax" for "tasks" reaches the editable input unchanged instead of
    // being silently "corrected" into the wrong word.
    const { settled, session } = setup();
    session.handleEvent({ kind: 'transcript', text: 'add milk to my tax list', isFinal: true });
    session.handleEvent({ kind: 'ended' });
    expect(settled).toEqual(['add milk to my tax list']);
    session.dispose();
  });
});
