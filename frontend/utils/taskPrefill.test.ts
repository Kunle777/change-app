import { dumpToPrefill, PREFILL_TITLE_MAX_LENGTH, suggestionToPrefill } from './taskPrefill';

describe('suggestionToPrefill', () => {
  it('maps a step title to prefill', () => {
    expect(suggestionToPrefill({ title: '  Call the bank  ' })).toEqual({ title: 'Call the bank' });
  });

  it('returns null for a missing or blank title', () => {
    expect(suggestionToPrefill({ title: '' })).toBeNull();
    expect(suggestionToPrefill({ title: '   ' })).toBeNull();
    expect(suggestionToPrefill({} as { title: string })).toBeNull();
  });

  it('invents no date, time, or priority', () => {
    const prefill = suggestionToPrefill({ title: 'Call the bank' });
    expect(prefill).not.toBeNull();
    expect(prefill).not.toHaveProperty('due_date');
    expect(prefill).not.toHaveProperty('time');
    expect(prefill).not.toHaveProperty('priority');
  });
});

describe('dumpToPrefill', () => {
  it('maps dump content to a title prefill', () => {
    expect(dumpToPrefill('  Buy oat milk  ')).toEqual({ title: 'Buy oat milk' });
  });

  it('returns null for missing or blank content', () => {
    expect(dumpToPrefill('')).toBeNull();
    expect(dumpToPrefill('   ')).toBeNull();
    expect(dumpToPrefill(null)).toBeNull();
    expect(dumpToPrefill(undefined)).toBeNull();
  });

  it('truncates to the backend title limit', () => {
    const prefill = dumpToPrefill('x'.repeat(PREFILL_TITLE_MAX_LENGTH + 50));
    expect(prefill?.title).toHaveLength(PREFILL_TITLE_MAX_LENGTH);
  });

  it('invents no date, time, or priority', () => {
    const prefill = dumpToPrefill('Call the bank');
    expect(prefill).not.toBeNull();
    expect(prefill).not.toHaveProperty('due_date');
    expect(prefill).not.toHaveProperty('time');
    expect(prefill).not.toHaveProperty('priority');
  });
});
