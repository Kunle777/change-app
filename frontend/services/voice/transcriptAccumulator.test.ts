import { TranscriptAccumulator } from './transcriptAccumulator';

describe('TranscriptAccumulator', () => {
  it('shows interim text as the live tail', () => {
    const acc = new TranscriptAccumulator();
    acc.onInterim('half a');
    expect(acc.getText()).toBe('half a');
    acc.onInterim('half a thought');
    expect(acc.getText()).toBe('half a thought');
  });

  it('appends finals in order and clears the tail', () => {
    const acc = new TranscriptAccumulator();
    acc.onInterim('first bit');
    acc.onFinal('First bit.');
    acc.onInterim('second');
    acc.onFinal('Second bit.');
    expect(acc.getText()).toBe('First bit. Second bit.');
    expect(acc.getFinals()).toEqual(['First bit.', 'Second bit.']);
  });

  it('keeps finals when later interims arrive', () => {
    const acc = new TranscriptAccumulator();
    acc.onFinal('Locked in.');
    acc.onInterim('typing in progress');
    expect(acc.getText()).toBe('Locked in. typing in progress');
  });

  it('dedupes consecutively repeated finals', () => {
    const acc = new TranscriptAccumulator();
    acc.onFinal('Say it once.');
    acc.onFinal('Say it once.');
    expect(acc.getFinals()).toEqual(['Say it once.']);
    expect(acc.getText()).toBe('Say it once.');
  });

  it('ignores empty finals and whitespace', () => {
    const acc = new TranscriptAccumulator();
    acc.onFinal('   ');
    acc.onInterim('  padded  ');
    expect(acc.getText()).toBe('padded');
    expect(acc.hasFinals()).toBe(false);
  });

  it('resets to empty', () => {
    const acc = new TranscriptAccumulator();
    acc.onFinal('Something.');
    acc.onInterim('more');
    acc.reset();
    expect(acc.getText()).toBe('');
    expect(acc.hasFinals()).toBe(false);
  });
});
